"""Restore operations shared by the desktop worker and isolated tests."""
import argparse
import sys

from runtime import activate
activate()
from catalog import engine, PROFILES, route
from connections import endpoint, probe
from dump import Dump, Stop, ident, require, parsed_backup
from job import Journal, emit, policy, run
from ob import DB
import stage_progress

# Add an engine here only after an integration run against that engine.
VALIDATED = {"oceanbase-mysql","sqlite","h2","derby","mysql","mariadb","tdsql","postgresql","opengauss","sqlserver","oracle","dm"}

class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2,"Invalid arguments. Use --help. Never pass passwords or full connection URLs.\n")


def options(argv=None):
    p=Parser(description=__doc__,allow_abbrev=False)
    p.add_argument('--engine','--db-type',help='explicit database and mode. Legacy default is oceanbase-mysql')
    modes=p.add_subparsers(dest='command',required=True)
    for mode in ['plan','preflight','restore','resume','verify','status','probe']:
        s=modes.add_parser(mode,allow_abbrev=False)
        s.add_argument('--engine','--db-type',dest='selected',help='catalog identifier')
        if mode in ('restore','resume','verify','status'):
            s.add_argument('--job-dir',required=True)
        if mode in ('status','probe'):
            continue
        s.add_argument('backup',help='UTF-8 uncompressed SQL file')
        s.add_argument('--source-db')
        s.add_argument('--database',required=mode!='plan',help='catalog, service name, or existing SQLite file')
        s.add_argument('--keep',action='append',default=[],metavar='TABLE')
        s.add_argument('--keep-before',metavar='TABLE',help='exclusive, in dump order')
        s.add_argument('--replace',action='append',default=[],metavar='TABLE',help='OceanBase MySQL only')
        s.add_argument('--large-rows',type=int,default=100000)
        s.add_argument('--data-only',action='store_true',help='portable INSERT/COPY into previously provisioned empty tables')
        s.add_argument('--expected-sha',help='pin an already reviewed file')
        if mode=='plan':
            continue
        s.add_argument('--host',help='hostname or IPv4 only, no URL')
        s.add_argument('--port',type=int)
        s.add_argument('--user',help='dedicated business account')
        s.add_argument('--schema',help='exact current schema, required for schema-aware drivers')
        s.add_argument('--server',help='Informix server alias')
        s.add_argument('--parallel',type=int,choices=list(range(1,17)),default=None)
        s.add_argument('--local',action='store_true',help='opt in to OceanBase in-memory LOAD DATA')
        s.add_argument('--ssl-ca',help='OceanBase TLS CA certificate')
        s.add_argument('--tls',action='store_true',help='verified JDBC TLS with local trust store')
        s.add_argument('--trusted-network',action='store_true',help='explicitly reviewed network or secure tunnel')
        s.add_argument('--batch-size',type=int,default=5000)
        if mode in ('restore','resume'):
            s.add_argument('--trial',action='store_true',help='explicitly designated isolated test target')
            s.add_argument('--apply',action='store_true',required=True,help='allow writes after review')
    a=p.parse_args(argv)
    if a.command=='status':
        return a
    require(not (a.engine and a.selected), 'Supply the engine only once')
    a.engine=engine(a.selected or a.engine or 'oceanbase-mysql')
    if a.command=='probe':
        return a
    legacy=a.engine=="oceanbase-mysql"
    require(a.large_rows>0,'--large-rows must be positive')
    if legacy:
        require(not a.data_only, 'OB fast path needs the original DDL')
        if a.database:
            ident(a.database)
            require(a.database.lower() not in {'sys','mysql','information_schema','oceanbase','performance_schema'},
                    'Business databases only')
    else:
        require(not a.replace, "Only OceanBase MySQL supports replacement")
    if a.command!='plan':
        if a.parallel is None:
            a.parallel = 8 if legacy else 4
        require(1<=a.batch_size<=20000,"Batch size must be 1..20000")
        require(not (a.tls and legacy or not legacy and (a.ssl_ca or a.local)), "Wrong TLS or loader option for engine")
        require(not (a.command in {'restore','resume'} and a.engine not in VALIDATED and not a.trial),
                "Untested target. Use an explicitly approved isolated trial before promotion.")
        if a.engine!='sqlite':
            a.port=PROFILES[a.engine].port if a.port is None else a.port
            require(a.host and a.user and 0<a.port<=65535, "Missing host, port or user")
        else:
            require(not any((a.host,a.user,a.port,a.schema,a.tls)), "SQLite takes a local file only")
    return a


def main(argv=None, *, secret=None, private=False, on_start=None, parsed_cache=None):
    a=options(argv)
    if a.command=="probe":
        emit(engine=a.engine,**probe(a.engine))
        return
    if a.command=="status":
        Journal(a.job_dir).status()
        return
    a.private=private
    a.on_start=on_start
    a.parsed_cache=parsed_cache
    if a.command!="plan" and a.engine!="sqlite":
        endpoint(a)
    if a.engine!="oceanbase-mysql":
        from portable import portable
        return portable(a,secret)
    d=parsed_backup(a,lambda:Dump(a.backup,a.source_db,a.database))
    if a.expected_sha:
        require(d.digest==a.expected_sha,'Reviewed backup changed')
    actions=policy(d,a)
    emit(sha256=d.digest,source=d.source,target=a.database,bytes=d.size,tables=len(d.tables),
         views=len(d.views),inserts=sum(len(t.batches) for t in d.tables.values()),
         rows=sum(t.rows for t in d.tables.values()),ignored_controls=d.ignored,skipped_drops=d.skipped_drops,
         kept=sum(x=='keep' for x in actions.values()),
         replacements=[k for k,x in actions.items() if x=='replace'],
         largest=sorted([(t.name,t.rows) for t in d.tables.values()],key=lambda x:-x[1])[:8])
    stage_progress.review(d,actions)
    if a.command=='plan':
        return d.digest
    stage_progress.report("connect")
    db=DB(a,secret)
    try:
        if a.command=='preflight':
            run(db,d,a,None)
        else:
            journal=Journal(a.job_dir,private=private,on_start=on_start)
            if a.command in ('resume','verify'):
                require(journal.file.is_file(),'Missing job.json')
            with journal as j:
                run(db,d,a,j)
        return d.digest
    finally:
        db.close()


if __name__=='__main__':
    try:
        main()
    except Stop as e:
        print('Stopped:',e,file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        print('Interrupted. Check status before resuming.',file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        # Driver and parser exception strings can include user SQL or row values.
        number=e.args[0] if e.args and isinstance(e.args[0],int) else '-'
        print('Stopped:',type(e).__name__,number,'(details redacted)',file=sys.stderr)
        sys.exit(3)
