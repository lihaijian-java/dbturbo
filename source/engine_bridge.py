"""A single short-lived, private worker per request. Its stdin is never a command shell."""
from contextlib import closing,redirect_stdout
from pathlib import Path
import json, os, re, sys, time, threading
from runtime import ALIAS, BASE
from backups import classify, prepare
from driver_store import install, use_local
from dump import Stop, require
from catalog import PROFILES,route
from restore import options,main,VALIDATED
from connections import JDBC, SQLite, endpoint, probe
from ob import DB
from privacy import SETTINGS, alias_path, read_profile, atomic, seal, unseal, history, receipt
from job import Journal
import local_worker as engine

RUNNABLE=[key for key in PROFILES if route(key) in ('ob-fast','jdbc','sqlite3')]
TLS_ENGINES={'mysql','mariadb','tdsql','postgresql','sqlserver'}
ACTIONS={'plan','connect','preflight','restore','verify','resume'}
KEYS={'tables','views','rows','kept','indexes','objects','bytes','write_rows','attempted_rows','written',
      'elapsed','rows_per_second','data_only_eta_seconds','expected','ordinal','table_index'}
STAGES={'verified','checked','cancelled','failed','paused','planned','connected','probed','listed','exported'}
TRANSLATIONS=[
    ('an existing table or view','目标已有同名表或视图。请检查目标并设置要保留的表。'),
    ('same target','当前连接有冲突。请停止其他写入并重新预检。'),
    ('active','目标库仍有正在使用的会话，请核实是否有并发写入。'),
    ('another target session','目标库仍有活动会话，请先核对其他写入。'),
    ('missing, protected or conflicting','目标对象缺失、被保护或同名冲突，请核对保留和重建范围。'),
    ('invalid username','用户名格式不正确，请核对是否包含空格或不支持的字符。'),
    ('use a business','请使用业务库，不允许写入系统库。'),
    ('business catalog','请核对业务库和模式名称。'),
    ('unsupported jdbc','驱动与目标连接不匹配，请核对数据库类型。'),
    ('unsupported sql','SQL 包含尚未支持的语法或对象。请核对导出方言。'),
    ('unknown or conflicting','表名不存在或策略冲突，请核对保留和重建范围。'),
    ('unknown --keep','找不到分界表，请核对 SQL 中的实际表名。'),
    ('ambiguous','对象或提交状态不明确。请先检查目标，不要手工修改断点。'),
    ('uncertain','提交状态不明确，已停止自动重放。请先核对目标数据。'),
    ('not empty','目标表不为空，请使用空表或检查保留策略。'),
    ('tls','请提供有效证书，或确认目标网络和安全隧道已经核实。'),
    ('select an existing sqlite','请选择已有的本地 SQLite 文件，且不能与 SQL 备份相同。'),
    ('job is busy','有另一个还原任务正在执行，请稍后再试。'),
    ('file, target or policy','文件、目标或表策略与原任务不符。请恢复原设置。'),
    ('schema','模式或结构不匹配，请核对数据库当前模式和备份定义。'),
    ('checksum','数据校验不一致，请保留现场核查。'),
    ('not found','没有找到所需对象，请检查备份及目标。'),
    ('unavailable for this windows','无法解密此记录。请切回创建它的 Windows 账户。')
]


def short_error(exc):
    if isinstance(exc,Stop):
        message=str(exc)[:280]
        if re.search('[一-龥]',message):return message
        for part,hint in TRANSLATIONS:
            if part in message.lower():return hint+'\n'+message
        return '已安全停止，请检查备份、目标和选项。\n'+message
    if isinstance(exc,(PermissionError,OSError)):
        return '无法访问文件或建立连接，请核对本机权限、文件路径和目标网络。'
    if isinstance(exc,(ImportError,ModuleNotFoundError)):
        return '本机组件加载失败，请从完整发行包重新启动并执行环境自检。'
    if isinstance(exc,UnicodeError):
        return '文件编码不匹配，请使用 UTF-8 编码的 SQL 备份。'
    if isinstance(exc,SystemExit):return '连接参数不完整或格式有误，请核对主机、端口、模式和用户名。'
    # Never echo arbitrary driver messages (including SQL values or a URL).
    code=exc.args[0] if getattr(exc,'args',None) else None
    state=None
    try:
        if hasattr(exc,'getSQLState'):state=str(exc.getSQLState())
        if hasattr(exc,'getErrorCode'):code=int(exc.getErrorCode())
    except Exception:pass
    if code in (1045,1017,18456) or (state and state.startswith("28")):
        return '身份验证失败。请核对业务用户、租户和密码，不要反复尝试。'
    if code in (2002,2003,2005,2013,12541) or (state and state.startswith("08")):
        return '无法连接目标。请检查主机、端口、网络和证书。'
    if code in (1049,1044):return '未找到目标数据库或当前账号没有访问权限。'
    info=[]
    if isinstance(code,int):info.append(str(code))
    if state and re.fullmatch('[0-9A-Z]{5}',state):info.append('SQLState '+state)
    return '操作未完成，请核对连接、权限、SQL 方言和目标空间。'+('  ·  '+' / '.join(info) if info else '')


