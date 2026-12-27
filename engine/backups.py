"""Identify a logical backup before opening a database. Never extract archive paths."""
from contextlib import contextmanager
import gzip
from pathlib import Path
import shutil
import tempfile
import zipfile
import zlib

from dump import Stop, require
from stage_progress import report

MIB = 1024 * 1024
RESERVE = 512 * MIB
MAX_UNPACK = 64 * 1024 * MIB
PG = "这是 PostgreSQL 专用归档。请使用 pg_restore，或重新导出为纯文本 SQL。"
MSSQL = "这是 SQL Server 原生备份。请用 SSMS 的「还原数据库」或 RESTORE DATABASE；也可以另行生成 SQL 脚本。"
ORACLE = ("Oracle .dmp 常由 Data Pump 导出，需由有权限的用户在服务器目录中用 impdp 导入。"
          "旧版 exp 文件使用 imp。也可以从 SQL Developer 导出含 INSERT 的 SQL 脚本。")
NATIVE = {
    ".dmp": ORACLE, ".bak": MSSQL, ".trn": MSSQL, ".bacpac": "请使用 SqlPackage 或 SSMS 导入 BACPAC。",
    ".mdf": "这是 SQL Server 数据文件。请在 SQL Server 中管理数据库文件。",
    ".dbf": "原生数据文件不能直接作为 SQL 脚本执行。请先确认来源和备份方式。",
    ".csv": "CSV 只包含行数据。请先建立表和列映射，或将数据导出为 INSERT 脚本。",
    ".7z": "请先在本机解压 7z，选择其中的 SQL 脚本。",
    ".rar": "请先在本机解压 RAR，选择其中的 SQL 脚本。",
}
FORMATS = {"sql": "SQL", "gzip": "Gzip", "zip": "ZIP"}
FILTERS = ("SQL 备份 (*.sql *.SQL *.sql.gz *.gz *.zip *.ddl *.dml *.dump *.backup);;"
           "原生备份（查看处理建议） (*.dmp *.bak *.trn *.bacpac *.dbf *.mdf *.tar);;所有文件 (*)")


def classify(path):
    path = Path(path)
    require(path.is_absolute() and path.is_file(), "请先选择可读取的本机备份。")
    with path.open("rb") as stream:
        head = stream.read(4096)
    require(head, "备份是空文件。请核对导出是否已完成。")
    ext = path.suffix.lower()
    if head.startswith(b"PGDMP") or (head[257:262] == b"ustar" and b"toc.dat" in head):
        raise Stop(PG)
    if head.startswith(b"TAPE"):
        raise Stop(MSSQL)
    if head.startswith(b"SQLite format 3"):
        raise Stop("这是 SQLite 数据库文件。请在目标库选择它，或在「快速导出」中选择它生成 SQL 备份。")
    if ext in NATIVE:
        raise Stop(NATIVE[ext])
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if ext in {".zip", ".gz"}:
        raise Stop("压缩文件的内容和扩展名不匹配。请检查文件是否完整。")
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise Stop("文本编码为 UTF-16 或 UTF-32。请先转换为 UTF-8。")
    if b"\0" in head:
        if ext in {".dump", ".backup"}:
            raise Stop(PG)
        raise Stop("检测到二进制文件或不兼容的文本编码。请选择 UTF-8 SQL 脚本。")
    if ext == ".tar":
        raise Stop("不直接处理 TAR 归档。PostgreSQL 的 TAR 备份请使用 pg_restore。")
    require(ext in {".sql", ".ddl", ".dml", ".dump", ".backup", ".txt"},
            "请选择 UTF-8 格式的 SQL、Gzip 或仅含一个 SQL 文件的 ZIP。")
    return "sql"


def _copy_limited(source, dest, expected=0):
    total = 0
    report("unpack", total, expected)
    with dest.open("xb") as out:
        while block := source.read(MIB):
            total += len(block)
            require(total <= MAX_UNPACK, "解压后超过 64 GiB。请先使用本机工具解压并核对磁盘容量。")
            if total == len(block) or total % (32 * MIB) < len(block):
                require(shutil.disk_usage(dest.parent).free >= RESERVE + 32 * MIB,
                        "本机临时盘剩余空间不足。请在空间充足的磁盘解压后再选择 SQL。")
            out.write(block)
            report("unpack", total, expected)


def _unpack(archive, kind, output):
    try:
        if kind == "gzip":
            with gzip.open(archive, "rb") as source:
                _copy_limited(source, output)
        else:
            with zipfile.ZipFile(archive) as z:
                members = [i for i in z.infolist() if not i.is_dir()]
                require(len(members) == 1 and members[0].filename.lower().endswith(".sql"),
                        "ZIP 中只能有一个 .sql 文件。请先解压并选择需要还原的脚本。")
                item = members[0]
                require(not item.flag_bits & 1 and item.external_attr >> 28 != 10,
                        "不支持加密 ZIP 或符号链接。请先解压并核对文件。")
                require(item.file_size <= MAX_UNPACK and
                        item.file_size + RESERVE <= shutil.disk_usage(output.parent).free,
                        "解压需要足够的临时空间且不能超过 64 GiB。请在本机另行解压。")
                with z.open(item) as source:
                    _copy_limited(source, output, item.file_size)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, gzip.BadGzipFile, EOFError,
            zlib.error, NotImplementedError, RuntimeError) as exc:
        if isinstance(exc, Stop):
            raise
        raise Stop("无法完整读取压缩备份。请检查压缩算法、文件完整性和加密状态。") from None


@contextmanager
def prepare(path):
    """Yield the same decompressed snapshot for preflight, execution and verification."""
    report("identify")
    archive = Path(path)
    kind = classify(archive)
    if kind == "sql":
        yield archive
        return
    with tempfile.TemporaryDirectory(prefix="sqlrk-") as base:
        output = Path(base).resolve() / "input.sql"
        _unpack(archive, kind, output)
        require(classify(output) == "sql", "不支持嵌套压缩。请先解压，选择单个 SQL 文件。")
        yield output
