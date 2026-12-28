"""OS-protected local settings, checkpoints and aggregate progress."""
import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets

from dump import require

MAGIC=b"SRK1"
SETTINGS={"engine","host","port","database","schema","user","backup","source_db","ssl_ca","server",
          "keep_before","keep","replace","trial","tls","trusted_network","data_only","job","remember","local","parallel"}
ACKS={"trial","trusted_network","local"}
METRICS={"restore_seconds","verify_seconds","checked_tables","writer_limit","memstore_pct","tables","views","rows","written","expected","kept","checked_kept","pending_count",
         "write_rows","main_write_rows","attempted_rows","rows_per_second","data_only_eta_seconds","ordinal","objects",
         "index_active","elapsed","table_index","total","rows_s","bytes","ignored_controls","indexes","skipped_drops"}
PHASES={"idle","planning","preflight","checked","confirm","cancelled","restore","resume","verify",
        "table","writing","committed","restored","verified","failed","stopped"}


class Blob(ctypes.Structure):
    _fields_=[("cbData",wintypes.DWORD),("pbData",ctypes.POINTER(ctypes.c_ubyte))]


def crypt(data, *, decrypt=False):
    if os.sys.platform=="darwin":
        from vault_macos import protect
        return protect(data,decrypt=decrypt)
    require(os.name=="nt","Local encrypted mode requires Windows")
    require(len(data) < 128*1024*1024, "Local record too large")
    arr=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    src=Blob(len(data),arr)
    dst=Blob()
    api=ctypes.WinDLL("Crypt32.dll",use_last_error=True)
    fn=api.CryptUnprotectData if decrypt else api.CryptProtectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,
                 wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    free=ctypes.WinDLL("Kernel32.dll").LocalFree
    free.argtypes=[ctypes.c_void_p]
    free.restype=ctypes.c_void_p
    # Current user scope. Never set CRYPTPROTECT_LOCAL_MACHINE.
    try:
        ok=fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst))
        require(ok,"Local profile or journal unavailable for this Windows user")
        return ctypes.string_at(dst.pbData,dst.cbData)
    finally:
        if dst.pbData:
            ctypes.memset(dst.pbData,0,dst.cbData)
            free(dst.pbData)
        ctypes.memset(arr,0,len(data))


def seal(obj):
    return MAGIC+crypt(json.dumps(obj,ensure_ascii=False).encode("utf8"))


def unseal(raw):
    require(raw[:4]==MAGIC, "Unexpected local file format")
    return json.loads(crypt(raw[4:],decrypt=True))


def alias_path(alias):
    require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}",alias) and
            not re.fullmatch(r"(?i)CON|PRN|AUX|NUL|COM\d|LPT\d",alias), "Use a neutral ASCII alias")
    base=Path(os.environ["LOCALAPPDATA"])/"SqlRestoreKit"/"profiles"/alias.lower()
    require(base.resolve()==base and base.is_absolute(),"Unsafe local storage path")
    return base


def atomic(path,raw,*,durable=True):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    tmp=path.with_suffix("."+secrets.token_hex(10)+".tmp")
    with tmp.open("xb") as f:
        f.write(raw)
        f.flush()
        if durable:os.fsync(f.fileno())
    os.replace(tmp,path)


def write_profile(alias,values):
    require(not set(values)-SETTINGS,"Unexpected field in profile")
    require("password" not in values,"Never persist a password")
    base=alias_path(alias)
    data={k:v for k,v in values.items() if k not in ACKS} if values.get("remember") else {"job":values.get("job"),"remember":False}
    payload=seal(data)
    job=data.get("job")
    if job:
        require(re.fullmatch("[a-f0-9]{24}",job), "Bad local task key")
        path=base/"jobs"/job
        require(path.resolve()==path and (path/"job.json").is_file(),"Missing task")
        # Keep one encrypted pointer per task, so a later job does not hide an older unfinished one.
        atomic(path/"settings.bin",payload)
    atomic(base/"settings.bin",payload)


def read_profile(alias,job=None,*,trashed=False):
    base=alias_path(alias)
    if job is not None:
        require(re.fullmatch("[a-f0-9]{24}",job), "Bad local task key")
        base=base/("trash" if trashed else "jobs")/job
    p=base/"settings.bin"
    if not p.exists():
        return {}
    require(p.resolve()==p,"Unexpected profile link")
    values=unseal(p.read_bytes())
    require(not set(values)-SETTINGS,"Unknown profile settings")
    return {k:v for k,v in values.items() if k not in ACKS}


def history(alias):
    root=alias_path(alias)/"jobs"
    require(root.resolve()==root,"Unexpected task link")
    if not root.is_dir():
        return []
    return sorted((p for p in root.iterdir() if re.fullmatch("[a-f0-9]{24}",p.name)
                   and p.resolve()==p and (p/"job.json").is_file() and (p/"settings.bin").is_file()),
                  key=lambda p:(p/"job.json").stat().st_mtime,reverse=True)


def sanitize(phase,data):
    require(phase in PHASES,"Unknown progress event")
    output={k:v for k,v in data.items() if k in METRICS and type(v) in (float,int) and 0<=v<10**20}
    return dict(phase=phase,**output)


def receipt(alias,phase,data):
    record=sanitize(phase,data)
    record["updated"]=datetime.now().astimezone().isoformat(timespec="seconds")
    # The UI receipt is replaceable telemetry. Durable job and data checkpoints
    # still fsync before publication, even on slow disks.
    atomic(alias_path(alias)/"progress.json",json.dumps(record).encode("ascii"),durable=False)


def report(alias):
    p=alias_path(alias)/"progress.json"
    require(p.is_file() and p.resolve()==p and p.stat().st_size<=4096,"No local progress report")
    raw=json.loads(p.read_text(encoding="ascii"))
    result=sanitize(raw["phase"],raw)
    result["updated"]=datetime.fromisoformat(raw["updated"]).isoformat(timespec="seconds")
    print(json.dumps(result))
