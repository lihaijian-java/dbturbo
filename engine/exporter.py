"""Stream a logical export, validate it with the restore parser and publish without replacement."""
from contextlib import ExitStack
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import gzip
import json
import os
import shutil
import zipfile

from backups import MAX_UNPACK, MIB, RESERVE
from dump import Dump, Stop, require
from export_source import Dialect, source, table_names, read_table
from logical import Logical, NUM
from stage_progress import observe
import re

DATA_ONLY = {'mysql','mariadb','tdsql','postgresql','sqlite'}
NUMBER = re.compile(NUM)


MAX_SELECTION = 100000


def _catalog_hash(names):
    raw = json.dumps(names, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return sha256(raw).hexdigest()


def selection_packet(names, selected):
    """Large selections fit one private request. Never interpret positions in a changed catalog."""
    if len(selected) <= 96:
        return selected
    require(len(names) <= MAX_SELECTION, '表清单过长，请缩小源库范围。')
    selected = set(selected)
    bits = bytearray((len(names)+7)//8)
    for i, name in enumerate(names):
        if name in selected:
            bits[i//8] |= 1 << (i%8)
    require(sum(b.bit_count() for b in bits) == len(selected), '请刷新表清单。')
    return dict(catalog=_catalog_hash(names), picked=bits.hex())


def resolve_selection(names, chosen):
    if chosen is None:
        return names
    changed = '源库表清单已变化，请重新选择表。'
    if isinstance(chosen, dict):
        require(set(chosen) == {'catalog','picked'} and len(names) <= MAX_SELECTION and
                chosen['catalog'] == _catalog_hash(names), changed)
        raw = chosen['picked']
        require(type(raw) == str and len(raw) == 2*((len(names)+7)//8) and
                re.fullmatch('[0-9a-f]+', raw), changed)
        mask = bytes.fromhex(raw)
        chosen = [name for i,name in enumerate(names) if mask[i//8] & (1 << (i%8))]
        require(sum(b.bit_count() for b in mask) == len(chosen), changed)
    require(isinstance(chosen,list) and chosen and all(type(n)==str for n in chosen)
            and len(set(chosen))==len(chosen) and set(chosen)<=set(names), changed)
    return chosen


def send_catalog(names, send):
    require(0 < len(names) <= MAX_SELECTION and all(0 < len(name) <= 256 for name in names),
            '可选表清单过长，可使用全部表导出，或缩小读取账号的可见范围。')
    # Even non-BMP identifiers escaped as ASCII fit the worker's 512 KiB line limit.
    for start in range(0,len(names),128):
        send(phase='catalog_chunk', offset=start, names=names[start:start+128])
    send(phase='listed', entries=len(names), catalog=_catalog_hash(names))


def checked_catalog(names, event):
    require(len(names)==event.get('entries') and _catalog_hash(names)==event.get('catalog'),
            '未能完整接收表清单，请重新读取。')
    return names


class Cancelled(Exception):
    pass


def file_path(filename, base):
    require(isinstance(filename,str) and filename and len(filename)<8192 and not any(c in filename for c in '\0\r\n'),
            '请先选择备份保存位置。')
    path = Path(filename)
    require(path.is_absolute() and path.name.lower().endswith(('.sql','.sql.gz','.zip')) and path.parent.is_dir()
            and not (os.name == 'nt' and (':' in str(path)[len(path.drive):] or path.is_reserved())),
            '请使用有效的绝对路径，文件名以 .sql、.sql.gz 或 .zip 结尾。')
    path = path.parent.resolve(strict=True) / path.name
    require(not path.is_relative_to(Path(base).resolve()), '备份需保存在应用目录以外。')
    require(not os.path.lexists(path), '文件已存在。为保留原有备份，请使用新的文件名。')
    require(shutil.disk_usage(path.parent).free > RESERVE, '目标磁盘剩余空间不足 512 MiB。')
    return path


def literal(val, d):
    if val is None:
        return 'NULL'
    t=type(val)
    if t is str:
        text=val
    elif t is int:
        text=str(val)
        require(len(text)<1024, '存在超长或非有限数值，未生成备份。')
        return text
    elif isinstance(val, bytes):
        return '0x'+val.hex() if d.family == 'tsql' and val else "X'" + val.hex() + "'"
    elif isinstance(val, bool):
        if d.mysql or d.family in ('tsql','oracle'):
            return '1' if val else '0'
        return 'TRUE' if val else 'FALSE'
    elif isinstance(val,(int,Decimal,float)):
        text = str(val)
        require(len(text)<1024 and NUMBER.fullmatch(text), '存在超长或非有限数值，未生成备份。')
        return text
    else:
        text = str(val)
    if d.mysql:
        # Escape existing backslashes before introducing any new ones.
        text = (text.replace("\\","\\\\").replace("'","''").replace("\0",r"\0")
                .replace("\n",r"\n").replace("\r",r"\r").replace("\x1a",r"\Z"))
    else:
        require('\0' not in text, '文本中含有 NUL 字符，请使用原生导出。')
        text = text.replace("'","''")
    return ("N'" if d.family == 'tsql' else "'") + text + "'"


class Progress:
    def __init__(self, send, cancelled):
        self.send = send
        self.cancelled = cancelled
        self.start = monotonic()
        self.last = 0
        self.size = self.rows = self.done = self.count = 0
        self.stage = 'reading'
        self.completed = self.total = 0
        self.read_start = None
        self.table_start = 0

    def check(self):
        if self.cancelled():
            raise Cancelled()

    def scanned(self, phase, stage, completed, total):
        self.event(completed=completed, total=total)

    def event(self, stage=None, *, completed=None, total=0):
        self.check()
        now = monotonic()
        if stage:
            self.stage = stage
            self.completed = self.total = 0
            if stage == 'reading':
                self.read_start = now
        if completed is not None:
            self.completed, self.total = completed, total
        if not stage and now - self.last < 0.2 and not (total and completed == total):
            return
        self.last = now
        elapsed = now - self.start
        self.send(phase='exporting', stage=self.stage, tables=self.count, objects=self.done,
                  rows=self.rows, bytes=self.size, elapsed=round(elapsed,2),
                  rows_per_second=(int(self.rows/max(now-self.read_start,0.01))
                                   if self.stage=='reading' and self.read_start is not None else 0),
                  units=self.completed, total_units=self.total,
                  current_rows=self.rows-self.table_start)


def write_table(stream, table, d, name, only, progress):
    head = ('INSERT INTO ' + d.q(name) + ' ' + d.cols(table.columns) + ' VALUES\n').encode()
    if not only:
        require(bool(table.ddl), '源表没有可读取的建表定义。')
        stream.write((table.ddl.strip()+';\n').encode())
    rows = []
    batch = 0
    total = 0

    def flush():
        nonlocal batch
        if not rows:
            return
        stream.write(head)
        stream.write(b',\n'.join(rows))
        stream.write(b';\n')
        progress.rows += len(rows)
        progress.size = stream.tell()
        if (progress.size % (32*MIB)) < batch + len(head) + 4:
            require(shutil.disk_usage(Path(stream.name).parent).free > RESERVE, '导出中止，目标磁盘空间不足。')
        progress.event()
        rows.clear()
        batch = 0

    for row in table.rows:
        require(len(row)==len(table.columns), '源表列数发生变化，请停止并发写入后再试。')
        item = ('('+','.join([literal(val,d) for val in row])+')').encode()
        require(len(item) <= 16*MIB, '单行编码后超过 16 MiB，请将大对象分开导出。')
        if batch + len(item) > MIB or len(rows) >= 500:
            flush()
        rows.append(item)
        batch += len(item)+2
        total += 1
        if total % 64 == 0:
            progress.check()
    flush()
    if not only:
        for index in table.indexes:
            stream.write((index.strip()+';\n').encode())
    return total


def compress(sql, dst, digest, progress):
    require(sql.stat().st_size <= MAX_UNPACK, '压缩备份的 SQL 上限为 64 GiB，请改用 .sql 文件。')
    total = sql.stat().st_size
    progress.event('compress', completed=0, total=total)
    with ExitStack() as stack:
        src = stack.enter_context(sql.open('rb'))
        out = stack.enter_context(dst.open('xb'))
        if dst.suffix == '.gz':
            writer = stack.enter_context(gzip.GzipFile(filename='', fileobj=out, mode='wb', compresslevel=1, mtime=0))
        else:
            z = stack.enter_context(zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1))
            writer = stack.enter_context(z.open('backup.sql','w',force_zip64=True))
        while block := src.read(MIB):
            writer.write(block)
            progress.event(completed=src.tell(), total=total)
    progress.event('check_zip', completed=0, total=total)
    checked = 0
    check = sha256()
    with ExitStack() as stack:
        if dst.suffix == '.gz':
            reader = stack.enter_context(gzip.open(dst,'rb'))
        else:
            z = stack.enter_context(zipfile.ZipFile(dst))
            reader = stack.enter_context(z.open('backup.sql'))
        while block := reader.read(MIB):
            checked += len(block)
            require(checked<=total, '压缩包展开体积异常。')
            check.update(block)
            progress.event(completed=checked, total=total)
    require(check.hexdigest()==digest,'压缩包回读校验失败，未生成备份。')


def publish(src, dst):
    with src.open('r+b') as f:
        os.fsync(f.fileno())
    try:
        if os.name == 'nt':
            os.rename(src, dst)  # Windows MoveFile without REPLACE_EXISTING.
        else:
            os.link(src, dst)  # Same directory tree. Atomic even if another process wins.
    except FileExistsError:
        raise Stop('导出时出现同名文件，已保留原文件。请更换名称。') from None


def run_export(a, password, request, base, send, cancelled):
    progress = Progress(send,cancelled)
    require(isinstance(request,dict), '导出参数不完整。')
    dst = file_path(request.get('file'),base)
    only = request.get('data_only',False)
    require(type(only)==bool and (not only or a.engine in DATA_ONLY), '此类型请使用「表结构和数据」。')
    structure_only = request.get('structure_only',False)
    require(type(structure_only)==bool and not (only and structure_only),'导出内容设置冲突。')
    chosen = request.get('tables')
    d = Dialect(a.engine)
    counts = {}
    with TemporaryDirectory(prefix='.sqlrk-',dir=dst.parent) as folder:
        sql = Path(folder)/'backup.sql'
        progress.event('connecting')
        with source(a,password) as db, sql.open('xb',buffering=MIB) as stream:
            progress.event('catalog')
            available = table_names(db)
            chosen = resolve_selection(available, chosen)
            progress.count = len(chosen)
            progress.event('ddl' if structure_only else 'reading')
            for name in chosen:
                progress.table_start = progress.rows
                progress.check()
                with read_table(db,d,name,only,structure_only=structure_only) as table:
                    total = write_table(stream,table,d,name,only,progress)
                if total or not only:
                    counts[name] = total
                progress.done += 1
                progress.size = stream.tell()
                progress.event(completed=progress.done, total=progress.count)
            stream.flush()
        require(counts, '所选表均为空，请改用「表结构和数据」。')
        progress.event('checking',completed=0,total=sql.stat().st_size)
        try:
            with observe(progress.scanned):
                parsed = (Dump(sql,checkpoint=progress.check) if d.key=='oceanbase-mysql'
                          else Logical(sql,d.key,data_only=only,checkpoint=progress.check))
        except Stop:
            raise Stop('生成的 SQL 未通过本工具还原预检。请检查特殊列、外键、索引和表选项，或缩小所选表范围。') from None
        require(not getattr(parsed,'views',{}) and not parsed.ignored and
                counts == {t.name:t.rows for t in parsed.tables.values()}, '导出的表名或行数回读校验失败。')
        final = sql
        if dst.suffix.lower() != '.sql':
            final = Path(folder)/('backup' + dst.suffix.lower())
            compress(sql,final,parsed.digest,progress)
        size = final.stat().st_size
        progress.event('publishing')
        publish(final,dst)
    elapsed = monotonic()-progress.start
    send(phase='exported',tables=len(counts),rows=progress.rows,bytes=size,sha256=parsed.digest,
         elapsed=round(elapsed,2),rows_per_second=int(progress.rows/max(elapsed,0.01)))


def export_request(a, password, request, base, send, cancelled, *, listing=False):
    if listing:
        send(phase='exporting',stage='connecting')
        with source(a,password) as db:
            send(phase='exporting',stage='catalog')
            names = table_names(db)
        send_catalog(names,send)
        return
    try:
        run_export(a,password,request,base,send,cancelled)
    except Cancelled:
        send(phase='cancelled')
