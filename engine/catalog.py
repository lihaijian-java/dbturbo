"""Supported database profiles and version-pinned JDBC drivers."""
from dataclasses import dataclass
from driver_store import pinned_jars
from dump import require

# Add an engine here only after an integration run against that engine.
VALIDATED = {"oceanbase-mysql","sqlite","h2","derby","mysql","mariadb","tdsql","postgresql","opengauss","sqlserver","oracle","dm"}


@dataclass(frozen=True)
class Profile:
    family: str
    port: int
    driver: str
    prefix: str
    product: str
    jars: str = ""   # Unique artifact stems, never user-supplied filenames
    label: str = ""

    def normalize(self, name):
        if self.family in ("oracle", "upper"):
            return name.upper()
        if self.family == "pg":
            return name.lower()
        return name


P = Profile
PROFILES = {
    "oceanbase-mysql": P("mysql", 2881, "com.oceanbase.jdbc.Driver", "oceanbase", "oceanbase", "oceanbase-client", "OceanBase MySQL"),
    "oceanbase-oracle": P("oracle", 2881, "com.oceanbase.jdbc.Driver", "oceanbase", "oceanbase", "oceanbase-client", "OceanBase Oracle"),
    "mysql": P("mysql", 3306, "com.mysql.cj.jdbc.Driver", "mysql", "mysql", "mysql-connector-j", "MySQL"),
    "mariadb": P("mysql", 3306, "org.mariadb.jdbc.Driver", "mariadb", "mariadb", "mariadb-java-client", "MariaDB"),
    "tdsql": P("mysql", 3306, "com.mysql.cj.jdbc.Driver", "mysql", "mysql|tdsql|txsql", "mysql-connector-j", "TDSQL MySQL"),
    "postgresql": P("pg", 5432, "org.postgresql.Driver", "postgresql", "postgresql", "postgresql", "PostgreSQL"),
    "teledbx": P("pg", 5432, "org.postgresql.Driver", "postgresql", "postgresql|teledb", "postgresql", "TeleDB-X"),
    "opengauss": P("pg", 5432, "org.opengauss.Driver", "opengauss", "opengauss|gaussdb|postgresql", "opengauss-jdbc", "openGauss"),
    "gaussdb": P("pg", 8000, "com.huawei.gaussdb.jdbc.Driver", "gaussdb", "gaussdb|gauss|postgresql", "gaussdbjdbc", "GaussDB"),
    "highgo": P("pg", 5866, "com.highgo.jdbc.Driver", "highgo", "highgo|hgdb|postgresql", "HgdbJdbc", "瀚高"),
    "kingbase8": P("pg", 54321, "com.kingbase8.Driver", "kingbase8", "kingbase|postgresql", "kingbase8", "人大金仓 V8 PG 模式"),
    "oracle": P("oracle", 1521, "oracle.jdbc.OracleDriver", "oracle", "oracle", "ojdbc8", "Oracle"),
    "dm": P("oracle", 5236, "dm.jdbc.driver.DmDriver", "dm", r"\bdm|dameng", "DmJdbcDriver8", "达梦"),
    "sqlserver": P("tsql", 1433, "com.microsoft.sqlserver.jdbc.SQLServerDriver", "sqlserver", "sql server", "mssql-jdbc", "SQL Server"),
    "db2": P("upper", 50000, "com.ibm.db2.jcc.DB2Driver", "db2", "db2", "jcc", "Db2"),
    "hana": P("upper", 30015, "com.sap.db.jdbc.Driver", "sap", "hana|hdb", "ngdbc", "SAP HANA"),
    "informix": P("standard", 9088, "com.informix.jdbc.IfxDriver", "informix-sqli", "informix", "jdbc bson", "Informix"),
    "teradata": P("standard", 1025, "com.teradata.jdbc.TeraDriver", "teradata", "teradata", "terajdbc", "Teradata"),
    "h2": P("upper", 9092, "org.h2.Driver", "h2", "h2", "h2", "H2"),
    "derby": P("upper", 1527, "org.apache.derby.client.ClientAutoloadedDriver", "derby", "derby", "derbyclient derbyshared", "Apache Derby"),
    "sqlite": P("sqlite", 0, "", "sqlite", "sqlite", "", "SQLite"),
    "polardb-oracle": P("oracle", 5432, "com.aliyun.polardb2.Driver", "polardb2", "polardb|postgresql", "polardb", "PolarDB PG 兼容 Oracle"),
    "polardb-pg": P("pg", 5432, "com.aliyun.polardb2.Driver", "polardb", "polardb|postgresql", "polardb", "PolarDB PG"),
    "gbase": P("mysql", 5258, "com.gbase.cj.jdbc.Driver", "gbase", "gbase", "gbase-jdbc", "GBase 8a"),
    "gbase8s": P("standard", 9088, "com.gbasedbt.jdbc.Driver", "gbasedbt-sqli", "gbase", "gbase8s-jdbc", "GBase 8s"),



    "oscar": P("upper", 2003, "com.oscar.Driver", "oscar", "oscar", "oscarJDBC8", "神通"),


    "vastbase": P("pg", 5432, "cn.com.vastbase.Driver", "vastbase", "vastbase", "vastbase-jdbc","海量"),
    "xugu": P("upper", 5138, "com.xugu.cloudjdbc.Driver", "xugu", "xugu","xugu-jdbc", "虚谷"),



}
ALIASES = {
    "ob-mysql": "oceanbase-mysql", "oceanbasemysql": "oceanbase-mysql", "ob-oracle": "oceanbase-oracle",
    "mssql": "sqlserver", "microsoftsqlserver": "sqlserver", "sql-server": "sqlserver",
    "pg": "postgresql", "postgres": "postgresql", "kb8": "kingbase8", "金仓8": "kingbase8",
    "dm8": "dm", "达梦": "dm", "dameng": "dm", "opengaussdb": "opengauss", "瀚高": "highgo",
    "polardboracle":"polardb-oracle","polardbpg":"polardb-pg","gaussdb200": "gaussdb", "gbase8a": "gbase", "polarpg": "polardb-pg", "神通": "oscar",
    "海量": "vastbase", "虚谷": "xugu", "saphana": "hana", "txsql": "tdsql",
}


def engine(value):
    value = value.lower().replace("_", "-").replace(" ", "")
    key = ALIASES.get(value, value)
    require(key in PROFILES, "Unknown or ambiguous engine. Choose an explicit database and mode from catalog.")
    return key


def route(key):
    if key == "oceanbase-mysql":
        return "ob-fast"
    if key == "sqlite":
        return "sqlite3"
    require(key in PROFILES and PROFILES[key].jars, "Unsupported database")
    return "jdbc"
