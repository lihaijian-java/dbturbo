"""Qt desktop shell. A separate worker performs all database operations."""
from datetime import datetime
import json,os
from pathlib import Path
from PySide6.QtCore import QDir,QObject,QProcess,QProcessEnvironment,QTemporaryDir,QTimer,Qt,QSize,Signal
from PySide6.QtGui import QIcon,QFont,QCloseEvent,QKeySequence,QShortcut
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QStackedWidget,QDialog,QCheckBox,QSizePolicy)
from ui_parts import (LEFT,TOP,RIGHT,CENTER,VC,HAND,FIT,GROW,box,frame,symbol,button,label,rule,
                      flag,notice,Side,install_styles)
from art import SEA,SECOND,MINT,icon,picture,BRAND
from form import RestoreForm,Confirmation,NAMES
from pages import Help,Live
from history_ui import History
from export_ui import ExportForm
from exporter import file_path,checked_catalog,MAX_SELECTION
from dump import Stop
from driver_ui import Drivers
from engine_bridge import validate_form,short_error,STAGES
from transfer_ui import ACTION
from privacy import read_profile
import runtime

HEADERS=[
 ('新建还原','选择备份和目标库，确认后开始写入。'),
 ('任务记录','在本机管理还原断点。移除记录后，可以从回收站恢复。'),
 ('驱动中心','查看本机驱动，管理推荐版本或选择自己的 JAR。'),
 ('使用帮助','备份格式、连接保护和还原流程。'),
 ('还原进度','保持窗口打开，任务会在当前设备上执行。'),
 ('快速导出','将源库的表导出为 SQL 备份。建议使用只读账号，并在导出期间暂停写入。')]


