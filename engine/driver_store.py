"""Per-user cache for pinned artifacts. Optional third-party code needs explicit trust."""
import atexit
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

from dump import Stop, require

MAX_FILE = 64 * 1024**2
MAX_SET = 128 * 1024**2
MAVEN = "https://repo.maven.apache.org/maven2/"
JARS = Path(__file__).resolve().parents[1] / "assets" / "jdbc"
_SESSION = None


def manifest():
    from build_info import LOCK_SHA
    raw = (JARS / "manifest.json").read_bytes()
    require(sha256(raw).hexdigest() == LOCK_SHA, "驱动清单校验失败，请重新获取完整的客户端。")
    return {name: dict(row, file=name) for name, row in json.loads(raw).items()}


def cache():
    root = Path(os.environ["LOCALAPPDATA"]) / "SqlRestoreKit" / "drivers"
    require(root.is_absolute() and root.resolve() == root, "驱动目录不能是链接。")
    return root


def bundled(item):
    return (JARS / item["file"]).is_file()


def artifact_path(item):
    if bundled(item):
        path = JARS / item["file"]
        require(path.is_absolute() and path.resolve() == path, "内置驱动路径异常。")
        return path
    digest = item["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", digest), "驱动摘要格式错误。")
    target = cache() / digest / "driver.jar"
    require(target.resolve() == target, "驱动缓存路径异常，请核对本机目录。")
    return target


def artifacts(stems, items=None):
    if items is None:
        items = manifest()
    selected = []
    for stem in stems.split():
        names = [n for n in items if re.fullmatch(re.escape(stem) + r"-[0-9][\w.-]*\.jar", n)]
        require(len(names) == 1, "驱动版本不明确。请核对发行包。")
        selected.append(items[names[0]])
    return selected


def recommendation(key, items=None):
    from catalog import PROFILES, route
    return artifacts(PROFILES[key].jars, items) if route(key) == "jdbc" else []


def installed(key, rows=None):
    # A cheap hint for the table. Actual loads always verify bytes.
    try:
        for row in recommendation(key) if rows is None else rows:
            path = artifact_path(row)
            if not path.is_file() or path.stat().st_size != row['size']:
                return False
        return True
    except (OSError, Stop):
        return False


def verified(item):
    p = artifact_path(item)
    require(p.is_file(), "尚未安装推荐驱动。请在「驱动中心」下载或选择本地 JAR。")
    require(p.stat().st_size == item["size"] and item["size"] <= MAX_FILE
            and sha256(p.read_bytes()).hexdigest() == item["sha256"],
            "驱动校验不通过。请在「驱动中心」重新获取推荐版本。")
    # Some JDBC manifests reference adjacent class-path entries. Never load them implicitly.
    if p.parent == JARS:
        require({q.name for q in JARS.iterdir()} <= set(manifest()) | {"manifest.json"}, "驱动目录包含额外文件。")
    else:
        require(set(p.parent.iterdir()) == {p}, "驱动版本目录包含额外文件，请核对后重试。")
    return str(p)


def preserve_optional(names):
    """Keep only verified optional drivers on this machine for an in-app upgrade."""
    if not names:
        return
    rows = manifest()
    root = cache()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(root.resolve() == root, "请核对本机驱动目录。")
    for name in names:
        item = rows[name]
        digest = item["sha256"]
        require(re.fullmatch("[0-9a-f]{64}", digest) and bundled(item), "请检查内置驱动。")
        src = Path(verified(item))
        target = root / digest / "driver.jar"
        require(target.resolve() == target, "请核对驱动位置。")
        target.parent.mkdir(mode=0o700, exist_ok=True)
        if not target.exists():
            raw = src.read_bytes()
            require(len(raw) == item["size"] and sha256(raw).hexdigest() == digest, "驱动校验失败。")
            with tempfile.TemporaryDirectory(dir=root) as temp:
                part = Path(temp) / "pinned.jar"
                with part.open("xb") as out:
                    out.write(raw)
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.link(part, target)
                except FileExistsError:
                    pass
        require(target.resolve() == target and target.is_file() and
                set(target.parent.iterdir()) == {target} and target.stat().st_size == item["size"]
                and sha256(target.read_bytes()).hexdigest() == digest, "本机已有驱动与内置版本不符。")


def pinned_jars(stems):
    return [verified(item) for item in artifacts(stems)]


def source_url(item):
    group, artifact, version = item["source"].split(":")
    require(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value)
                for value in (group, artifact, version)), "无效的驱动来源。")
    return MAVEN + group.replace(".", "/") + f"/{artifact}/{version}/{artifact}-{version}.jar"


