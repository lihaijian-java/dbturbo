"""Translate a narrow, unambiguous URL into form fields. Never pass raw URLs to drivers."""
import re
from types import SimpleNamespace

from catalog import PROFILES
from connections import checked_name, check_host, endpoint
from dump import Stop, require

CREDENTIALS = re.compile(
    r"(?i)(?:^|[?;&:])\s*(?:user(?:name)?|password|passwd|pass|pwd|secret|access_?token|token)\s*="
)
AUTH_HINT = "请移除 URL 中的账号、密码和令牌，使用下方独立输入框。"


def has_credentials(text):
    # The @ in the Oracle Thin prefix is a separator, not a credential.
    safe = re.sub(r"(?i)^(?:jdbc:)?oracle:thin:@", "", text, count=1)
    return bool(CREDENTIALS.search(text) or "@" in safe)


def example(key):
    p = PROFILES[key]
    sample = SimpleNamespace(engine=key, host="db.example.org", port=p.port,
                             database="sample", schema=None, user="loader", server="demo")
    if key == "dm":
        return "jdbc:dm://db.example.org:5236?schema=DEMO"
    return endpoint(sample, False)


def _parameters(tail, sep):
    if not tail:
        return {}
    params = {}
    for pair in tail.removesuffix(sep).split(sep):
        name, equal, value = pair.partition("=")
        key = name.lower()
        require(equal and re.fullmatch(r"[a-z][a-z0-9_]*", key) and
                re.fullmatch(r"[\w.$#-]{1,160}", value),
                "URL 参数格式不受支持，请改用分项填写。")
        require(key not in params, "URL 中存在同名参数，请保留一个明确的值。")
        params[key] = value
    return params


def parse_url(key, text):
    require(key in PROFILES and key != "sqlite", "SQLite 请直接选择本机文件。")
    require(isinstance(text, str) and 0 < len(text) <= 4096, "请输入不超过 4096 个字符的连接 URL。")
    text = text.strip(" ")
    require(not has_credentials(text), AUTH_HINT)
    require(not re.search(r"[\x00-\x20\x7f%\\#]", text),
            "URL 含空白、转义符或片段。请使用分项填写。")
    profile = PROFILES[key]
    text = re.sub(r"^jdbc:", "", text, count=1, flags=re.I)
    proto, colon, body = text.partition(":")
    allowed = {profile.prefix}
    if key == "postgresql":
        allowed.add("postgres")
    if key == "oceanbase-mysql":
        allowed.add("mysql")
    require(colon and proto.lower() in allowed, "URL 的协议与所选数据库类型不一致。")
    if key == "oracle":
        # Thin service name and legacy SID are different connection methods.
        body = re.sub(r"^thin:@(?://)?", "//", body, count=1, flags=re.I)
        require(re.fullmatch(r"//[^/]+/[^/?]+", body),
                "Oracle 请使用服务名，例如 jdbc:oracle:thin:@//主机:1521/服务名。暂不支持 SID、TNS 和连接描述符。")
    if key == "h2":
        require(body.lower().startswith("tcp://"), "只允许连接已有的 H2 TCP 数据库。")
        body = body[4:]
    require(body.startswith("//"), "URL 需要使用 //主机:端口/库名 结构。")
    body = body[2:]
    out = {}
    db = ""
    if key == "sqlserver":
        address, _, tail = body.partition(";")
        params = _parameters(tail, ";")
        db = params.pop("databasename", "")
    else:
        base, _, tail = body.partition("?")
        params = _parameters(tail, "&")
        address, _, db = base.partition("/")
        if key == "hana":
            require(not db, "HANA 请用 databaseName 指定目标库。")
            db = params.pop("databasename", "")
        elif key == "teradata":
            require(not params and ":" not in address, "Teradata 请使用 DBS_PORT 和 DATABASE。")
            params = _parameters(db, ",")
            db = params.pop("database", "")
            address += ":" + params.pop("dbs_port", str(profile.port))
        elif key == "informix":
            db, _, suffix = db.partition(":")
            extra = _parameters(suffix, ";")
            require(set(extra) == {"informixserver"}, "请在 URL 中指定唯一的 INFORMIXSERVER 别名。")
            out["server"] = checked_name(extra["informixserver"])
        elif key == "h2":
            db = re.sub(r";IFEXISTS=TRUE$", "", db, flags=re.I)
        elif key == "dm":
            schema = params.pop("schema", db)
            require(not db or db == schema, "达梦 URL 中的模式名不一致。")
            if schema:
                out["schema"] = db = checked_name(schema)
    host, sep, port = address.partition(":")
    require(not sep or re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535,
            "请填写 1 到 65535 的有效端口，只支持单个主机。")
    out["host"] = check_host(host)
    out["port"] = str(int(port) if sep else profile.port)
    if key == "dm" and not db:
        out["database"] = ""
    else:
        require(db, "缺少目标库或服务名。请补全 URL。")
        out["database"] = checked_name(db, service=(key == "oracle"))
    if key in ("dm", "oceanbase-oracle") and db:
        out["schema"] = db
    if key == "postgresql" and "currentschema" in params:
        out["schema"] = checked_name(params.pop("currentschema"))
    # Map verified TLS explicitly. No option may turn off certificate validation.
    if key == "sqlserver" and ("encrypt" in params or "trustservercertificate" in params):
        require(params.pop("encrypt", "true").lower() == "true" and
                params.pop("trustservercertificate", "false").lower() == "false",
                "不接受关闭加密或跳过证书验证的 URL 参数。")
        out["tls"] = True
    if "sslmode" in params:
        mode = params.pop("sslmode").lower()
        full = {"mysql": "verify_identity", "tdsql": "verify_identity",
                "postgresql": "verify-full", "mariadb": "verify-full"}
        require(full.get(key) == mode, "仅支持校验证书和主机名的 SSL 模式，请核对连接保护方式。")
        out["tls"] = True
    if key in {"mysql", "tdsql"}:
        # These options are enforced by the adapter even in field mode.
        for name, expected in (("rewritebatchedstatements", "true"), ("allowmultiqueries", "false"),
                               ("allowloadlocalinfile", "false"), ("useunicode", "true"),
                               ("characterencoding", "utf8")):
            if name in params and params[name].lower().replace("-", "") == expected:
                params.pop(name)
    require(not params, "URL 包含不支持的参数。请仅保留地址、库名和已支持的保护选项，或改用分项填写。")
    return out
