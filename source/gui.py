"""Qt desktop shell. A separate worker performs all database operations."""
from datetime import datetime
import json,os
from pathlib import Path
from PySide6.QtCore import QObject,QProcess,QTimer,Qt,QSize,Signal
from PySide6.QtGui import QIcon,QFont,QCloseEvent,QKeySequence,QShortcut
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QStackedWidget,QDialog,QCheckBox,QSizePolicy)
from ui_parts import (LEFT,TOP,RIGHT,CENTER,VC,HAND,FIT,GROW,box,frame,symbol,button,label,rule,
                      flag,notice,Side,install_styles)
from art import SEA,SECOND,MINT,icon,picture,BRAND
from form import RestoreForm,Confirmation,NAMES
from pages import History,Help,Live
from export_ui import ExportForm
from exporter import file_path
from driver_ui import Drivers
from engine_bridge import validate_form,short_error,STAGES
from privacy import read_profile
import runtime

HEADERS=[
 ('新建还原','选择备份和目标库，确认后开始写入。'),
 ('任务记录','保存在当前设备上的还原任务。可从断点续跑或重新复核。'),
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
    def start(self,request):
        if self.proc is not None:raise RuntimeError('已有任务正在进行。')
        self.last={}
        child=QProcess(self)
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
    def send(self,word):
        if self.proc is not None:
            self.proc.write((word+'\n').encode('ascii'))
    def read(self):
        child=self.proc
        if child is None:return
        while child.canReadLine():
            line=bytes(child.readLine(1024*512))
            try:
                msg=json.loads(line)
                if not isinstance(msg,dict) or 'phase' not in msg:continue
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
        if msg.get('phase')!='error' and (rc or msg.get('phase') not in STAGES):
            msg={'phase':'error','reason':'工作进程未能完成。请检查本机运行环境和磁盘空间，保留已有断点。'}
        self.ended.emit(msg)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(runtime.WINDOW_TITLE)
        self.setWindowIcon(QIcon(str(runtime.BASE/'assets/app.png')))
        geo=QApplication.primaryScreen().availableGeometry()
        self.setMinimumSize(min(860,max(740,geo.width()-32)),min(500,max(390,geo.height()-62)))
        self.resize(min(1170,geo.width()-40),min(766,geo.height()-62))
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
        name.addWidget(logo)
        brand=box(s=1)
        brand.addWidget(label(runtime.PRODUCT,'logo'))
        brand.addWidget(label(runtime.LOCAL_NAME,'subLogo'))
        name.addLayout(brand,1);rail.addLayout(name)
        rail.addSpacing(35)
        self.nav=[]
        for i,(text,pic) in enumerate([('新建还原','new'),('任务记录','past'),('驱动中心','chip'),('使用帮助','help')]):
            if i==2:
                rail.addSpacing(12)
                divider=rule();divider.setStyleSheet('background:#315053;');rail.addWidget(divider)
                rail.addSpacing(18)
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
        local=box(h=True,m=(11,0,0,1),s=7)
        local.addWidget(symbol('laptop','#8EC2B9',16))
        local.addWidget(label('桌面版  '+runtime.app_version(),'navCap'),1)
        rail.addLayout(local)
        right=box()
        root.addLayout(right,1)
        head,hl=frame('header',True,(33,23,33,19),12)
        self.header=head
        titles=box(s=6)
        self.title=label('','title')
        self.subtitle=label('','muted',True)
        titles.addWidget(self.title);titles.addWidget(self.subtitle)
        hl.addLayout(titles,1)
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
        self.drivers.probeRequested.connect(self.driver)
        self.drivers.changed.connect(self.driver_changed)
        self.form.manageDriver.connect(self.drivers.manage)
        self.form.dbtype.currentIndexChanged.connect(self.driver_hint)
        self.driver_hint()
        self.live.leaving.connect(self.return_to_form)
        self.live.records.connect(lambda:self.navigate(1))
        self.live.pause.connect(lambda:self.channel.send('pause'))
        QShortcut(QKeySequence.StandardKey.Open,self,activated=self.browse)
        QShortcut(QKeySequence.StandardKey.New,self,activated=self.new)
        QShortcut(QKeySequence('F1'),self,activated=lambda:self.navigate(3) if not self.running else None)
        self.navigate(0)
        try:
            v=read_profile(runtime.ALIAS)
            if v.get('remember'):self.form.load(v)
        except Exception:
            self.form.state('本机历史设置不可读取。请检查当前登录用户。','warning','error')

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if not hasattr(self,'live'):return
        narrow=self.width()<1090
        tiny=self.width()<900
        compact=self.height()<740
        self.side.setFixedWidth(191 if narrow else 207)
        self.header.layout().setContentsMargins(28 if narrow else 33,14 if compact else 23,30,12 if compact else 19)
        pad=14 if tiny else 24 if narrow else 32
        for page in (self.form,self.export):
            page.area.widget().layout().setContentsMargins(pad,0,pad,12 if compact else 22)
            page.area.widget().layout().setSpacing(10 if compact else 15)
            page.drop.layout().setContentsMargins(20,10 if compact else 17,20,10 if compact else 17)
            page.card.layout().setSpacing(9 if compact else 13)
            page.grid.setVerticalSpacing(10 if compact else 15)
            page.grid.setHorizontalSpacing(10 if tiny else 16)
            page.address_row.setSpacing(10 if tiny else 16)
            page.card.layout().setContentsMargins(15 if tiny else 22,12 if compact else 15,15 if tiny else 22,12 if compact else 17)
            page.footer.layout().setContentsMargins(24 if narrow else 32,10 if compact else 15,24 if narrow else 32,10 if compact else 16)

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

    def set_busy(self,active):
        self.running=active
        for b in self.nav:b.setEnabled(not active)
        self.export_btn.setEnabled(not active)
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
                page.target_changed('host')
        self.driver_hint()

    def driver(self,request):
        self.active='probe'
        self.set_busy(True)
        if self.pages.currentIndex() in (0,5):
            self.pages.currentWidget().state('正在下载并检查驱动…' if request['action']=='install' else '正在检查驱动…','muted','timer')
        self.channel.start(request)
        self.timeout.start(240000 if request['action']=='install' else 45000)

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
        if self.running:return
        page=self.export
        values=page.values()
        settings=page.settings()
        pwd='' if page.key()=='sqlite' else page.inputs['password'].text()
        try:
            if page.by_url.isChecked() and page.url_error:
                return notice(self,'请核对连接 URL',page.url_error,True)
            validate_form(values,'connect')
            if action=='export':file_path(settings['file'],runtime.BASE)
            if self.drivers.state(page.key())=='missing':
                page.state('请先配置源库驱动。')
                return self.drivers.manage(page.key())
            if page.key()!='sqlite':
                if not pwd:
                    page.inputs['password'].setFocus()
                    return notice(self,'请填写密码','源库密码仅供本次本机操作使用。')
                if not any(values.get(k) for k in ('trusted_network','tls','ssl_ca')) and values['host'] not in ('localhost','127.0.0.1'):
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
            page.state('正在读取表清单…' if action=='tables' else '正在连接源数据库…','muted','timer')
            self.timeout.start(90000)
        self.channel.start(dict(action=action,values=values,password=pwd,export=settings,
                                driver=self.drivers.custom.get(page.key())))

    def start(self,action):
        if self.running:return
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
            self.form.state({'plan':'正在离线分析备份…','connect':'正在连接目标数据库…','preflight':'正在检查备份和目标库…'}[action],
                            'muted','timer')
        driver=self.drivers.custom.get(values['engine']) if action!='plan' else None
        self.channel.start(dict(action=action,values=values,password=pwd,driver=driver))
        if action=='connect':self.timeout.start(60000)
        pwd=None

    def event_received(self,msg):
        phase=msg['phase']
        if self.active=='export' and phase=='exporting':
            self.export.progress(msg)
        if self.active in ('restore','resume','verify') and phase not in STAGES|{'error'}:
            self.live.update_event(msg)
        if phase=='confirm':
            dialog=Confirmation(self,self.context,msg,self.active)
            self.confirm_dialog=dialog
            response=dialog.exec()==QDialog.DialogCode.Accepted
            self.confirm_dialog=None
            self.channel.send(msg['nonce'] if response and dialog.consent.isChecked() else 'cancel')
            dialog.deleteLater()

    def finished(self,msg):
        self.timeout.stop()
        self.set_busy(False)
        action=self.active
        phase=msg['phase'];self.terminal=phase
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
                self.form.conn.setCurrentIndex(0)
                self.form.load(self.form.values())
            return
        if phase=='error':
            self.form.state('请核对设置后重试。','warning','error')
            return notice(self,'操作未通过',msg.get('reason','请检查输入。'),True)
        if phase=='connected':
            self.form.state('已连接，目标类型和会话已核对。','success','ok')
        elif phase in ('checked','planned'):
            self.form.drop.counts(msg)
            self.form.state('预检通过，尚未写入。' if phase=='checked' else '分析完成，未连接数据库。','success','ok')
    def closeEvent(self,e):
        if self.running:
            e.ignore()
            if self.active=='export':
                return notice(self,'正在导出','请等待任务完成，或点击「取消导出」并等待临时文件清理完毕。')
            if self.active=='probe':
                self.drivers.queue.clear()
                self.drivers.status.setText('等待当前驱动检查完成后再退出。')
                return
            return notice(self,'任务尚未结束','请等当前阶段完成。写入过程中可以选择安全暂停，在保存断点后退出。')
        self.form.clear_secret()
        self.export.clear_secret()
        e.accept()


def run():
    app=QApplication([])
    install_styles(app)
    window=Window()
    window.show()
    return app.exec()
