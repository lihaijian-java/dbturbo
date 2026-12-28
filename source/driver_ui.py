"""Install a pinned driver, or explicitly trust a local set for one session."""
from pathlib import Path
from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QFrame, QTableWidget, QTableWidgetItem, QAbstractItemView,
                               QHeaderView, QDialog, QFileDialog, QCheckBox, QProgressBar)

from catalog import PROFILES, route
from driver_store import installed, inspect_local, recommendation, source_url, bundled, manifest
from dump import Stop
from form import ORDER, NAMES, ALIASES
from picker import matches
from art import SEA, icon
from ui_parts import (LEFT, VC, CENTER, TOP, box, frame, button, label, symbol, field, edit,
                      combo, rule, Dialog, notice, ElideLabel, flag, size_text)


def display_version(key, rows=None):
    if key == "sqlite":
        return "SQLite  ·  本机文件"
    if key == "oceanbase-mysql":
        return "PyMySQL  ·  批量装载"
    return "  +  ".join(item["source"].split(":", 1)[-1].replace(":", "  ")
                        for item in (recommendation(key) if rows is None else rows))


class DriverDialog(Dialog):
    """Only the explicit confirmation button may start a download or run new code."""
    def __init__(self, parent, key, current=None):
        super().__init__(parent, "管理 JDBC 驱动", 610)
        self.key = key
        self.current = current
        self.choice = None
        self.reviewed = None
        self.files = []
        head = box(h=True, s=10)
        head.addWidget(symbol("chip", SEA, 22))
        head.addWidget(label(NAMES[key], "heading"), 1)
        head.addWidget(label("本次使用本地 JAR" if current else "管理驱动", "badge"))
        self.layout_box.addLayout(head)

        content = QWidget()
        body = box(content, m=(0, 0, 12, 0), s=12)
        body.setAlignment(TOP)
        recommended, main = frame("quiet", m=15, s=8)
        top = box(h=True, s=5)
        top.addWidget(label("推荐版本", "strong"), 1)
        self.download = button("重新下载" if installed(key) else "下载并检查", "soft", "down", self.download_clicked)
        self.download.setVisible(not all(bundled(row) for row in recommendation(key)))
        top.addWidget(self.download)
        main.addLayout(top)
        for row in recommendation(key):
            name = row["source"].split(":", 1)[-1].replace(":", "  ·  ")
            by = button(f"{name}   ({size_text(row['size'])})", "link", "link")
            url = source_url(row).rsplit("/", 1)[0] + "/"
            by.clicked.connect(lambda _, url=url: QDesktopServices.openUrl(QUrl(url)))
            by.setToolTip(url)
            main.addWidget(by, 0, LEFT)
            digest = ElideLabel("SHA-256  " + row["sha256"], "mono")
            digest.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            main.addWidget(digest)
        main.addWidget(label("仅从 Maven Central 获取上列文件并核对摘要。请确认有权按厂商许可使用。", "muted", True))
        if current and installed(key):
            main.addWidget(button("切回已安装的推荐版本", "link", "refresh", self.reset_clicked), 0, LEFT)
        body.addWidget(recommended)
        choose = box(h=True, s=10)
        choose.addWidget(label("使用本地 JAR", "strong"), 1)
        self.pick = button("选择文件…", "alt", "folder", self.pick_files)
        choose.addWidget(self.pick)
        body.addLayout(choose)
        self.cls = edit("厂商 JDBC 驱动的完整类名")
        self.cls.setText(current["class"] if current else PROFILES[key].driver)
        body.addWidget(field("驱动类", self.cls))
        self.summary = label("可多选主驱动及依赖，最多 8 个文件。文件只在本机使用。", "muted", True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.summary)
        body.addWidget(label("JAR 是可执行代码，可以读取连接信息和本机文件。请从厂商获取并核对 SHA-256。本次退出后会恢复默认选择。", "warning", True))
        self.trust = QCheckBox("我已核对来源与摘要，信任这些文件")
        body.addWidget(self.trust)
        self.cls.textChanged.connect(self.invalidate)
        self.cls.editingFinished.connect(self.review_files)
        self.trust.toggled.connect(self.trust_changed)
        self.area = self.scrolling_body(content, 155, 525)
        self.apply = self.bottom("加载本地驱动")
        self.apply.clicked.disconnect()
        self.apply.clicked.connect(self.apply_clicked)
        self.invalidate()
        if current:
            self.files = [entry["file"] for entry in current["files"]]
            self.review_files()

    def invalidate(self):
        self.reviewed = None
        self.trust.setChecked(False)
        self.trust.setEnabled(False)
        self.apply.setEnabled(False)

    def trust_changed(self, checked):
        self.apply.setEnabled(bool(self.reviewed and checked))

    def pick_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择可信的 JDBC 驱动和依赖", "", "JDBC 驱动 (*.jar *.JAR)")
        if paths:
            self.files = paths
            self.review_files()
            self.area.ensureWidgetVisible(self.trust)

    def review_files(self):
        self.invalidate()
        if not self.files:
            return
        try:
            self.reviewed = inspect_local(self.key, self.files, self.cls.text().strip())
        except (Stop, OSError) as exc:
            self.summary.setText(str(exc) if isinstance(exc, Stop) else "无法读取所选文件。")
            flag(self.summary, "look", "warning")
            return
        self.trust.setEnabled(True)
        flag(self.summary, "look", "mono")
        self.summary.setText("\n".join(Path(item["file"]).name + "\n" + item["sha256"][:32] + " " +
                                       item["sha256"][32:] for item in self.reviewed["files"]))

    def apply_clicked(self):
        if self.trust.isChecked() and self.reviewed:
            self.choice = ("probe", self.reviewed)
            self.accept()

    def download_clicked(self):
        self.choice = ("install", None)
        self.accept()

    def reset_clicked(self):
        self.choice = ("probe", None)
        self.accept()


