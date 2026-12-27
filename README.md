<img align="right" src="docs/images/dbturbo.png" width="84" alt="DBTurbo">

# DBTurbo · 数据库快传助手

**让数据库导出与还原更快、更简单。**

DBTurbo 可以把数据库表导出为 SQL，再还原到同类数据库。适合开发库迁移、准备测试数据、核对逻辑备份和接续中断的还原任务。你可以先离线查看备份的表数、行数和索引，再决定是否连接目标。

[下载最新版](https://github.com/lihaijian-java/dbturbo/releases/latest) · [使用说明](docs/使用说明.md) · [适用范围与测试](docs/验收记录.md) · [安全说明](SECURITY.md)

| 系统 | 便携包 |
| --- | --- |
| Windows x64 | [下载 EXE](https://github.com/lihaijian-java/dbturbo/releases/latest/download/DBTurbo-windows-x64.exe) |
| macOS Apple Silicon | [下载 ARM64 ZIP](https://github.com/lihaijian-java/dbturbo/releases/latest/download/DBTurbo-macos-arm64.zip) |
| macOS Intel | [下载 x64 ZIP](https://github.com/lihaijian-java/dbturbo/releases/latest/download/DBTurbo-macos-x64.zip) |

每个包都包含桌面界面、Python 和 Java 运行环境及常用驱动。下载后可用 [SHA256SUMS.txt](https://github.com/lihaijian-java/dbturbo/releases/latest/download/SHA256SUMS.txt) 核对文件。Windows 运行 EXE，首次启动会解包。macOS 解压后打开应用。Windows 发行包未作 Authenticode 签名，macOS 包使用临时签名，尚未公证或在真实 Mac 上运行验证。请遵循设备的安全策略。

![新建还原页面](docs/images/restore.png)

## 三分钟试用

1. 在「新建还原」点「试用示例」。程序会选择随包的 SQLite 天文观测样例。
2. 点「新建空库」并选择一个新的本机文件名。点「仅预检」应看到 2 张表、6 行。
3. 选择「预检并还原」，核对写入位置后确认。完成后可在「任务记录」中复核。
4. 在「快速导出」中选择刚才的 SQLite 文件作为源，选择 SQL、Gzip 或 ZIP。导出成功后点「转到还原」，再选择另一个全新的目标文件进行比对。

[示例 SQL 与独立校验方法](docs/示例/先读我.md)

## 快速导出

![快速导出页面](docs/images/export.png)

可以导出当前模式的全部普通表，也可以搜索和勾选表。客户端分批读取数据，生成带列名的 INSERT，回读 SQL 检查表名和行数。压缩备份还会解压核对内容摘要。临时文件通过检查后才生成最终文件，同名输出会被拒绝。

- 支持基础表结构、主键、简单索引与数据。部分数据库还支持仅导出数据。
- 默认值、自增属性、约束、序列、分区、视图、触发器和权限可能不在导出范围内。不要将它作为唯一的灾难恢复方案。
- 请使用只读账号并暂停并发写入，或从一致性快照导出。不同数据库和驱动的跨表一致性能力不同。

## 快速还原

- 支持 UTF-8 逻辑 SQL、Gzip 和单 SQL 文件的 ZIP。MySQL 风格批量 INSERT、受限的 PostgreSQL 文本 COPY 等按所选方言处理。程序遇到不支持的语句会停止。
- 预检核对文件、对象冲突和保留范围。写入需要再次确认。默认拒绝覆盖同名对象，识别到的 DROP TABLE 会跳过。OceanBase MySQL 额外提供显式重建、内存批量装载与按批次续跑。
- 写入后自动复核。安全暂停会等待可记录的边界。遇到提交状态不确定时请检查数据库后再决定。连接、任务和文件指纹可用于核对续跑条件。
- Oracle Data Pump 的 DMP、SQL Server 的 BAK、PostgreSQL 的专用归档需要厂商工具。只有同一数据库方言的受支持逻辑 SQL 可以直接还原。客户端不自动进行异构数据库迁移。

## 数据库连接

可分项输入主机、端口、库名、模式和账号，也可粘贴不含凭据的 URL，例如 `jdbc:postgresql://db.example.org:5432/sample?sslmode=verify-full`。密码仅在客户端填写。URL 经解析和校验后重建，不直接执行任意连接参数。

| 公开版驱动来源 | 数据库类型 |
| --- | --- |
| 内置连接 | SQLite、OceanBase MySQL |
| 随附 JDBC | MySQL、MariaDB、TDSQL MySQL、PostgreSQL、Oracle、SQL Server、达梦 DM8、openGauss、OceanBase Oracle、TeleDB-X、GaussDB、瀚高、人大金仓 V8、PolarDB PG 及 PG 兼容 Oracle、神通、海量、H2、Apache Derby |
| 按需配置 | Db2、Informix、SAP HANA、Teradata、GBase 8a、GBase 8s、虚谷 |

驱动中心支持按清单下载和校验，或选择本机可信 JAR 及其依赖。28 个类型包含不同的兼容模式。驱动可加载仅代表基本连接条件具备，请先用实际版本的样例做隔离还原。部分适配器限制为隔离试验库。

## 更新与构建

从 1.2.0 起，应用更名为 DBTurbo。原有任务、驱动和加密连接继续使用原来的本地目录。升级时保留原来的用户目录。Windows 请启动 DBTurbo-windows-x64.exe，macOS 请打开 DBTurbo.app。使用旧文件名保存的直链请换成上方新链接。

打开「使用帮助 → 获取新版」访问最新稳定版。请先完成或安全暂停任务，保留旧版本和原备份，校验新文件后再替换应用。遇到跨版本续跑不一致，请用原版本复核。旧版本可从 [发布历史](https://github.com/lihaijian-java/dbturbo/releases) 获取。

客户端使用 Python、PySide6 和 Go，JDBC 驱动通过 JPype 在独立的本机进程运行。使用 Windows x64、PowerShell 7 与 Python 3.11 构建。完整步骤见 [构建和发布](docs/构建和发布.md)。

~~~powershell
py -3.11 -B -E -X utf8 -m unittest discover -s tests -p "test*.py"
py -3.11 -m pip install Pillow==12.2.0 pefile==2024.8.26
.\tools\build.ps1 -Fetch
~~~

项目自写代码采用 [MIT 许可](LICENSE)，各运行环境与驱动保留[第三方许可](docs/THIRD_PARTY.md)。
