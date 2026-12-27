# 第三方组件

DBTurbo 自写部分采用 MIT 许可。随附的运行环境、库和驱动均保留各自的许可。使用前请查看随附许可和清单。

- Python 3.11 及标准库随附 Python 许可。构建所用发行版来自 [python-build-standalone](https://github.com/astral-sh/python-build-standalone)。
- Eclipse Temurin 21 采用 GPLv2 与 Classpath Exception。完整许可文件位于 java/legal。
- Qt 和 PySide6 采用 [LGPL 3.0](LGPL-3.0.txt) 及其引用的 [GPL 3.0](GPL-3.0.txt)。采用动态链接。用户可以替换、重新链接这些组件，以及为调试修改而进行必要的逆向工程。项目提供重建客户端的源码和步骤。
- JPype、PyMySQL、SQLGlot 和 packaging 相关许可证位于 lib 中各自的 dist-info 目录。为兼容非 ASCII 本机路径，构建时修改了 JPype 支持代码中的类路径处理。该变动可在 tools/stage.py 中查看。
- 启动器和更新校验程序包含 Go 标准库。请参阅 [Go 许可](Go-LICENSE.txt)。

[项目源码与构建说明](https://github.com/lihaijian-java/dbturbo)

## 随包材料

客户端目录中的 licenses 包含通用许可证和从已分发驱动提取的许可与声明。原始 JAR 未修改。驱动版本和 SHA-256 见 assets/jdbc/manifest.json。源码仓库的 tools/pins.json 记录依赖地址和公开构建清单。仅带有 redistribute 标志且值为 true 的 JDBC 文件进入公开发行包。

- Microsoft JDBC Driver for SQL Server 采用 MIT。Apache Derby、人大金仓和神通驱动的发行声明参见 Apache 2.0 及相关组件的 NOTICE。
- PostgreSQL、openGauss、GaussDB、瀚高、海量、PolarDB、达梦和 Oracle JDBC 适用各 JAR 所附许可、版权声明及限制。使用或再分发时请查阅相应文本。
- MySQL Connector/J 适用 GPLv2 及其随附的 Universal FOSS Exception。MariaDB Connector/J 和 OceanBase Connector/J 适用各自的 LGPL 条款。H2 按 MPL 2.0 使用。
- IBM Db2、Informix、SAP HANA、Teradata、GBase 8a、GBase 8s 和虚谷驱动由用户按适用条款获取。Informix JDBC 15.0.1.4 还依赖 MongoDB BSON 3.8.0（Apache License 2.0）。公开发行包不含上述八个文件，驱动中心会一并校验 Informix 的两个 JAR。
- macOS 还包含 cryptography、cffi 和 pycparser，许可位于各自的 dist-info 目录内。
- 个别 Python、Java 或 Qt 平台二进制依赖平台运行库。其上游许可证、本机平台条款及随附声明继续适用。

## 获取对应源码

[发行页](https://github.com/lihaijian-java/dbturbo/releases)中各版本的 ThirdParty-Sources.zip 附有 Temurin JDK 源码、构建脚本、MySQL、MariaDB、OceanBase 及 H2 的源码。下载地址和 SHA-256 见包内 sources.json。若需自行构建或替换 Qt，请使用与目标架构匹配的相同版本，按上游说明编译动态库，把新库放入本地构建暂存目录的对应位置，然后重新打包。Windows 启动器检查内嵌的组件清单，直接替换已解压的缓存会导致校验失败。

Qt 源码可从以下官方目录免费下载，使用 qtbase、qtsvg、qtimageformats、qttranslations 的对应版本。PySide 和 Shiboken 的源码在 pyside-setup-everywhere-src 归档内。

- Windows 使用 [Qt 6.10.3 源码](https://download.qt.io/archive/qt/6.10/6.10.3/submodules/) 和 [Qt for Python 6.10.3 源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.10.3-src/pyside-setup-everywhere-src-6.10.3.tar.xz)。
- macOS 使用 [Qt 6.9.3 源码](https://download.qt.io/archive/qt/6.9/6.9.3/submodules/) 和 [Qt for Python 6.9.3 源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.9.3-src/pyside-setup-everywhere-src-6.9.3.tar.xz)。
- [Qt 构建指南](https://doc.qt.io/qt-6/build-sources.html)和 [PySide 构建指南](https://doc.qt.io/qtforpython-6/building_from_source/index.html)提供编译步骤。
