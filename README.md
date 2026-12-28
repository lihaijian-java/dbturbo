<img align="right" src="docs/images/dbturbo.png" width="84" alt="DBTurbo">

# DBTurbo · 数据库快传助手

**让数据库导出与还原更快、更简单。**

DBTurbo 可以把数据库表导出为 SQL，再还原到同类数据库。适合开发库迁移、准备测试数据、核对逻辑备份和接续中断的还原任务。你可以先离线查看备份的表数、行数和索引，再决定是否连接目标。

[下载最新版](https://github.com/lihaijian-java/dbturbo/releases/latest) · [更新日志](docs/更新日志.md) · [使用说明](docs/使用说明.md) · [适用范围与测试](docs/验收记录.md) · [性能对照](docs/性能对照.md) · [安全说明](SECURITY.md)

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

可以导出当前模式的全部普通表，也可以按表名搜索、全选或反选。客户端分批读取数据，生成带列名的 INSERT，回读 SQL 检查表名和行数。压缩备份还会解压核对内容摘要。临时文件通过检查后才生成最终文件，同名输出会被拒绝。 改文件名或压缩格式不会取消已选表。切换源库后需重新确认范围。

- 支持表结构和数据、仅表结构。仅结构导出包含可还原的基础列、主键和简单索引。部分数据库还支持仅导出数据。
- 默认值、自增属性、约束、序列、分区、视图、触发器和权限可能不在导出范围内。不要将它作为唯一的灾难恢复方案。
- 请使用只读账号并暂停并发写入，或从一致性快照导出。不同数据库和驱动的跨表一致性能力不同。

## 快速还原

- 支持 UTF-8 逻辑 SQL、Gzip 和单 SQL 文件的 ZIP。MySQL 风格批量 INSERT、受限的 PostgreSQL 文本 COPY 等按所选方言处理。程序遇到不支持的语句会停止。
- 预检核对文件、对象冲突和保留范围。写入需要再次确认。默认拒绝覆盖同名对象，识别到的 DROP TABLE 会跳过。OceanBase MySQL 额外提供显式重建、内存批量装载与按批次续跑。
- 离线分析、仅预检和写入确认都可以打开「表清单」。按行数排序或按计划操作筛选，能先看到大表、保留表和待重建的对象。
- 解压、解析、指纹核对、目标检查、导出回读和压缩阶段分别报告进度。再次预检大文件时，客户端在核对完整文件摘要后可复用当前窗口的临时索引。
- 写入后自动复核。安全暂停会等待可记录的边界。遇到提交状态不确定时请检查数据库后再决定。连接、任务和文件指纹可用于核对续跑条件。
- 行进度包含保留表和已有断点，表进度单独计数。近期速度只统计本轮处理量。样本不足、长时间没有回执或大批小表尚未完成时会暂停估时。当任务优先写一张大表时，估时仅覆盖该表。独立复核另有进度。完成页列出实际还原、复核用时和本轮平均速度。
- OceanBase MySQL 能识别常见的只读刷新，遇到活动写入、加锁查询或不明会话仍会停止。任务开始前请隔离其他写入。
- Oracle Data Pump 的 DMP、SQL Server 的 BAK、PostgreSQL 的专用归档需要厂商工具。只有同一数据库方言的受支持逻辑 SQL 可以直接还原。客户端不自动进行异构数据库迁移。

![还原过程中的行、表双进度与并发限制](docs/images/progress.png)

<details>
<summary>查看文件分析、表清单和导出校验示例</summary>

![分析 SQL 时查看扫描进度](docs/images/analysis.png)

![检索预检表清单与查看计划操作](docs/images/tables.png)

</details>

## 任务记录

![搜索任务和清理已复核记录](docs/images/history.png)

按文件、库名、数据库类型或任务 ID 搜索，按状态筛选。单条移除会保留本机断点，可以在回收站恢复。「清理已复核」只处理筛选结果里已通过复核的任务，保留暂停、失败和待续跑的任务。永久删除需另行确认，不会连接数据库或删除原备份。

## 数据库连接

可分项输入主机、端口、库名、模式和账号，也可粘贴不含凭据的 URL，例如 `jdbc:postgresql://db.example.org:5432/sample?sslmode=verify-full`。密码仅在客户端填写。URL 经解析和校验后重建，不直接执行任意连接参数。

本机地址默认使用回环连接。远程连接请显式选择证书验证或已核实的网络环境。当前窗口内改库名、用户名和备份不会重置同一主机与端口的选择。专网确认不会随任务保存。

| 公开版驱动来源 | 数据库类型 |
| --- | --- |
| 内置连接 | SQLite、OceanBase MySQL |
| 随附 JDBC | MySQL、MariaDB、TDSQL MySQL、PostgreSQL、Oracle、SQL Server、达梦 DM8、openGauss、OceanBase Oracle、TeleDB-X、GaussDB、瀚高、人大金仓 V8、PolarDB PG 及 PG 兼容 Oracle、神通、海量、H2、Apache Derby |
| 按需配置 | Db2、Informix、SAP HANA、Teradata、GBase 8a、GBase 8s、虚谷 |

驱动中心支持按清单下载和校验，或选择本机可信 JAR 及其依赖。Informix 的推荐组合包括 JDBC 和 BSON，手动导入时请两个文件一起选。28 个类型包含不同的兼容模式。驱动可加载仅代表基本连接条件具备，请先用实际版本的样例做隔离还原。部分适配器限制为隔离试验库。

## 更新与构建

Windows 1.4.0 如果在下载完成后提示“无法读写更新文件”，请先重试。仍有报错时，结束或安全暂停任务，退出客户端，从[正式发布页](https://github.com/lihaijian-java/dbturbo/releases/latest)手动下载 1.4.2 或更新版本。核对摘要并保留原程序与用户目录。后续下载由新版更新器处理。

从 1.2.0 起，应用更名为 DBTurbo。原有任务、驱动和加密连接继续使用原来的本地目录。升级时保留原来的用户目录。Windows 请启动 DBTurbo-windows-x64.exe，macOS 请打开 DBTurbo.app。使用旧文件名保存的直链请换成上方新链接。

**1.4.0 起默认每天检查并下载更新，安装前需你确认。** 客户端运行且空闲时每 24 小时查询一次 GitHub 正式版。先验证发布签名，再下载适合本机的文件并核对大小和 SHA-256。看到「新版待安装」后，可自行选择「安装并重启」。程序先测试新版启动，保留旧版备份。

打开「使用帮助」或更新窗口可关闭自动检查与下载。关闭客户端后不会常驻。需要立即检查时，先完成或安全暂停当前任务，再点左下角的更新入口。

![更新检查窗口示例](docs/images/update.png)

1.3.2 及更早版本需要先从[发布页](https://github.com/lihaijian-java/dbturbo/releases)手动取得支持客户端更新的版本。升级前保留原备份和整个任务目录。跨版本续跑遇到不一致时应保留现场并使用原版本复核。

客户端使用 Python、PySide6 和 Go。独立工作进程通过 JPype 调用 JDBC 和随包的 Java 批处理模块。构建机需要 Windows x64、PowerShell 7.4 或更高版本、Python 3.11 和 JDK 17 或更高版本。使用发行包无需安装这些开发工具。完整步骤见 [构建和发布](docs/构建和发布.md)。

~~~powershell
py -3.11 -B -E -X utf8 -m unittest discover -s tests -p "test*.py"
py -3.11 -m pip install Pillow==12.2.0 pefile==2024.8.26
.\tools\build.ps1 -Fetch
~~~

项目自写代码采用 [MIT 许可](LICENSE)，各运行环境与驱动保留[第三方许可](docs/THIRD_PARTY.md)。