def jobs():
    items=[]
    for p in history(ALIAS):
        try:
            state=Journal(p,private=True)
            data=state.read(state.file)
            names=data['order']
            config=read_profile(ALIAS,p.name)
            note=p/'status.bin'
            detail=unseal(note.read_bytes()) if note.is_file() and note.resolve()==note else {}
            kind=data['bind'].get('engine','oceanbase-mysql')
            phase=detail.get('state','ready' if data.get('complete') else 'interrupted')
            if phase=='verified' and not data.get('complete'):phase='interrupted'
            items.append(dict(id=p.name,config=config,kind=kind,phase=phase,
                    rows=data['rows'],tables=len(names),stamp=max(state.file.stat().st_mtime,
                    note.stat().st_mtime if note.is_file() else 0),complete=data.get('complete',False)))
        except Exception:
            items.append(dict(id=p.name,config={},kind='',phase='locked',rows=0,tables=0,
                              stamp=(p/'job.json').stat().st_mtime,complete=False))
    return items


def validate_form(v,action):
    require(action in ACTIONS and isinstance(v,dict) and not set(v)-SETTINGS,'参数不完整。')
    k=v.get('engine')
    require(k in RUNNABLE,'请选择有可用驱动的数据库。')
    for key,val in v.items():
        require(type(val) in (bool,str) and (type(val)!=str or (len(val)<=8192 and not any(c in val for c in '\x00\r\n'))),
                '参数包含不支持的字符。')
    if v.get('parallel'):
        require(v['parallel'] in {str(i) for i in range(1,17)},'并行连接数应在 1 到 16 之间。')
    if action!='connect':
        p=Path(v.get('backup',''))
        classify(p)
    if action=='plan':return
    require(bool(v.get("database")),'请选择或填写目标数据库。')
    if k=='sqlite':
        db=Path(v["database"])
        require(db.is_absolute() and db.is_file() and db.resolve()!=Path(v.get("backup","")).resolve()
                and not db.resolve().is_relative_to(BASE),'请使用独立的本地 SQLite 文件。')
    else:
        require(v.get('host') and v.get('user'),'请填写目标主机和业务用户。')
        require(re.fullmatch('[0-9]{1,5}',v.get('port','')) and 0<int(v['port'])<65536,'端口应在 1 到 65535 之间。')
        require(not v.get('tls') or k in TLS_ENGINES,'当前驱动需要专网或经过验证的安全隧道。')
        if PROFILES[k].family!='mysql':require(v.get('schema'),'请输入目标数据库的当前模式。')
        if k=='informix':require(v.get('server'),'请填写 Informix 服务别名。')
    if k not in VALIDATED and action in ('resume','restore'):
        require(v.get('trial'),'此适配器只允许写入隔离试验库。请在还原选项中确认目标。')
    if action in ('verify','resume'):
        require(re.fullmatch('[a-f0-9]{24}',v.get('job','')),'请从任务记录选择需要继续的任务。')


def describe(v):
    fields=['plan',v['backup'],'--engine',v['engine']]
    for k in ('source_db','keep_before'):
        if v.get(k):fields+=['--'+k.replace('_','-'),v[k]]
    for k in ('keep','replace'):
        if v.get(k):
            for name in v[k].split(','):fields+=['--'+k,name.strip()]
    if v.get('data_only'):fields+=['--data-only']
    events=engine.Events(ALIAS)
    with redirect_stdout(events):
        events.status("planning")
        digest=main(fields)
    engine.send(phase="planned",sha256=digest,**events.counts)