class Drivers(QWidget):
    probeRequested = Signal(object)
    changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.results = {}
        self.custom = {}
        self.pending = None
        self.queue = []
        self.bulk = False
        self.active = None
        self.ticks = self.total = self.fail = 0
        layout = box(self, m=(24, 0, 24, 19), s=13)
        bar = box(h=True, s=10)
        self.search = edit("搜索数据库、别名或驱动")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), self.search.ActionPosition.LeadingPosition)
        self.search.setAccessibleName("搜索驱动")
        self.search.textChanged.connect(self.filter_rows)
        self.filter = combo()
        self.filter.setAccessibleName("按本机驱动状态筛选")
        self.filter.setMinimumWidth(137)
        for name, state in [("全部类型", "all"), ("内置", "native"), ("已安装", "ready"),
                            ("待安装", "missing"), ("本地 JAR", "custom")]:
            self.filter.addItem(name, state)
        self.filter.currentIndexChanged.connect(self.filter_rows)
        self.start = button("检查可用驱动", "alt", "scan", self.probe_all)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.filter)
        self.get_missing = button("补齐驱动", "soft", "down", self.install_missing)
        bar.addWidget(self.get_missing)
        bar.addWidget(self.start)
        layout.addLayout(bar)
        card, body = frame("card", m=9, s=6)
        self.table = t = QTableWidget(0, 4)
        t.setFrameShape(QFrame.Shape.NoFrame)
        t.setShowGrid(False)
        t.setHorizontalHeaderLabels(["数据库", "本机状态", "驱动 / 版本", "操作"])
        h = t.horizontalHeader()
        h.setDefaultAlignment(LEFT | VC)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        h.setMinimumSectionSize(74)
        t.setColumnWidth(0, 182)
        t.setColumnWidth(1, 97)
        t.setColumnWidth(3, 165)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(49)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        t.setWordWrap(False)
        t.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        body.addWidget(t, 1)
        self.empty = label("未找到匹配的驱动，试试其他名称或状态。", "body", True)
        self.empty.setAlignment(CENTER)
        body.addWidget(self.empty, 1)
        self.status = label("检查只加载驱动。需要连接服务器时，请在新建还原中测试连接。", "muted", True)
        layout.addWidget(card, 1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.hide()
        layout.addWidget(self.progress)
        foot = box(h=True, s=8)
        self.count = label("", "muted")
        foot.addWidget(self.status, 1)
        foot.addWidget(self.count)
        layout.addLayout(foot)
        self.rows = {}
        self.rendered = None
        self.empty.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 650
        self.table.setColumnHidden(2, narrow)
        self.table.setColumnWidth(0, 160 if narrow else 182)
        self.table.setColumnWidth(1, 88 if narrow else 97)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch if narrow else QHeaderView.ResizeMode.Interactive)
        self.start.setText("停止自检" if self.active else "自检" if narrow else "检查可用驱动")
        self.get_missing.setText("补齐" if narrow else "补齐驱动")
        self.search.setPlaceholderText("搜索驱动" if narrow else "搜索数据库、别名或驱动")

    def state(self, key, rows=None):
        if route(key) != "jdbc":
            return "native"
        if key in self.custom:
            return "custom"
        if rows is None:
            rows = recommendation(key)
        if all(bundled(row) for row in rows):
            return "native"
        return "ready" if installed(key, rows) else "missing"

    def populate(self, *_):
        # Display metadata only. Workers independently verify jars before loading.
        items = manifest()
        for k in ORDER:
            rows = recommendation(k, items)
            meta = self.custom.get(k)
            info = meta["class"] if meta else display_version(k, rows)
            self.rows[k] = self.state(k, rows), info
        missing = sum(state == "missing" for state, _ in self.rows.values())
        self.get_missing.setVisible(missing > 0)
        self.get_missing.setEnabled(not self.active)
        self.get_missing.setToolTip(f"从 Maven Central 下载 {missing} 项缺少的驱动")
        self.filter_rows()

    def filter_rows(self, *_):
        if not self.rows:
            return
        text = self.search.text().lower().strip()
        visible = []
        for k, (state, info) in self.rows.items():
            if self.filter.currentData() not in ("all", state):
                continue
            p = PROFILES[k]
            if matches(text, NAMES[k], p.driver, k, p.jars, info, ALIASES.get(k, "")):
                visible.append((k, state, info, self.results.get(k)))
        self.count.setText(f"{len(visible)} / {len(ORDER)} 项")
        signature = (self.active, visible)
        if self.rendered == signature:
            return
        self.rendered = signature
        t = self.table
        scroll = t.verticalScrollBar().value() if self.active else 0
        t.setUpdatesEnabled(False)
        t.setRowCount(0)
        for k, state, info, checked in visible:
            p = PROFILES[k]
            meta = self.custom.get(k)
            title = NAMES[k]
            row = t.rowCount()
            t.insertRow(row)
            n = QTableWidgetItem(title)
            n.setToolTip(title + "\n" + info)
            t.setItem(row, 0, n)
            status, look = {"native": ("内置", "badge"), "ready": ("已安装", "badge"),
                            "missing": ("待安装", "grey"), "custom": ("本地 JAR", "amber")}[state]
            wrap = QWidget()
            rowbox = box(wrap, h=True, m=(6, 0, 0, 0))
            rowbox.addWidget(label(status, look), 0, LEFT | VC)
            rowbox.addStretch()
            t.setCellWidget(row, 1, wrap)
            v = QTableWidgetItem(info)
            v.setToolTip(info + ("\n" + p.driver if not meta and route(k) == "jdbc" else ""))
            t.setItem(row, 2, v)
            actions = QWidget()
            a = box(actions, h=True, s=2)
            if state != "missing":
                title = "检查中…" if self.active == k else ("通过" if checked[0] else "重试") if checked else "检查"
                b = button(title, "link", "ok" if title == "通过" else "scan")
                b.clicked.connect(lambda _, key=k: self.begin([key]))
                b.setToolTip("离线加载，检查当前驱动能否识别连接格式。")
                a.addWidget(b)
            if route(k) == "jdbc":
                b = button("安装 / 导入" if state == "missing" else "管理", "link", "plus" if state == "missing" else "tune")
                b.clicked.connect(lambda _, key=k: self.manage(key))
                a.addWidget(b)
            a.addStretch()
            actions.setEnabled(self.active is None)
            t.setCellWidget(row, 3, actions)
        self.empty.setVisible(not t.rowCount())
        t.setVisible(bool(t.rowCount()))
        t.verticalScrollBar().setValue(scroll)
        t.setUpdatesEnabled(True)

    def manage(self, key):
        if self.active or route(key) != "jdbc":
            return
        dialog = DriverDialog(self.window(), key, self.custom.get(key))
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.choice:
            self.pending = dialog.choice
            self.begin([key])
        dialog.deleteLater()

    def install_missing(self):
        if self.active:
            return
        keys = [k for k in ORDER if self.state(k) == "missing"]
        if not keys:
            return
        dialog = Dialog(self.window(), "补齐推荐驱动", 565)
        dialog.layout_box.addWidget(label("补齐推荐驱动", "heading"))
        total = sum(row["size"] for k in keys for row in recommendation(k))
        dialog.layout_box.addWidget(label(f"从 Maven Central 下载 {len(keys)} 项，约 {size_text(total)}。逐项校验文件并在本机加载。", "body", True))
        group = QWidget()
        content = box(group, s=7, m=(0, 0, 8, 0))
        for k in keys:
            content.addWidget(label(NAMES[k] + "   ·   " + display_version(k), "muted", True))
        dialog.scrolling_body(group, 248, 260)
        consent = QCheckBox("我已确认可以按上述各厂商的许可使用这些驱动。")
        dialog.layout_box.addWidget(consent)
        go = dialog.bottom("下载并检查")
        go.setEnabled(False)
        consent.toggled.connect(go.setEnabled)
        if dialog.exec() == QDialog.DialogCode.Accepted and consent.isChecked():
            self.bulk = True
            self.begin(keys)
        dialog.deleteLater()

    def probe_all(self):
        if self.active:
            self.queue.clear()
            self.status.setText("正在结束当前检查…")
            self.start.setEnabled(False)
        else:
            self.populate()
            self.begin([key for key, (state, _) in self.rows.items() if state != "missing"])

    def begin(self, keys):
        if self.active:
            return
        self.queue = list(keys)
        self.total = len(keys)
        self.fail = self.ticks = 0
        self.progress.setRange(0, self.total)
        self.progress.setValue(0)
        self.progress.show()
        self.start.setText("停止自检")
        self.advance()

    def advance(self):
        if not self.queue:
            self.progress.hide()
            self.active = None
            self.bulk = False
            self.start.setText("自检" if self.width() < 650 else "检查可用驱动")
            self.start.setEnabled(True)
            self.status.setText(f"已检查 {self.ticks} 项  ·  通过 {self.ticks-self.fail} 项  ·  失败 {self.fail} 项  ·  未连接数据库")
            self.populate()
            return
        self.active = key = self.queue.pop(0)
        action, driver = ("install", None) if self.bulk else self.pending or ("probe", self.custom.get(key))
        task = "下载并检查" if action == "install" else "检查"
        self.status.setText(f"正在{task} {NAMES[key]}    ·    {self.ticks+1} / {self.total}")
        self.populate()
        self.probeRequested.emit({"action": action, "engine": key, "driver": driver})

    def result(self, msg):
        key = self.active
        if not key:
            return
        good = msg.get("phase") == "probed" and msg.get("available") and msg.get("engine") == key
        if self.pending:
            if good:
                if self.pending[1]:
                    self.custom[key] = self.pending[1]
                else:
                    self.custom.pop(key, None)
                self.changed.emit(key)
            self.pending = None
        self.results[key] = (bool(good), msg.get("version", ""))
        self.fail += int(not good)
        self.ticks += 1
        self.progress.setValue(self.ticks)
        self.advance()
        if not good and self.total == 1:
            notice(self.window(), "驱动尚未就绪", msg.get("reason", "请检查版本、类名与依赖。"), True)