class Channel(QObject):
    event=Signal(object)
    ended=Signal(object)
    def __init__(self,parent):
        super().__init__(parent)
        self.proc=None
        self.driver_stage=None
        self.review_stage=None
        self.review_key=None

    def clear_review_cache(self):
        if self.review_stage is not None and self.proc is None:
            self.review_stage.remove()
            self.review_stage=None
            self.review_key=None

    def work_directory(self,request):
        action=request.get('action')
        if action in ('plan','preflight','restore'):
            values=request['values']
            kind=values['engine']
            key=(values.get('backup'),kind,values.get('source_db'),bool(values.get('data_only')),
                 values.get('database') if kind=='oceanbase-mysql' else None)
            if self.review_key!=key:
                self.clear_review_cache()
            if self.review_stage is None and action!='restore':
                folder=QTemporaryDir(QDir.tempPath()+'/DBTurbo-review-XXXXXXXX')
                if folder.isValid():
                    self.review_stage=folder
                    self.review_key=key
            if self.review_stage is not None:
                folder=QTemporaryDir(self.review_stage.path()+'/check-XXXXXXXX')
                if folder.isValid():
                    request['reuse_index']=True
                    return folder
        return QTemporaryDir()

    def start(self,request):
        if self.proc is not None:raise RuntimeError('已有任务正在进行。')
        self.last={}
        self.preview=[]
        self.catalog=[]
        self.cancelling=False
        child=QProcess(self)
        check=request.get('action') in ('plan','preflight','restore','resume')
        if request.get('driver') or check:
            # The JVM may retain open JAR handles until the worker exits.
            # The parent owns the copies and removes them after process exit.
            stage=self.work_directory(request)
            if not stage.isValid():
                request.pop('password',None)
                child.deleteLater()
                QTimer.singleShot(0,lambda:self.ended.emit(
                    {'phase':'error','reason':'无法创建任务目录，请检查临时目录权限与磁盘空间。'}))
                return
            self.driver_stage=stage
            if check:
                request['control']=stage.path()
                request['preview']=True
            env=QProcessEnvironment.systemEnvironment()
            for name in ('TMP','TEMP','TMPDIR'):
                env.insert(name,stage.path())
            child.setProcessEnvironment(env)
        self.proc=child
        cmd=runtime.command('--worker')
        child.setProgram(cmd[0]);child.setArguments(cmd[1:])
        child.setWorkingDirectory(str(runtime.BASE))
        child.setStandardErrorFile(QProcess.nullDevice())
        child.readyReadStandardOutput.connect(self.read)
        child.finished.connect(self.complete)
        child.errorOccurred.connect(self.failed)
        child.start()
        child.write((json.dumps(request,ensure_ascii=True)+'\n').encode('ascii'))
        request.pop('password',None)
    def cancel_check(self):
        if self.proc is None or self.driver_stage is None:return False
        try:
            (Path(self.driver_stage.path())/'cancel-check').touch()
        except OSError:
            return False
        self.cancelling=True
        return True


    def send(self,word):
        if self.proc is not None:
            # A pause may arrive during the confirmation hand-off. Persist it
            # until child exit as well as signalling the pipe for low latency.
            if word=='pause' and self.driver_stage is not None:
                try:
                    (Path(self.driver_stage.path())/'pause').touch(exist_ok=False)
                except OSError:
                    pass
            self.proc.write((word+'\n').encode('ascii'))
    def read(self):
        child=self.proc
        if child is None:return
        while child.canReadLine():
            line=bytes(child.readLine(1024*512))
            try:
                msg=json.loads(line)
                if not isinstance(msg,dict) or 'phase' not in msg:continue
                if msg['phase']=='catalog_chunk':
                    names=msg.get('names')
                    if (msg.get('offset')==len(self.catalog) and type(names) is list and 0<len(names)<=128
                            and len(self.catalog)+len(names)<=MAX_SELECTION
                            and all(type(n) is str and 0<len(n)<=256 for n in names)):
                        self.catalog.extend(names)
                    continue
                if msg['phase']=='listed':
                    try:
                        msg={'phase':'listed','names':checked_catalog(self.catalog,msg)}
                    except Stop as exc:
                        msg={'phase':'error','reason':str(exc)}
                    self.catalog=[]
                if msg['phase']=='preview':
                    rows=msg.get('entries',[])
                    if (isinstance(rows,list) and len(rows)<=128 and len(self.preview)+len(rows)<=50000
                            and all(type(row)==list and len(row)==3 and type(row[0])==str and len(row[0])<=256
                                    and type(row[1])==int and row[1]>=0 and type(row[2])==str and row[2] in ACTION
                                    for row in rows)):
                        self.preview.extend(rows)
                    continue
                if msg['phase'] not in STAGES | {'confirm','preflight','planning','restore','resume','verify','error','exporting'}:continue
            except (ValueError,UnicodeError):continue
            self.last=msg
            self.event.emit(msg)
    def failed(self,reason):
        if reason==QProcess.ProcessError.FailedToStart:self.complete(127,None)
    def complete(self,rc,exit_status):
        if self.proc is None:return
        self.read()
        msg=self.last
        old,self.proc=self.proc,None
        old.deleteLater()
        if self.driver_stage is not None:
            self.driver_stage.remove()
            self.driver_stage=None
        if msg.get('phase')!='error' and (rc or msg.get('phase') not in STAGES):
            msg={'phase':'error','reason':'工作进程未能完成。请检查本机运行环境和磁盘空间，保留已有断点。'}
        self.ended.emit(msg)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(runtime.WINDOW_TITLE)
        self.setWindowIcon(QIcon(str(runtime.BASE/'assets/app.png')))
        geo=QApplication.primaryScreen().availableGeometry()
        # Size the client area in Qt logical pixels, including high-DPI desktops.
        self.setMinimumSize(max(1,min(860,geo.width()-32)),max(1,min(500,geo.height()-62)))
        self.resize(max(1,min(1170,geo.width()-40)),max(1,min(766,geo.height()-62)))
        self.move(geo.center()-self.rect().center())
        self.active=None
        self.running=False
        self.channel=Channel(self)
        self.timeout=QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.stop_readonly)
        self.channel.event.connect(self.event_received)
        self.channel.ended.connect(self.finished)
        self.confirm_dialog=None
        self.context={}
        shell=QWidget()
        shell.setObjectName('workspace')
        self.setCentralWidget(shell)
        root=box(shell,h=True)
        self.side=Side()
        self.side.setFixedWidth(207)
        root.addWidget(self.side)
        rail=box(self.side,m=(14,27,14,23))
        name=box(h=True,m=(9,0,2,0),s=10)
        logo=label();logo.setPixmap(picture(BRAND,41));logo.setFixedSize(41,41)
        self.logo=logo
        self.brand_row=name
        name.addWidget(logo)
        brand=box(s=1)
        brand.addWidget(label(runtime.PRODUCT,'logo'))
        brand.addWidget(label(runtime.LOCAL_NAME,'subLogo'))
        name.addLayout(brand,1);rail.addLayout(name)
        self.brand_gap=QWidget();self.brand_gap.setFixedHeight(35)
        rail.addWidget(self.brand_gap)
        self.nav=[]
        for i,(text,pic) in enumerate([('新建还原','new'),('任务记录','past'),('驱动中心','chip'),('使用帮助','help')]):
            if i==2:
                self.divider_row=QWidget()
                lines=box(self.divider_row,m=(0,12,0,18))
                divider=rule();divider.setStyleSheet('background:#315053;');lines.addWidget(divider)
                rail.addWidget(self.divider_row)
            b=button('   '+text,'nav',pic)
            b.setAccessibleName(text)
            b.setCheckable(True)
            b.clicked.connect(lambda _,idx=i:self.navigate(idx))
            b.setSizePolicy(GROW,FIT)
            rail.addWidget(b);rail.addSpacing(6)
            self.nav.append(b)
            if i==0:
                self.export_btn=button('   快速导出','nav','upload',lambda:self.navigate(5))
                self.export_btn.setAccessibleName('快速导出')
                self.export_btn.setCheckable(True)
                self.export_btn.setSizePolicy(GROW,FIT)
                rail.addWidget(self.export_btn);rail.addSpacing(6)
        rail.addStretch(1)
        self.version_panel=QWidget()
        local=box(self.version_panel,h=True,m=(11,0,0,1),s=7)
        self.version_button=button('','version',slot=self.check_updates)
        self.version_button.setAccessibleName('检查更新')
        self.version_button.setToolTip('DBTurbo '+runtime.app_version()+' · 从 GitHub 检查更新')
        self.version_button.setSizePolicy(GROW,FIT)
        local.addWidget(self.version_button,1)
        self.update_dialog=None
        rail.addWidget(self.version_panel)
        self.rail_mode=None
        right=box()
        root.addLayout(right,1)
        head,hl=frame('header',True,(33,23,33,19),12)
        self.header=head
        titles=box(s=6)
        self.title=label('','title')
        self.subtitle=label('','muted',True)
        titles.addWidget(self.title);titles.addWidget(self.subtitle)
        hl.addLayout(titles,1)
        self.update_notice=button('新版待安装','soft','refresh',self.check_updates)
        self.update_notice.setAccessibleName('查看已验证的更新')
        self.update_notice.hide()
        hl.addWidget(self.update_notice,0,VC)
        hl.addWidget(symbol('shield',SEA,18),0,VC)
        privacy=label('本机处理','chip')
        privacy.setToolTip('备份在本机解析。仅按你的操作连接数据库，不上传备份或连接信息。')
        hl.addWidget(privacy,0,VC)
        right.addWidget(head)
        self.pages=QStackedWidget()
        self.pages.setObjectName('pages')
        right.addWidget(self.pages,1)
        self.form=RestoreForm()
        self.history=History()
        self.drivers=Drivers()
        self.help=Help()
        self.help.check_updates.connect(self.check_updates)
        from updates import DailyUpdates
        self.updates=DailyUpdates(self)
        self.updates.changed.connect(self.update_hint)
        self.export=ExportForm()
        self.live=Live()
        self.export.request.connect(self.start_export)
        self.export.cancel.connect(lambda:self.channel.send('cancel'))
        self.export.restore.connect(self.open_export)
        self.export.manageDriver.connect(self.drivers.manage)
        self.export.dbtype.currentIndexChanged.connect(self.driver_hint)
        for p in (self.form,self.history,self.drivers,self.help,self.live,self.export):self.pages.addWidget(p)
        self.form.action.connect(self.start)
        self.form.changed.connect(lambda:self.navigate(0))
        self.history.create.connect(self.form.new_form)
        self.history.chosen.connect(self.load_job)
        self.history.writing.connect(self.history_busy)
        self.history.removed.connect(self.history_removed)
        self.drivers.probeRequested.connect(self.driver)
        self.drivers.changed.connect(self.driver_changed)
        self.form.manageDriver.connect(self.drivers.manage)
        self.form.dbtype.currentIndexChanged.connect(self.driver_hint)
        self.driver_hint()
        self.live.leaving.connect(self.return_to_form)
        self.live.records.connect(self.latest_jobs)
        self.live.pause.connect(lambda:self.channel.send('pause'))
        self.form.cancel_check.clicked.connect(self.cancel_check)
        self.live.cancel_check.clicked.connect(self.cancel_check)
        QShortcut(QKeySequence.StandardKey.Open,self,activated=self.browse)
        QShortcut(QKeySequence.StandardKey.New,self,activated=self.new)
        QShortcut(QKeySequence('F1'),self,activated=lambda:self.navigate(3) if not self.running else None)
        QShortcut(QKeySequence.StandardKey.Find,self,activated=self.focus_search)
        QShortcut(QKeySequence('F5'),self,activated=self.refresh_page)
        self.navigate(0)
        try:
            v=read_profile(runtime.ALIAS)
            if v.get('remember'):self.form.load(v)
        except Exception:
            self.form.state('本机历史设置不可读取。请检查当前登录用户。','warning','error')

    def fit_navigation(self):
        slim=self.width()<810
        short=self.height()<450
        snug=self.height()<365
        smallest=self.width()<665
        narrow=self.width()<1090
        mode=(smallest,slim,narrow,short,snug)
        if self.rail_mode==mode:return
        self.rail_mode=mode
        width=112 if smallest else 120 if slim else 191 if narrow else 207
        self.side.setFixedWidth(width)
        outer=4 if smallest else 7 if slim else 14
        self.side.layout().setContentsMargins(outer,10 if short else 27,outer,9 if short else 23)
        self.brand_row.setContentsMargins(5 if slim else 9,0,2,0)
        self.logo.setVisible(not slim)
        self.brand_gap.setFixedHeight(8 if short else 35)
        self.divider_row.layout().setContentsMargins(0,3 if short else 12,0,6 if short else 18)
        self.version_panel.setVisible(not snug)
        self.version_panel.layout().setContentsMargins(0,0,0,1)

        for item in [*self.nav,self.export_btn]:
            item.setText((' ' if slim else '   ')+item.accessibleName())
            item.setStyleSheet(('padding:0 6px; font-size:14px;' if slim else '')+
                               ('min-height:34px;' if snug else 'min-height:39px;' if short else ''))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if not hasattr(self,'live'):return
        narrow=self.width()<1090
        tiny=self.width()<900
        compact=self.height()<740
        self.fit_navigation()
        self.update_hint()
        slim=self.width()<810
        self.header.layout().setContentsMargins(28 if narrow else 33,14 if compact else 23,30,12 if compact else 19)
        pad=8 if slim else 14 if tiny else 24 if narrow else 32
        for page in (self.form,self.export):
            page.area.widget().layout().setContentsMargins(pad,0,pad,12 if compact else 22)
            page.area.widget().layout().setSpacing(10 if compact else 15)
            page.drop.layout().setContentsMargins(10 if slim else 20,10 if compact else 17,10 if slim else 20,10 if compact else 17)
            page.connection_bar.setSpacing(4 if slim else 9)
            page.connection_icon.setVisible(self.width()>=665)
            page.card.layout().setSpacing(9 if compact else 13)
            page.grid.setVerticalSpacing(10 if compact else 15)
            page.grid.setHorizontalSpacing(10 if tiny else 16)
            page.address_row.setSpacing(10 if tiny else 16)
            page.card.layout().setContentsMargins(10 if slim else 15 if tiny else 22,12 if compact else 15,10 if slim else 15 if tiny else 22,12 if compact else 17)
            page.footer.layout().setContentsMargins(24 if narrow else 32,10 if compact else 15,24 if narrow else 32,10 if compact else 16)

    def focus_search(self):
        page=self.pages.currentWidget()
        if not self.running and page in (self.history,self.drivers,self.help):
            page.search.setFocus()
            page.search.selectAll()

    def refresh_page(self):
        if self.running:return
        page=self.pages.currentWidget()
        if page==self.history:self.history.refresh()
        elif page==self.drivers:self.drivers.populate()

    def history_busy(self,active):
        self.active='history' if active else None
        self.set_busy(active)

    def history_removed(self,ids):
        if self.form.job in ids:
            self.channel.clear_review_cache()
            self.form.load({})

    def latest_jobs(self):
        self.history.set_view(False)
        self.navigate(1)

    def browse(self):
        if not self.running:
            if self.pages.currentIndex()==5:return self.export.choose_file()
            if self.form.job:self.form.new_form()
            self.navigate(0);self.form.drop.pick()

    def new(self):
        if not self.running:self.form.new_form()

    def load_job(self,item):
        v=dict(item['config'])
        v['engine']=item['kind']
        self.form.load(v,item['id'],item['complete'])
        self.navigate(0)

    def navigate(self,index):
        if self.running and index!=4:return
        if index!=0:self.form.reveal.setChecked(False)
        if index!=5:self.export.reveal.setChecked(False)
        self.export_btn.setChecked(index==5)
        if self.pages.currentIndex()==4 and index==0 and self.active in ('restore','verify','resume'):
            self.form.initial()
        self.pages.setCurrentIndex(index)
        title,desc=HEADERS[index]
        if index==0 and self.form.job:
            title='复核任务' if self.form.job_complete else '断点续跑'
            desc='核对原备份和目标数据库，在本机继续任务。'
        self.title.setText(title)
        self.subtitle.setText(desc)
        for i,b in enumerate(self.nav):b.setChecked(i==(0 if index==4 else index))
        if index==1:self.history.refresh()
        if index==2:self.drivers.populate()
        if index in (0,5):self.driver_hint()

    def return_to_form(self):
        self.navigate(0)

    def update_hint(self):
        status=self.updates
        slim=self.width()<810
        tip='DBTurbo '+runtime.app_version()+' · 从 GitHub 检查更新'
        text='检查更新' if slim else 'v'+runtime.app_version()+'   检查更新'
        color='#9ED4CA'
        if status.worker:
            info=status.progress
            if info.get('phase')=='downloading':
                percent=min(100,info.get('done',0)*100//max(1,info.get('size',0)))
                text=f'下载 {percent}%' if slim else f'下载新版  {percent}%'
            else:
                text='验证更新' if info.get('phase')=='verifying' else '检查中…'
            tip='后台检查和下载更新。点击查看进度或取消。'
        elif status.ready:
            v='v'+status.ready['version']
            text='新版就绪' if slim or len(v)>10 else v+'   已就绪'
            color='#D7F995'
            tip=v+' 已下载并通过校验。点击查看安装选项。'
        elif status.problem:
            tip=status.problem+' 点击重新检查。'
        self.version_button.setToolTip(tip)
        self.version_button.setText(text)
        self.version_button.setIcon(icon('refresh',color,15))
        self.update_notice.setToolTip(tip)
        self.update_notice.setVisible(bool(status.ready) and not self.running and not status.worker and self.width()>=940)
        self.help.update_button.setText('查看新版' if status.ready else '检查更新')

    def check_updates(self):
        if self.running or self.update_dialog is not None:
            return
        from updates import UpdateDialog
        self.form.reveal.setChecked(False)
        self.export.reveal.setChecked(False)
        dialog=self.update_dialog=UpdateDialog(self)
        dialog.finished.connect(self.update_finished)
        dialog.open()
        self.updates.present(dialog)

    def update_finished(self,result):
        dialog=self.update_dialog
        self.update_dialog=None
        dialog.deleteLater()
        if not dialog.committed:
            self.updates.schedule()
            return
        self.channel.clear_review_cache()
        self.form.clear_secret()
        self.export.clear_secret()
        QApplication.quit()

    def set_busy(self,active):
        self.running=active
        self.updates.busy(active)
        for b in self.nav:b.setEnabled(not active)
        self.export_btn.setEnabled(not active)
        self.version_button.setEnabled(not active)
        self.help.update_button.setEnabled(not active)
        self.export.busy(active)
        self.form.busy(active)

    def driver_hint(self,*_):
        for page in (self.form,self.export):
            key=page.key()
            state=self.drivers.state(key)
            page.driver.setText({'custom':'本地 JAR','missing':'配置驱动'}.get(state,'驱动'))
            page.driver.setToolTip('仅本次使用选定的本地 JAR' if state=='custom' else '查看驱动、下载推荐版本或选择本地 JAR。')

    def driver_changed(self,key):
        for page in (self.form,self.export):
            if page.key()==key:
                page.clear_secret()
                page.target_changed('driver')
        self.driver_hint()

    def driver(self,request):
        self.active='probe'
        self.set_busy(True)
        if self.pages.currentIndex() in (0,5):
            self.pages.currentWidget().transfer.start('install' if request['action']=='install' else 'driver')
            self.pages.currentWidget().state('正在下载并检查驱动…' if request['action']=='install' else '正在检查驱动…','muted','timer')
        self.channel.start(request)
        self.timeout.start(240000 if request['action']=='install' else 45000)

    def cancel_check(self):
        if not self.running or self.active not in ('plan','preflight','restore','resume'):return
        if self.confirm_dialog is not None:return
        if not self.channel.cancel_check():return
        self.form.cancel_check.setEnabled(False)
        self.live.cancel_check.setEnabled(False)
        detail='正在取消，将在当前读取或数据库调用返回后清理临时文件。'
        if self.active in ('plan','preflight'):
            self.form.state(detail)
        else:
            self.live.detail.setText(detail)

    def stop_readonly(self):
        # Never kill a writing worker. Only interrupt idle connection/driver checks.
        if self.active in ('connect','probe','source_connect','tables') and self.channel.proc is not None:
            self.channel.last={'phase':'error','reason':'连接或驱动检查超时。请核对网络、服务状态与驱动版本。'}
            self.channel.proc.kill()

    def open_export(self,values):
        if self.running:return
        self.form.load(values)
        self.navigate(0)
        self.form.state('已带入备份，请选择独立的目标库。')

    def start_export(self,action):
        if self.running or self.update_dialog is not None:return
        page=self.export
        values=page.values()
        settings=page.settings()
        pwd='' if page.key()=='sqlite' else page.inputs['password'].text()
        try:
            if page.by_url.isChecked() and page.url_error:
                return notice(self,'请核对连接 URL',page.url_error,True)
            validate_form(values,'connect')
            if action=='export' and page.needs_selection():
                page.scope.setFocus()
                return notice(self,'请重新确认导出范围','源连接已修改。请重新选择表，或明确选择全部普通表。')
            if action=='export':file_path(settings['file'],runtime.BASE)
            if self.drivers.state(page.key())=='missing':
                page.state('请先配置源库驱动。')
                return self.drivers.manage(page.key())
            if page.key()!='sqlite':
                if not pwd:
                    page.inputs['password'].setFocus()
                    return notice(self,'请填写密码','源库密码仅供本次本机操作使用。')
                if not any(values.get(k) for k in ('trusted_network','tls','ssl_ca')) and values['host'] not in ('localhost','127.0.0.1'):
                    page.conn.setFocus()
                    return notice(self,'请选择连接保护方式','请使用验证过的 TLS 连接，或先核实专网和隧道。')
        except Exception as exc:
            page.state('请核对导出设置。','warning','error')
            return notice(self,'请检查输入',short_error(exc).replace('目标','源'),True)
        self.active=action
        self.terminal=None
        self.set_busy(True)
        page.reveal.setChecked(False)
        if action=='export':
            page.begin()
        else:
            page.transfer.start('connecting')
            page.state('正在读取表清单…' if action=='tables' else '正在连接源数据库…','muted','timer')
            self.timeout.start(90000)
        self.channel.start(dict(action=action,values=values,password=pwd,export=settings,
                                driver=self.drivers.custom.get(page.key())))

    def start(self,action):
        if self.running or self.update_dialog is not None:return
        values=self.form.values()
        pwd='' if action=='plan' or self.form.key()=='sqlite' else self.form.inputs['password'].text()
        try:
            if action!='plan' and self.form.by_url.isChecked() and self.form.url_error:
                return notice(self,'请核对连接 URL',self.form.url_error,True)
            validate_form(values,action)
            if action!='plan' and self.drivers.state(values['engine'])=='missing':
                self.form.state('请先配置驱动，再继续连接。')
                return self.drivers.manage(values['engine'])
            if action!='plan' and values['engine']!='sqlite':
                if not pwd:
                    self.form.inputs['password'].setFocus()
                    return notice(self,'请填写密码','密码只交给本次操作的本机进程，不会保存在任务中。')
                if not values.get('trusted_network') and not values.get('tls') and not values.get('ssl_ca') and values['host'] not in ('localhost','127.0.0.1'):
                    self.form.conn.setFocus()
                    return notice(self,'请选择连接保护方式','远程连接请验证 TLS 证书，或核实专网和隧道后在连接保护中选择对应选项。')
        except Exception as exc:
            self.form.state('请补全信息后重试。','warning','error')
            return notice(self,'请检查输入',short_error(exc),True)
        self.active=action
        self.context=values
        self.terminal=None
        self.set_busy(True)
        if action in ('restore','resume','verify'):
            self.live.start(action,values)
            self.navigate(4)
            self.form.clear_secret()
        else:
            self.form.reveal.setChecked(False)
            self.form.checking(action)
            self.form.state({'plan':'正在离线分析备份…','connect':'正在连接目标数据库…','preflight':'正在检查备份和目标库…'}[action],
                            'muted','timer')
        driver=self.drivers.custom.get(values['engine']) if action!='plan' else None
        self.channel.start(dict(action=action,values=values,password=pwd,driver=driver))
        if action=='connect':self.timeout.start(60000)
        pwd=None

    def event_received(self,msg):
        phase=msg['phase']
        if self.channel.cancelling:
            if phase=='confirm':self.channel.send('cancel')
            return
        if msg.get('activity') and self.active in ('plan','preflight'):
            self.form.transfer.update_stage(msg)
        if self.active=='tables' and phase=='exporting':
            self.export.transfer.update_stage(msg)
        if self.active=='export' and phase=='exporting':
            self.export.progress(msg)
        if self.active in ('restore','resume','verify') and phase not in STAGES|{'error'}:
            self.live.update_event(msg)
        if phase=='confirm':
            dialog=Confirmation(self,self.context,msg,self.active,self.channel.preview)
            self.confirm_dialog=dialog
            # Do not run a nested event loop in a QProcess readyRead slot. It
            # can delay the first restore event past a small table's commit.
            def respond(result):
                approved=(result==QDialog.DialogCode.Accepted and dialog.consent.isChecked())
                self.confirm_dialog=None
                if approved and self.running:
                    self.live.update_event({'phase':self.active})
                self.channel.send(msg['nonce'] if approved else 'cancel')
                dialog.deleteLater()
            dialog.finished.connect(respond)
            dialog.open()

    def finished(self,msg):
        self.timeout.stop()
        if self.confirm_dialog is not None:
            self.confirm_dialog.reject()
        self.set_busy(False)
        action=self.active
        phase=msg['phase'];self.terminal=phase
        entries,self.channel.preview=self.channel.preview,[]
        if action in ('source_connect','tables','export'):
            if phase=='error':
                self.export.state('导出操作未完成。','warning','error')
                return notice(self,'操作未通过',msg.get('reason','请检查源库和输出位置。'),True)
            if phase=='connected':self.export.state('已连接源库。','success','ok')
            if phase=='listed':
                self.export.state(f"读取到 {len(msg['names']):,} 张普通表。",'success','ok')
                self.export.select(msg['names'])
            if phase=='cancelled':self.export.state('已取消导出，未生成备份文件。')
            if phase=='exported':self.export.completed(msg)
            return
        if action=='probe':
            self.drivers.result(msg)
            if self.pages.currentIndex() in (0,5) and not self.running:
                self.driver_hint()
                page=self.pages.currentWidget()
                if phase=='probed':page.state('驱动已就绪，请继续填写连接。','success','ok')
                else:page.state('驱动不可用，请核对驱动文件。','warning','error')
            return
        if action in ('restore','resume','verify'):
            self.live.update_event(msg)
            if phase=='verified':
                self.form.extra={}
                self.form.load(self.form.values(),keep_protection=True)
            return
        if phase=='error':
            self.form.state('请核对设置后重试。','warning','error')
            return notice(self,'操作未通过',msg.get('reason','请检查输入。'),True)
        if phase=='cancelled':
            self.form.state('检查已取消，未写入目标库。')
        elif phase=='connected':
            self.form.state('已连接，目标类型和会话已核对。','success','ok')
        elif phase in ('checked','planned'):
            self.form.drop.counts(msg,entries)
            self.form.state('预检通过，尚未写入。' if phase=='checked' else '分析完成，未连接数据库。','success','ok')
    def closeEvent(self,e):
        if self.update_dialog is not None:
            e.ignore()
            self.update_dialog.raise_()
            return
        if self.running:
            e.ignore()
            if self.active=='history':
                return notice(self,'正在处理任务记录','请等本机记录处理完成后再关闭窗口。')
            if self.active=='export':
                return notice(self,'正在导出','请等待任务完成，或点击「取消导出」并等待临时文件清理完毕。')
            if self.active=='probe':
                self.drivers.queue.clear()
                self.drivers.status.setText('等待当前驱动检查完成后再退出。')
                return
            return notice(self,'任务尚未结束','请等当前阶段完成。写入过程中可以选择安全暂停，在保存断点后退出。')
        self.form.clear_secret()
        self.export.clear_secret()
        self.updates.shutdown()
        self.channel.clear_review_cache()
        e.accept()


def run():
    app=QApplication([])
    install_styles(app)
    window=Window()
    window.show()
    app.aboutToQuit.connect(window.updates.shutdown)
    window.updates.start()
    return app.exec()