def connection_args(v):
    args=['preflight',v.get('backup') or 'connection-check.sql','--engine',v['engine'],'--database',v['database']]
    for k in ('host','port','user','schema','server','ssl_ca'):
        if v.get(k):args+=['--'+k.replace('_','-'),v[k]]
    for k in ('trusted_network','tls','local'):
        if v.get(k):args.append('--'+k.replace('_','-'))
    return options(args)


def connect(v,secret):
    a=connection_args(v)
    if a.engine=='sqlite':db=SQLite(a)
    else:
        endpoint(a)
        db=DB(a,secret) if a.engine=='oceanbase-mysql' else JDBC(a,secret)
    with closing(db):pass
    engine.send(phase='connected')


class Paused(Exception):
    pass


def process(payload):
    action=payload.get('action')
    if action in ('probe','install'):
        key=payload['engine']
        require(key in RUNNABLE,'请选择可用的数据库类型。')
        if action == 'install':
            install(key)
        elif payload.get('driver'):
            use_local(key, payload['driver'])
        result=probe(key)
        engine.send(phase='probed',engine=key,version=str(result.get('version','')),available=bool(result["available"]))
        return
    v=payload['values']
    secret=payload.pop('password','')
    exporting = action in ('tables','export','source_connect')
    validate_form(v,'connect' if exporting else action)
    if action=='plan':
        with prepare(v['backup']) as sql:
            return describe({**v, 'backup':str(sql)})
    if v['engine']!='sqlite':require(type(secret)==str and 0<len(secret)<=8192,'请在客户端输入本次密码。')
    if payload.get('driver'):
        use_local(v['engine'], payload['driver'])
    if exporting:
        from export_source import source
        from exporter import export_request
        a=connection_args(v)
        if action=='source_connect':
            with source(a,secret):pass
            return engine.send(phase='connected')
        cancelled=threading.Event()
        def cancel_reader():
            try:
                if os.read(0,64).strip()==b'cancel':cancelled.set()
            except OSError:pass
        watching=False
        def progress(**msg):
            nonlocal watching
            # The JVM may inspect standard handles during startup on Windows.
            # Start the pipe reader only once the connection is established.
            if not watching and msg.get('stage')=='reading':
                threading.Thread(target=cancel_reader,daemon=True).start()
                watching=True
            engine.send(**msg)
        return export_request(a,secret,payload.get('export'),BASE,progress,cancelled.is_set,
                              listing=action=='tables')
    if action=='connect':return connect(v,secret)
    requested=threading.Event()
    def watch():
        try:
            if os.read(0,64).strip()==b'pause':requested.set()
        except OSError:pass
    original=engine.send
    announced=False
    def emit(**message):
        nonlocal announced
        if message.get('phase') in ('restore','resume') and not announced:
            announced=True
            threading.Thread(target=watch,daemon=True).start()
        if message.get('phase')=='failed' and requested.is_set():return
        original(**message)
    engine.send=emit
    base_update=Journal.update
    def update(journal,key,part,phase,**params):
        base_update(journal,key,part,phase,**params)
        if requested.is_set() and (phase in ('done','loaded') or (phase=='loading' and 'batch' in part)):
            raise Paused()
    Journal.update=update
    def mark(state):
        if not v.get('job') or not re.fullmatch('[a-f0-9]{24}',v['job']):return
        p=alias_path(ALIAS)/'jobs'/v['job']
        if p.resolve()==p and (p/'job.json').is_file():
            atomic(p/'status.bin',seal({'state':state}))
    try:
        with prepare(v['backup']) as sql:
            engine.work(ALIAS,action,v,secret,prepared=sql)
    except Paused:
        mark('paused')
        receipt(ALIAS,'stopped',{})
        original(phase='paused')
    except BaseException:
        if announced or action=='verify':
            try:mark('failed')
            except Exception:pass
        raise
    else:
        if announced or action=='verify':mark('verified')
    finally:
        Journal.update=base_update
        engine.send=original


def worker():
    try:
        text=sys.stdin.readline(512*1024)
        if not text.endswith('\n'):raise Stop("未收到完整的本机请求。")
        payload=json.loads(text)
        del text
        process(payload)
        return 0
    except BaseException as exc:
        engine.send(phase='error',reason=short_error(exc))
        return 2