def _fetch(item):
    # Use the OS certificate store. No shell, connection strings, credentials or app telemetry.
    require(not bundled(item), "内置驱动校验失败，请重新获取完整的应用。")
    curl = Path(os.environ["SystemRoot"]) / "System32/curl.exe" if sys.platform == "win32" else Path("/usr/bin/curl")
    require(curl.is_file(), "未找到系统 curl，请使用本地 JAR。")
    require(0 < item["size"] <= MAX_FILE, "推荐驱动超出大小限制。")
    temp = cache() / "download"
    temp.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(temp.resolve() == temp, "下载目录不能是链接。")
    with tempfile.TemporaryDirectory(dir=temp) as work:
        part = Path(work) / "artifact"
        try:
            result = subprocess.run([
                str(curl), "-q", "--proto", "=https", "--fail", "--silent",
                "--connect-timeout", "12", "--max-time", "100", "--max-filesize", str(item["size"]),
                "--output", str(part), source_url(item)
            ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
               creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0, timeout=110)
        except (OSError, subprocess.TimeoutExpired):
            raise Stop("驱动下载超时或系统网络组件不可用，请稍后再试或选择本地 JAR。") from None
        require(result.returncode == 0 and part.is_file(), "无法从 Maven Central 下载驱动。请核对网络，或离线导入可信 JAR。")
        require(part.stat().st_size == item["size"] and sha256(part.read_bytes()).hexdigest() == item["sha256"],
                "下载内容与推荐版本摘要不一致，未安装。")
        dest = artifact_path(item)
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        require(dest.resolve() == dest, "不安全的驱动位置。")
        os.replace(part, dest)
    verified(item)


def install(key):
    rows = recommendation(key)
    require(rows, "当前内置适配器无需下载 JDBC。")
    for item in rows:
        try:
            verified(item)
        except Stop:
            _fetch(item)


def _inspect(data, cls):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as jar:
            names = jar.namelist()
            require(len(names) <= 65000 and len(names) == len(set(names)), "JAR 条目过多或包含重名文件。")
            if "META-INF/MANIFEST.MF" in names:
                meta = jar.getinfo("META-INF/MANIFEST.MF")
                require(meta.file_size <= 2 * 1024**2, "JAR 清单异常。")
                manifest_text = re.sub(rb"\r?\n ", b"", jar.read(meta)).decode("utf-8", "replace")
                for cp in re.findall(r"(?im)^Class-Path:\s*([^\r\n]*)", manifest_text):
                    require(all(re.fullmatch(r"[\w.-]+\.jar", s) for s in cp.split()),
                            "JAR 含外部 Class-Path，请选择独立的厂商 JDBC 包。")
            require(not any(n.startswith("META-INF/INDEX.LIST") for n in names),
                    "JAR 引用了外部索引，请使用独立的厂商 JDBC 包。")
            return cls.replace(".", "/") + ".class" in names
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError):
        raise Stop("无法读取所选 JAR，请检查文件是否完整。") from None


def inspect_local(key, files, driver_class, *, output=None):
    """Read-only inspection. Loading or connecting is a separate, explicitly confirmed step."""
    from catalog import route
    require(route(key) == "jdbc", "此类型使用内置适配器，无需选择 JDBC。")
    require(isinstance(driver_class, str) and len(driver_class) <= 250 and
            re.fullmatch(r"[a-zA-Z_$][\w$]*(?:\.[a-zA-Z_$][\w$]*)+", driver_class), "请填写完整的 JDBC 驱动类名。")
    require(isinstance(files, list) and 1 <= len(files) <= 8, "请一次选择 1 到 8 个 JAR，包括所需依赖。")
    entries = []
    found = total = 0
    for index, file in enumerate(files):
        require(isinstance(file, str) and len(file) < 4096, "请选择本地 JAR 文件。")
        p = Path(file)
        require(p.is_absolute() and not str(p).startswith(("//", "\\\\")) and
                p.suffix.lower() == ".jar" and p.is_file() and p.resolve() == p, "仅允许本机普通 JAR 文件。")
        require(0 < p.stat().st_size <= MAX_FILE, "单个 JAR 应在 64 MiB 以内。")
        with p.open("rb") as stream:
            data = stream.read(MAX_FILE + 1)
        total += len(data)
        require(len(data) <= MAX_FILE and total <= MAX_SET, "驱动包总大小上限为 128 MiB。")
        found += int(_inspect(data, driver_class))
        entries.append({"file": str(p), "sha256": sha256(data).hexdigest()})
        if output is not None:
            # Don't add the original directory (or other, unselected JARs) to the classpath.
            with (output / f"part-{index}.jar").open("xb") as copy:
                copy.write(data)
    require(len({i["sha256"] for i in entries}) == len(entries), "请移除重复的 JAR。")
    require(found == 1, "请选择含指定驱动类的一个主 JAR。可以同时选择依赖，不能混入多个驱动版本。")
    return {"engine": key, "class": driver_class, "files": entries}


def use_local(key, request):
    """Bind a reviewed set of bytes to this single worker, not to the saved connection."""
    global _SESSION
    require(_SESSION is None and isinstance(request, dict) and request.get("engine") == key, "驱动与目标不匹配。")
    # In desktop workers the process's temporary directory is owned by
    # Channel. Windows may keep JAR handles open past Python's atexit hooks.
    folder = tempfile.TemporaryDirectory(prefix="sqlrk-jdbc-", ignore_cleanup_errors=sys.platform == "win32")
    try:
        root = Path(folder.name).resolve()
        require(os.pathsep not in str(root), "本机临时目录不能含有 Java 类路径分隔符。")
        checked = inspect_local(key, [i["file"] for i in request["files"]], request["class"], output=root)
        require(checked == request, "本地驱动已变更，请在驱动中心重新选择并核对摘要。")
        paths = [str(root / f"part-{i}.jar") for i in range(len(checked["files"]))]
        stamp = sha256(json.dumps([checked["class"], [v["sha256"] for v in checked["files"]]]).encode()).hexdigest()
        _SESSION = (key, paths, checked["class"], stamp)
        atexit.register(folder.cleanup)
    except BaseException:
        folder.cleanup()
        raise


def selected(key, stems, cls):
    if _SESSION:
        require(key == _SESSION[0], "目标库与选中驱动不一致。")
        return _SESSION[1], _SESSION[2]
    return pinned_jars(stems), cls


def fingerprint(key):
    if _SESSION:
        return _SESSION[3]
    return [i["sha256"] for i in recommendation(key)]
