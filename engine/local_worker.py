"""Run as a private local child. The parent supplies a one-use password only through stdin."""
from contextlib import redirect_stdout
from pathlib import Path
import json
import os
import re
import secrets
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from restore import main, options
from dump import require,Stop
from job import Journal
from privacy import SETTINGS,alias_path,read_profile,write_profile,sanitize,receipt


def send(**fields):
    sys.__stdout__.write(json.dumps(fields,ensure_ascii=True)+"\n")
    sys.__stdout__.flush()


class Events:
    def __init__(self,alias):
        self.alias=alias
        self.last=0
        self.phase="planning"
        self.counts={}

    def status(self,phase,force=True):
        if phase in ("verify","verified","failed","cancelled"):
            for k in ("data_only_eta_seconds","rows_per_second","rows_s"):
                self.counts.pop(k,None)
        self.phase=phase
        if force or time.monotonic()-self.last>1:
            values=sanitize(phase,self.counts)
            receipt(self.alias,phase,self.counts)
            send(**values)
            self.last=time.monotonic()

    def write(self,line):
        if not line.strip():
            return
        try:
            record=json.loads(line)
        except ValueError:
            return
        if not isinstance(record,dict):
            return
        current=sanitize(self.phase,record)
        current.pop("phase",None)
        if "tables" in self.counts and "rows" in current and "tables" not in current:
            current.pop("rows")
        if "data_only_eta_seconds" in record and record["data_only_eta_seconds"] is None:
            self.counts.pop("data_only_eta_seconds",None)
        if "indexing" in record:
            for k in ("data_only_eta_seconds","rows_per_second","rows_s"):
                self.counts.pop(k,None)
        self.counts.update(current)
        self.status(self.phase,False)

    def flush(self):
        pass


def arguments(action,v,job,digest=None):
    backup=v.get("backup","")
    require(Path(backup).is_absolute() and Path(backup).is_file(), "Choose a local SQL file")
    args=[action,backup,"--engine",v["engine"],"--database",v["database"]]
    for k in ("host","port","user","schema","server","source_db","ssl_ca","keep_before","parallel"):
        if v.get(k):
            args+=["--"+k.replace("_","-"),str(v[k])]
    for k in ("trusted_network","tls","data_only","local"):
        if v.get(k):
            args+=["--"+k.replace("_","-")]
    for k in ("keep","replace"):
        if v.get(k):
            for name in v[k].split(","):
                require(re.fullmatch(r"[\w$#-]{1,128}",name.strip()), "Check the table list")
                args.extend(["--"+k,name.strip()])
    if action in ("verify","restore","resume"):
        args+=["--job-dir",str(job)]
    if digest:
        args+=["--expected-sha",digest]
    if action in ("restore","resume"):
        args+=["--apply"]
        if v.get("trial"):
            args+=["--trial"]
    return args


def work(alias,action,v,secret,prepared=None):
    current = {**v, "backup": str(prepared)} if prepared else v
    require(action in ("preflight","restore","resume","verify") and not set(v)-SETTINGS,"Invalid job parameters")
    if v["engine"]!="sqlite":
        require(isinstance(secret,str) and secret,"Enter the database password locally")
    base=alias_path(alias)
    with Journal(base):
        saved=read_profile(alias)
        job_id=v.get("job") or saved.get("job")
        if action in ("resume","verify"):
            require(job_id and re.fullmatch("[a-f0-9]{24}",job_id),"No local job to resume or verify")
        if action=="restore":
            job_id=secrets.token_hex(12)
        job=base/"jobs"/(job_id or "preview")
        require(job.resolve()==job,"Invalid local job path")
        events=Events(alias)
        parsed_cache={}
        try:
            with redirect_stdout(events):
                events.status("planning")
                if action in ("restore","preflight"):
                    if action=="restore":
                        options(arguments(action,current,job))
                    events.status("preflight")
                    digest=main(arguments("preflight",current,job),secret=secret,private=True,parsed_cache=parsed_cache)
                    if action=="preflight":
                        if not saved.get("job"):
                            v.pop("job",None)
                            write_profile(alias,v)
                        events.status("checked")
                        return
                else:
                    # Read expected sha256 from sealed job.json instead of hashing the full file twice.
                    saved_job = Journal(job, private=True).read(job / "job.json")
                    digest = saved_job["bind"]["sha256"]
                    events.counts.setdefault("tables", len(saved_job.get("order", ())))
                    events.counts.setdefault("rows", saved_job.get("rows", 0))
                if action in ("restore","resume"):
                    nonce=secrets.token_hex(12)
                    receipt(alias,"confirm",events.counts)
                    send(phase="confirm",nonce=nonce,sha256=digest,**events.counts)
                    if sys.stdin.readline().strip()!=nonce:
                        events.status("cancelled")
                        return
                    v["job"]=job_id
                    events.status(action)
                    main(arguments(action,current,job,digest),secret=secret,private=True,parsed_cache=parsed_cache,
                         on_start=(lambda:write_profile(alias,v)) if action=="restore" else None)
                events.status("verify")
                main(arguments("verify",current,job,digest),secret=secret,private=True,parsed_cache=parsed_cache)
                events.status("verified")
        except BaseException:
            events.status("failed")
            raise


if __name__=="__main__":
    try:
        payload=json.loads(sys.stdin.readline())
        work(payload["alias"],payload["action"],payload["values"],payload.pop("password"))
    except Stop as e:
        # Detailed, controlled hints go only to the local form. No exception text in receipts.
        send(phase="error",reason=str(e)[:220])
        sys.exit(2)
    except BaseException as e:
        send(phase="error",reason="Local operation failed ("+type(e).__name__+"). Check settings, permissions and driver.")
        sys.exit(3)
