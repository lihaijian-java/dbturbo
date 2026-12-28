"""The restore workspace. Sensitive data stays inside the current form and one local worker."""
from pathlib import Path
import os
from PySide6.QtCore import Qt,QSize,Signal,QEvent
from PySide6.QtGui import QAction,QColor,QPainter,QPen,QPainterPath,QBrush
from PySide6.QtWidgets import QFrame,QWidget,QLabel,QLineEdit,QGridLayout,QFileDialog,QCheckBox,QPushButton,QSizePolicy,QDialog,QScrollArea,QButtonGroup
from ui_parts import (LEFT,TOP,CENTER,RIGHT,VC,PLAIN,HAND,FIT,GROW,button,box,frame,field,rule,
                      edit,combo,symbol,label,notice,Dialog,ElideLabel,scroll,flag,size_text)
from art import SEA,INK,SECOND,glyph,icon
from catalog import PROFILES, VALIDATED
from backups import classify, FILTERS, FORMATS
from connection_url import parse_url, example, has_credentials, AUTH_HINT
from dump import Stop
import runtime
from engine_bridge import RUNNABLE,TLS_ENGINES
from transfer_ui import TransferStrip, show_review

NAMES={k:p.label or k for k,p in PROFILES.items()}
NAMES.update({'oceanbase-mysql':'OceanBase · MySQL','oceanbase-oracle':'OceanBase · Oracle',
              'dm':'达梦 DM8','tdsql':'TDSQL · MySQL','kingbase8':'人大金仓 V8','polardb-pg':'PolarDB · PG',
              'polardb-oracle':'PolarDB · PG 兼容 Oracle','derby':'Apache Derby'})
ORDER=['mysql','postgresql','oracle','sqlserver','oceanbase-mysql','dm','mariadb','opengauss',
       'tdsql','sqlite','h2','derby']
ORDER+=[k for k in RUNNABLE if k not in ORDER]
OPTS=['source_db','keep','replace','keep_before','data_only','local','parallel','trial','server','ssl_ca']
ALIASES={
    'oceanbase-mysql':'OB MySQL 海洋数据库 蚂蚁', 'oceanbase-oracle':'OB Oracle 海洋数据库 蚂蚁',
    'postgresql':'PG Postgres', 'oracle':'Oracle Free 甲骨文', 'dm':'达梦 Dameng DM8',
    'kingbase8':'KingbaseES KES 人大金仓 金仓 V8 PG', 'sqlserver':'MSSQL Microsoft 微软',
    'opengauss':'开源高斯 Open Gauss', 'gaussdb':'华为高斯', 'highgo':'瀚高 HGDB',
    'tdsql':'腾讯 TXSQL', 'polardb-pg':'阿里 PostgreSQL', 'polardb-oracle':'阿里 PostgreSQL Oracle',
    'oscar':'神通', 'vastbase':'海量数据', 'xugu':'虚谷', 'derby':'Apache Derby',
    'gbase':'南大通用 8a', 'gbase8s':'南大通用 8s', 'sqlite':'本机文件 本地文件',
    'db2':'IBM Db2', 'informix':'IBM Informix', 'teledbx':'天翼 TeleDB X'
}

class FileDrop(QFrame):
    changed=Signal(str)
    analyze=Signal()
    sample=Signal()
    def __init__(self):
        super().__init__()
        self.setObjectName('file')
        self.setAcceptDrops(True)
        self.setSizePolicy(GROW,FIT)
        line=box(self,True,(22,17,20,17),17)
        self.badge=label()
        self.badge.setAlignment(CENTER);self.badge.setFixedSize(50,50)
        self.badge.setStyleSheet('background:#E6F5F0;border-radius:12px;')
        line.addWidget(self.badge)
        words=box(s=6)
        self.title=ElideLabel('','heading')
        self.subtitle=ElideLabel('','muted')
        words.addWidget(self.title);words.addWidget(self.subtitle)
        line.addLayout(words,1)
        self.inspect=button('离线分析','link','scan',self.analyze.emit)
        self.inspect.setToolTip('只扫描备份文件，不连接数据库。')
        self.demo=button('试用示例','link','play',self.sample.emit)
        self.demo.setToolTip('载入内置的 SQLite 演示脚本。不会连接外部服务器。')
        line.addWidget(self.demo)
        self.browse=button('选择备份','alt','folder',self.pick)
        self.details=button('表清单','link','table',lambda:show_review(self,self.entries,self.total))
        line.addWidget(self.details)
        line.addWidget(self.inspect)
        line.addWidget(self.browse)
        self.set_file('',False)
    def pick(self):
        filename,_=QFileDialog.getOpenFileName(self,'选择备份文件','',FILTERS)
        if filename:self.choose(filename)

    def choose(self,name):
        try:
            fmt=classify(name)
        except (Stop, OSError) as exc:
            hint=str(exc) if isinstance(exc,Stop) else '请检查文件路径和读取权限。'
            notice(self,'无法使用这个备份',hint,True)
            return False
        self.set_file(name,fmt=fmt)
        return True
    def set_file(self,name,notify=True,fmt=None):
        self.path=name
        flag(self,'filled',bool(name))
        self.badge.setPixmap(glyph('file' if name else 'upload',SEA,26))
        self.title.display(Path(name).name if name else '拖入备份文件')
        self.title.setToolTip(name or '也可以点击右侧按钮，从本机选择备份。')
        self.browse.setText('重新选择' if name else '选择备份')
        self.inspect.setVisible(bool(name))
        self.demo.setVisible(not name)
        # Never open a remembered backup while constructing the window. A stale
        # removable drive or a disconnected share may block for several seconds.
        self.file_info='UTF-8 SQL  ·  .sql.gz  ·  单脚本 ZIP'
        if name:
            path=Path(name)
            self.file_info=f'已载入路径，预检时核对文件    ·    {path.parent}'
            if notify:
                try:
                    fmt=fmt or classify(path)
                    info='在本机临时解压，用完清除' if fmt!='sql' else str(path.parent)
                    self.file_info=f'{FORMATS[fmt]}    ·    {size_text(path.stat().st_size)}    ·    {info}'
                except Stop as exc:self.file_info=str(exc)
                except OSError:self.file_info='原文件不可用，请重新选择备份。'
        self.reset_info()
        if notify:self.changed.emit(name)
    def clear_preview(self):
        self.entries=[]
        self.total=0
        self.details.hide()
    def reset_info(self):
        self.clear_preview()
        self.subtitle.display(self.file_info)
    def counts(self,event,entries=()):
        t=event.get('tables',0);r=event.get('rows',0);v=event.get('views',0)
        self.entries=entries
        self.total=t
        self.details.setVisible(bool(entries))
        info=f'{t:,} 张表    ·    {r:,} 行'
        if v:info+=f'    ·    {v:,} 个视图'
        if event.get('skipped_drops'):info+=f'    ·    已忽略 {event["skipped_drops"]} 条 DROP'
        if event.get('bytes'):info+=f'    ·    {size_text(event["bytes"])}'
        self.subtitle.display(info)
    def dragEnterEvent(self,event):
        urls=event.mimeData().urls()
        if len(urls)==1 and urls[0].isLocalFile():
            flag(self,'active',True);event.acceptProposedAction()
    def dragLeaveEvent(self,event):flag(self,'active',False)
    def dropEvent(self,event):
        flag(self,'active',False)
        urls=event.mimeData().urls()
        if len(urls)==1 and urls[0].isLocalFile():
            p=urls[0].toLocalFile()
            if self.choose(p):event.acceptProposedAction()


def checkbox(text,checked=False):
    w=QCheckBox(text);w.setChecked(checked);w.setCursor(HAND)
    return w


class Advanced(Dialog):
    def __init__(self,parent,k,data):
        super().__init__(parent,'还原选项',592)
        self.items={}
        form=self.layout_box
        heading=box(h=True,s=10)
        heading.addWidget(symbol('tune',SEA,22))
        heading.addWidget(label('还原选项','heading'),1)
        heading.addWidget(label(NAMES[k],'badge'))
        form.addLayout(heading)
        tip=label('默认遇到同名对象就停止。表名使用英文逗号分隔，保留表也会复核。','muted',True)
        form.addWidget(tip)
        group=QWidget()
        l=box(group,m=(1,1,11,1),s=10 if self.tight else 12)
        l.setAlignment(TOP)
        def add(key,title,hint):
            e=edit(hint);e.setText(data.get(key,''))
            self.items[key]=e;l.addWidget(field(title,e))
        def tick(key,title):
            c=checkbox(title,data.get(key,False))
            self.items[key]=c;l.addWidget(c)
        add('source_db','备份中的源库或模式','可选，填写导出时的名称')
        add('keep','保留已完成的表','例如 dict_area,dict_type')
        add('keep_before','保留到这张表之前','按备份中的建表顺序，不含这张表')
        if k=='oceanbase-mysql':
            add('replace','重建指定表并保留旧表','仅填写已确认允许重建的表')
            par=combo()
            for val,text in (('8','8 路上限（自动调节）'),('1','1 路（单连接）'),('2','2 路并发'),('4','4 路并发'),('12','12 路并发'),('16','16 路并发')):
                par.addItem(text,val)
            par_val=str(data.get('parallel') or '8')
            if par.findData(par_val)<0 and par_val.isdigit() and 1<=int(par_val)<=16:
                par.addItem(f'{par_val} 路并发',par_val)
            idx=par.findData(par_val)
            par.setCurrentIndex(idx if idx>=0 else 0)
            self.items['parallel']=par;l.addWidget(field('并行连接上限',par))
            par.setToolTip('实际写入并发会按租户的内存压力和每批耗时自动调低或恢复。')
            tick('local','尝试内存批量装载（需要 LOCAL 权限，默认使用并发 INSERT）')
        else:
            if k!='sqlite':
                par=combo()
                for val,text in (('4','4 路并发（推荐）'),('1','1 路（单连接）'),('2','2 路并发'),('8','8 路并发'),('12','12 路并发'),('16','16 路并发')):
                    par.addItem(text,val)
                par_val=str(data.get('parallel') or '4')
                if par.findData(par_val)<0 and par_val.isdigit() and 1<=int(par_val)<=16:
                    par.addItem(f'{par_val} 路并发',par_val)
                idx=par.findData(par_val)
                par.setCurrentIndex(idx if idx>=0 else 0)
                self.items['parallel']=par;l.addWidget(field('并行连接数',par))
            tick('data_only','仅导入数据，目标必须是已存在的空表')
        if k=='informix':add('server','Informix 服务别名','填写服务别名')
        if k not in VALIDATED:tick('trial','我确认目标是允许试验的隔离库')
        self.options_scroll=self.scrolling_body(group,255 if k=='oceanbase-mysql' else 175)
        if k=='oceanbase-mysql':
            call=label('可同时创建小表和写入大表。大表的普通索引可在写入后创建，唯一索引全程生效。重建表会保留原表。','warning',True)
            form.addWidget(call)
        self.bottom('保存选项')
    def values(self):
        out={}
        for k,w in self.items.items():
            if isinstance(w,QCheckBox):out[k]=w.isChecked()
            elif hasattr(w,'currentData'):out[k]=str(w.currentData())
            else:out[k]=w.text().strip()
        return out


class RestoreForm(QWidget):
    action=Signal(str)
    changed=Signal()
    manageDriver=Signal(str)
    def __init__(self, *, exporting=False):
        super().__init__()
        self.exporting=exporting
        self.freeze=True
        self.job=None;self.job_complete=False
        self.extra={}
        self.locked=False
        self.mode='new'
        self._busy=False
        self._last_key=None
        self._choice_for=self._choice=None
        main=box(self)
        self.area,layout=scroll()
        main.addWidget(self.area,1)
        self.drop=FileDrop()
        self.drop.sample.connect(self.use_sample)
        self.drop.changed.connect(self.file_changed)
        self.drop.analyze.connect(lambda:self.action.emit('plan'))
        layout.addWidget(self.drop)
        self.card,l=frame('card',m=(22,15,22,17),s=13)
        self.card.setSizePolicy(GROW,FIT)
        title=box(h=True,s=9)
        self.connection_bar=title
        self.connection_icon=symbol('db',SEA,21)
        title.addWidget(self.connection_icon)
        title.addWidget(label('源数据库' if exporting else '目标数据库','heading'))
        self.mode_box,segments=frame('segments',True,3,1)
        self.modes=QButtonGroup(self)
        self.manual=button('分项填写','segment')
        self.by_url=button('连接 URL','segment')
        for btn in (self.manual,self.by_url):
            btn.setCheckable(True)
            self.modes.addButton(btn)
            segments.addWidget(btn)
        self.manual.setChecked(True)
        self.by_url.toggled.connect(self.switch_input)
        title.addSpacing(5)
        title.addWidget(self.mode_box)
        title.addStretch()
        self.driver=button('驱动','link','chip',lambda:self.manageDriver.emit(self.key()))
        title.addWidget(self.driver)
        self.probe=button('测试连接','link','link',lambda:self.action.emit('connect'))
        title.addWidget(self.probe)
        l.addLayout(title)
        self.dbtype=combo(searchable=True)
        self.dbtype.setMinimumWidth(209)
        for key in ORDER:
            name=NAMES[key]
            self.dbtype.addItem(name,key)
            pos=self.dbtype.count()-1
            self.dbtype.setItemData(pos,name,Qt.ItemDataRole.ToolTipRole)
            self.dbtype.aliases[pos]=ALIASES.get(key,'')
        self.dbtype.currentIndexChanged.connect(self.engine_changed)
        self.inputs={k:edit(hint) for k,hint in {
              'host':'主机名或 IPv4 地址','port':'端口','database':'目标库名称','schema':'当前模式名',
              'user':'业务账号','password':'仅用于本次连接','ssl_ca':'选择 PEM 格式的 CA 文件'}.items()}
        self.inputs['port'].setMaxLength(5)
        self.inputs['password'].setEchoMode(QLineEdit.EchoMode.Password)
        self.reveal=QAction(icon('eye'), '显示密码',self)
        self.reveal.setCheckable(True);self.reveal.toggled.connect(self.show_secret)
        self.inputs['password'].addAction(self.reveal,QLineEdit.ActionPosition.TrailingPosition)
        self.fields={k:field(title,self.inputs[k]) for k,title in {'host':'主机地址','port':'端口','database':'目标库','user':'用户名',
                        'password':'密码','schema':'模式名'}.items()}
        self.fields['engine']=field('数据库类型',self.dbtype)
        grid=QGridLayout();grid.setContentsMargins(0,0,0,0);grid.setHorizontalSpacing(16);grid.setVerticalSpacing(15)
        self.grid=grid
        for index,factor in enumerate((46,42,18,27)):grid.setColumnStretch(index,factor)
        grid.addWidget(self.fields['engine'],0,0)
        self.address=QWidget()
        self.address_row=box(self.address,h=True,s=16)
        self.address_row.addWidget(self.fields['host'],5)
        self.address_row.addWidget(self.fields['port'],2)
        grid.addWidget(self.address,0,1,1,3)
        self.url=edit()
        self.url.setMaxLength(32767)
        self.url.setClearButtonEnabled(True)
        self.url.setToolTip('只解析地址和支持的参数。请在下方单独填写用户名和密码。')
        self.url_field=field('连接 URL',self.url)
        self.url_field.hide()
        self.url.textChanged.connect(self.url_changed)
        self.url_hint=ElideLabel('','muted')
        self.url_hint.hide()
        self.url_error=''
        grid.addWidget(self.url_field,0,1,1,3)
        grid.addWidget(self.fields['database'],1,0)
        grid.addWidget(self.fields['user'],1,1)
        grid.addWidget(self.fields['password'],1,2,1,2)
        l.addLayout(grid)
        l.addWidget(self.url_hint)
        self.sqlite=QWidget()
        sq=box(self.sqlite,s=6)
        sq.addWidget(label('源 SQLite 文件' if exporting else '目标 SQLite 文件','label'))
        sqbar=box(h=True,s=9)
        self.sqlite_path=edit('选择已有的 SQLite 文件' if exporting else '选择已有文件，或在本机新建一个空库')
        self.sqlite_path.setAccessibleName('源 SQLite 数据库路径' if exporting else '目标 SQLite 数据库路径')
        sqbar.addWidget(self.sqlite_path,1)
        sqbar.addWidget(button('选择文件','soft','folder',self.choose_sqlite))
        if not exporting:sqbar.addWidget(button('新建空库','link','plus',self.create_sqlite))
        sq.addLayout(sqbar);l.addWidget(self.sqlite)
        self.conn=combo()
        self.conn.setAccessibleName('连接保护')
        self.conn.setPlaceholderText('请选择连接保护方式')
        self.conn.currentIndexChanged.connect(self.protection_changed)
        self.security=field('连接保护',self.conn)
        self.security.setMinimumWidth(231)
        self.file_ca=QWidget()
        ca=box(self.file_ca,s=6);ca.addWidget(label('CA 证书','label'))
        carow=box(h=True,s=7)
        carow.addWidget(self.inputs['ssl_ca'],1)
        carow.addWidget(button('选择','soft','folder',self.pick_ca));ca.addLayout(carow)
        self.optional=QWidget();op=box(self.optional,h=True,s=16)
        op.addWidget(self.fields['schema'],1)
        op.addWidget(self.security,1)
        op.addWidget(self.file_ca,1)
        self.network_hint=label('','muted',True)
        self.network_hint.setMinimumWidth(100)
        self.network_hint.setSizePolicy(GROW,FIT)
        op.addWidget(self.network_hint,1)
        l.addWidget(self.optional)
        self.schema_info=label('','muted',True)
        l.addWidget(self.schema_info)
        self.line=rule();l.addWidget(self.line)
        checks=box(h=True,s=8)
        self.remember=checkbox('加密记住本机连接和文件路径')
        self.remember.setToolTip('仅当前系统用户可以读取记录。取消勾选不会删除已有任务记录。')
        checks.addWidget(self.remember)
        checks.addStretch()
        checks.addWidget(symbol('lock','#74888A',15))
        checks.addWidget(label('不保存密码','muted'))
        l.addLayout(checks)
        layout.addWidget(self.card)
        self.bar,opts=frame('card',True,(20,10,16,10),10)
        opts.addWidget(symbol('tune',SEA,19));opts.addWidget(label('还原选项','strong'))
        self.desc=ElideLabel('','muted')
        opts.addWidget(self.desc,1)
        self.opts_btn=button('设置','link','chev',self.advanced)
        self.opts_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        opts.addWidget(self.opts_btn)
        layout.addWidget(self.bar)
        self.note=label('','muted',True);layout.addWidget(self.note);self.note.hide()
        layout.addStretch(1)
        self.transfer=TransferStrip()
        main.addWidget(self.transfer)
        self.footer,f=frame('foot',True,(32,15,32,16),12)
        self.footer.setSizePolicy(GROW,FIT)
        self.dot=symbol('info','#647F80',17)
        self.status=ElideLabel('','muted')
        f.addWidget(self.dot);f.addWidget(self.status,1)
        self.secondary=button('仅预检','alt','scan',lambda:self.action.emit('preflight') if not self.job else self.new_form())
        self.primary=button('预检并还原','main','arrow',self.run)
        self.primary.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.cancel_check=button('取消检查','alt')
        self.cancel_check.hide()
        f.addWidget(self.cancel_check)
        f.addWidget(self.secondary);f.addWidget(self.primary)
        main.addWidget(self.footer)
        for k in ('host','port','database','user','schema'):
            self.inputs[k].textEdited.connect(lambda _,name=k:self.target_changed(name))
        for k in ('host','port'):
            self.inputs[k].textChanged.connect(self.address_changed)
        self.sqlite_path.textEdited.connect(lambda _:self.target_changed('sqlite'))
        self.inputs['password'].textEdited.connect(self.hide_connection)
        self.inputs['ssl_ca'].textEdited.connect(self.hide_connection)
        self.engine_changed()
        self.freeze=False
        self.initial()

    def key(self):
        return self.dbtype.currentData()

    def state(self,text,look='muted',symbol_name='info'):
        flag(self.status,'look',look)
        self.status.display(text)
        self.dot.setPixmap(glyph(symbol_name,SEA if look=='success' else '#8C541F' if look=='warning' else '#627D7B',17))

    def initial(self):
        if self.job:
            self.state('请核对原任务的文件、连接和还原选项。')
        else:self.state('预检不会向目标表写入数据。')
        self.update_options()

    def update_options(self):
        names={'source_db':'源库','keep':'保留表','replace':'重建表','keep_before':'分界表',
               'data_only':'仅数据','local':'内存装载','trial':'隔离试验','server':'服务别名'}
        selected=[v for k,v in names.items() if self.extra.get(k)]
        if self.key()!='sqlite' and self.extra.get('parallel'):
            prefix='并发上限' if self.key()=='oceanbase-mysql' else '并行'
            selected.append(f"{prefix} {self.extra['parallel']} 路")
        self.desc.display('  ·  '.join(selected) if selected else '遇到同名对象时停止，完成后自动复核')

    def show_secret(self,active):
        self.inputs['password'].setEchoMode(QLineEdit.EchoMode.Normal if active else QLineEdit.EchoMode.Password)
        self.reveal.setIcon(icon('hidden' if active else 'eye'))
        self.reveal.setText('隐藏密码' if active else '显示密码')

    def hide_connection(self):
        if not self.freeze:self.initial()

    def use_sample(self):
        self.new_form()
        self.dbtype.setCurrentIndex(self.dbtype.findData('sqlite'))
        self.sqlite_path.clear()
        self.drop.choose(str(runtime.BASE/'assets'/'example.sql'))
        self.state('示例含 2 张表、6 行数据。请点击「新建空库」选择新的目标文件。')

    def switch_input(self,active):
        is_sqlite=self.key()=='sqlite'
        self.address.setVisible(not is_sqlite and not active)
        self.fields['host'].setVisible(not is_sqlite and not active)
        self.fields['port'].setVisible(not is_sqlite and not active)
        self.url_field.setVisible(active)
        self.url_hint.setVisible(active)
        self.inputs['database'].setReadOnly(active)
        self.inputs['schema'].setReadOnly(False)
        self.conn.setEnabled(True)
        self.url_error=''
        if active:
            self.url.setPlaceholderText(example(self.key()))
            self.clear_secret()
            self.url_error='请输入连接 URL，或返回分项填写。'
            flag(self.url_hint,'look','muted')
            self.url_hint.display('输入 URL 后会更新连接。返回分项填写可继续编辑原地址。')
            self.url.setFocus()
        else:
            self.url.setText('')
            self.clear_secret()
            if not self.freeze:self.initial()

    def url_changed(self,text):
        if not self.by_url.isChecked():return
        self.clear_secret()
        self.inputs['schema'].setReadOnly(False)
        self.inputs['database'].setReadOnly(True)
        self.conn.setEnabled(True)
        for field_name in ('host','port','database'):
            self.inputs[field_name].clear()
        self.extra.pop('server',None)
        k=self.key()
        self.inputs['schema'].setText(self.default_schema(k))
        self.url_error='请输入连接 URL。'
        flag(self.url_hint,'look','muted')
        self.url_hint.display('粘贴不含账号与密码的 URL，自动识别主机、端口和数据库。')
        if not text:
            self.sync_protection()
            self.target_changed('url')
            return
        try:
            if has_credentials(text):
                self._choice_for=self._choice=None
                self.url.setText('')
                raise Stop(AUTH_HINT)
            values=parse_url(k,text)
        except Stop as exc:
            self.sync_protection()
            self.target_changed('url')
            self.url_error=str(exc)
            flag(self.url_hint,'look','warning')
            self.url_hint.display(self.url_error)
            return
        self.url_error=''
        for name in ('host','port','database','schema'):
            if name in values:self.inputs[name].setText(values[name])
        self.inputs['database'].setReadOnly(bool(values.get('database')))
        self.inputs['schema'].setReadOnly(bool(values.get('schema')))
        if values.get('server'):self.extra['server']=values['server']
        self.sync_protection('tls' if values.get('tls') else None)
        self.conn.setEnabled(not values.get('tls'))
        self.target_changed('url')
        flag(self.url_hint,'look','success')
        where=values['database'] or '请填写当前模式'
        self.url_hint.display(f"已识别    {values['host']}  ·  {values['port']}  /  {where}")
        self.update_options()

    @staticmethod
    def default_schema(k):
        return {'sqlserver':'dbo','h2':'PUBLIC','postgresql':'public','opengauss':'public'}.get(k,'')

    def clear_secret(self):
        self.reveal.setChecked(False);self.inputs['password'].clear()

    def target_changed(self,field):
        if self.freeze:return
        self.initial()
        if self.drop.entries:self.drop.reset_info()
        if field in ('user','host','port','database','schema'):
            self.clear_secret()
        if field in ('host','port'):self.address_changed()
        for k in ('trial','local','replace','keep','keep_before'):
            self.extra.pop(k,None)
        self.update_options()

    def file_changed(self,_):
        if self.freeze:return
        self.target_changed('backup')
        self.state('可先离线分析，或填写连接后预检。')
    def endpoint(self):
        """Network approval belongs to one server in this form, never to the saved profile."""
        host=self.inputs['host'].text().strip().lower()
        port=self.inputs['port'].text().strip()
        if not host or not port.isascii() or not port.isdecimal() or len(port)>5 or not 0<int(port)<65536:
            return None
        return self.key(),host,int(port)

    def address_changed(self):
        if not self.freeze and not self.by_url.isChecked():
            self.sync_protection()

    def sync_protection(self,forced=None):
        endpoint=self.endpoint()
        local=self.inputs['host'].text().strip() in ('','localhost','127.0.0.1')
        mode=forced
        if not mode and endpoint and endpoint==self._choice_for:
            mode=self._choice
        if not mode and local:mode='loopback'
        self.conn.hidden_values=set() if local else {'loopback'}
        # Do not interpret an address (including an RFC1918 one) as proof of trust.
        index=self.conn.findData(mode) if mode else -1
        old=self.conn.blockSignals(True)
        self.conn.setCurrentIndex(index)
        self.conn.blockSignals(old)
        if forced:
            self._choice_for,self._choice=endpoint,mode
        self.protection_changed(remember=False)

    def protection_changed(self,*_,remember=True):
        mode=self.conn.currentData()
        if remember and not self.freeze:
            self._choice_for,self._choice=self.endpoint(),mode
        self.file_ca.setVisible(mode=='ca' and self.key()=='oceanbase-mysql')
        self.network_hint.setVisible(mode!='ca' and PROFILES[self.key()].family=='mysql')
        hint={'loopback':'仅限 localhost 或 127.0.0.1。远程连接请核对保护方式。',
              'tls':'使用证书校验目标主机身份。','private':'仅对当前主机和端口生效，专网选项不会加密传输。',
              'ca':'选择用于验证服务器的 CA 证书。'}.get(mode,'远程地址需要选择保护方式。更换主机或端口后，请重新核对。')
        self.network_hint.setText(hint)
        self.conn.setToolTip(hint)
        if remember and not self.freeze:self.hide_connection()
    def pick_ca(self):
        p,_=QFileDialog.getOpenFileName(self,'选择 CA 证书','','CA 证书 (*.pem *.crt *.cer);;所有文件 (*)')
        if p:self.inputs['ssl_ca'].setText(p);self.hide_connection()
    def choose_sqlite(self):
        p,_=QFileDialog.getOpenFileName(self,'选择 SQLite 文件','','SQLite (*.db *.sqlite *.sqlite3);;所有文件 (*)')
        if p:self.sqlite_path.setText(p);self.target_changed('sqlite')
    def create_sqlite(self):
        p,_=QFileDialog.getSaveFileName(self,'新建空 SQLite 文件，不覆盖已有文件','restore.db','SQLite (*.db *.sqlite *.sqlite3)')
        if not p:return
        try:
            import sqlite3,contextlib
            path=Path(p)
            if path.suffix.lower() not in ('.db','.sqlite','.sqlite3'):raise ValueError()
            with path.open('xb'):pass
            with contextlib.closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA user_version = 0")
            self.sqlite_path.setText(str(path.resolve()))
            self.target_changed('sqlite')
        except Exception:notice(self,'未能创建空库','请选择可以写入的新文件名。现有文件不会被覆盖。',True)

    def engine_changed(self):
        k=self.key()
        if not k:return
        self._choice_for=self._choice=None
        sql=k=='sqlite';p=PROFILES[k]
        self.manual.setChecked(True)
        self.mode_box.setVisible(not sql)
        self.address.setVisible(not sql)
        self.driver.setVisible(not sql and k!='oceanbase-mysql')
        self.clear_secret();self.extra={}
        self.inputs['ssl_ca'].clear()
        self.inputs['port'].setText(str(p.port or ''))
        for name in ('host','port','database','user','password'):
            self.fields[name].setVisible(not sql)
        self.sqlite.setVisible(sql)
        self.optional.setVisible(not sql)
        if k!=self._last_key:
            for f in ('host','database','user'):self.inputs[f].clear()
        self._last_key=k
        self.fields['schema'].setVisible(not sql and p.family!='mysql')
        self.inputs['schema'].setText(self.default_schema(k))
        self.fields['database'].caption.setText('服务名' if k=='oracle' else '当前模式' if k in ('dm','oceanbase-oracle') else ('源库' if self.exporting else '目标库'))
        self.inputs['database'].setPlaceholderText('数据库服务名' if k=='oracle' else '与当前模式相同' if k in ('dm','oceanbase-oracle') else ('源库名称' if self.exporting else '目标库名称'))
        self.inputs['user'].setPlaceholderText('用户@业务租户' if k.startswith('oceanbase') else '业务账号')
        self.dbtype.setToolTip(NAMES[k]+'  ·  点击后可输入名称、缩写搜索。')
        self.conn.blockSignals(True)
        self.conn.clear()
        self.conn.addItem('仅本机回环连接','loopback')
        if k=='oceanbase-mysql':self.conn.addItem('TLS · 选择 CA 证书','ca')
        if k in TLS_ENGINES:self.conn.addItem('TLS · 验证证书和主机名','tls')
        self.conn.addItem('已核实受信专网或安全隧道','private')
        self.conn.blockSignals(False)
        self.sync_protection()
        msg={'h2':'连接已有的 H2 TCP 服务，填写数据库名称，默认模式为 PUBLIC。',
             'derby':'连接已有的 Derby 网络服务。模式名通常为大写，请以实际登录模式为准。',
             'dm':'目标库和模式名均填写业务用户实际的当前模式，注意大小写。',
             'informix':'请在还原选项中填写 Informix 服务别名。',
             'sqlite':'建议新建空库。现有 SQLite 文件内的同名表不会被覆盖。'}.get(k,'')
        if self.exporting:
            if k in ('informix','sqlite'):msg=''
            if k=='dm':msg='源库和模式名均填写业务用户实际的当前模式，注意大小写。'
        elif k not in VALIDATED:msg=(msg+'  ' if msg else '')+'此类型仅限隔离库，写入前请在还原选项中确认。'
        self.schema_info.setText(msg);self.schema_info.setVisible(bool(msg))
        self.drop.reset_info()
        if not self.freeze:self.initial()
    def advanced(self):
        d=Advanced(self,self.key(),self.extra)
        if d.exec()==QDialog.DialogCode.Accepted:
            self.extra=d.values();self.initial();self.drop.reset_info()

    def values(self):
        k=self.key()
        v={'engine':k,'backup':self.drop.path,'remember':self.remember.isChecked()}
        if k=='sqlite':v['database']=self.sqlite_path.text().strip()
        else:
            for name in ('host','port','database','user'):v[name]=self.inputs[name].text().strip()
            if PROFILES[k].family!='mysql':v['schema']=self.inputs['schema'].text().strip()
            mode=self.conn.currentData()
            if mode=='ca':v['ssl_ca']=self.inputs['ssl_ca'].text().strip()
            elif mode=='tls':v['tls']=True
            elif mode=='private' and self._choice_for and self.endpoint()==self._choice_for:
                v['trusted_network']=True
        for key in OPTS:
            if self.extra.get(key) and key!='ssl_ca':v[key]=self.extra[key]
        if self.job:v['job']=self.job
        return v

    def run(self):
        if self.job:self.action.emit('verify' if self.job_complete else 'resume')
        else:self.action.emit('restore')

    def new_form(self):
        self.load({})
        self.changed.emit()

    def load(self,v,job=None,complete=False,*,keep_protection=False):
        previous=(self._choice_for,self._choice) if keep_protection else (None,None)
        self.freeze=True
        self.job=job;self.job_complete=bool(complete)
        k=v.get('engine',ORDER[0])
        if k not in ORDER:k=ORDER[0]
        self.dbtype.setCurrentIndex(self.dbtype.findData(k))
        self.engine_changed()
        self.drop.set_file(v.get('backup',''),False)
        self.sqlite_path.setText(v.get('database','') if k=='sqlite' else '')
        for name in ('host','port','user','database','schema','ssl_ca'):
            if name in v:self.inputs[name].setText(v[name])
            elif name not in ('port','schema'):self.inputs[name].clear()
        self.clear_secret()
        self.remember.setChecked(bool(v.get('remember')))
        self.extra={key:v[key] for key in OPTS if key in v and key not in ('local','trial','ssl_ca')}
        self._choice_for,self._choice=previous
        self.sync_protection('tls' if v.get('tls') else 'ca' if v.get('ssl_ca') else None)
        self.secondary.setText('新建任务' if job else '仅预检')
        self.secondary.setIcon(icon('plus' if job else 'scan',SEA,16))
        self.primary.setText(('复核任务' if complete else '断点续跑') if job else '预检并还原')
        self.dbtype.setEnabled(not job)
        self.note.setVisible(bool(job))
        if job:
            self.note.setText('已载入任务 '+job[:8]+'。请使用原备份和目标，重新确认网络及临时授权。'+
               ('上次没有记住参数，请重新填写。' if not v.get('remember') else ''))
        self.freeze=False
        self.initial()
        self.area.verticalScrollBar().setValue(0)

    def checking(self,action):
        self.transfer.start('connect' if action=='connect' else 'identify')
        if action in ('plan','preflight'):
            self.drop.reset_info()
            self.secondary.hide()
            self.primary.hide()
            self.cancel_check.setEnabled(True)
            self.cancel_check.show()

    def busy(self,active):
        if not active:
            self.transfer.finish()
            self.cancel_check.hide()
            if not self.exporting:
                self.secondary.show()
                self.primary.show()
        self._busy=active
        self.card.setEnabled(not active)
        self.drop.setEnabled(not active)
        self.bar.setEnabled(not active)
        self.primary.setEnabled(not active);self.secondary.setEnabled(not active)


class Confirmation(Dialog):
    def __init__(self,parent,v,event,action,entries=()):
        super().__init__(parent,'核对还原范围',595)
        layout=self.layout_box
        row=box(h=True,s=9);row.addWidget(symbol('shield',SEA,24))
        row.addWidget(label('确认写入目标库' if action=='restore' else '确认从断点续跑','heading'),1)
        if entries:
            show=button('表清单','link','table',lambda:show_review(self,entries,event.get('tables',0)))
            row.addWidget(show)
        layout.addLayout(row)
        target=v['database'] if v['engine']=='sqlite' else v['host']+'  /  '+str(v['port'])+'  /  '+v['database']
        card,l=frame('quiet',m=16,s=11)
        def pair(title,value):
            p=box(h=True,s=14)
            h=label(title,'muted');h.setFixedWidth(75);p.addWidget(h,0,TOP)
            val=label(value,'strong',True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            val.setToolTip(value)
            val.setMaximumWidth(421)
            p.addWidget(val,1);l.addLayout(p)
        pair('备份文件',v['backup'])
        pair('目标类型',NAMES[v['engine']])
        pair('写入位置',target)
        if v.get('user'):pair('业务用户',v['user']+('    ·    '+v['schema'] if v.get('schema') else ''))
        if 'tables' in event:pair('备份规模',f"{event['tables']:,} 张表    ·    {event.get('rows',0):,} 行")
        if event.get('skipped_drops'):pair('保护策略',f"已忽略 {event['skipped_drops']} 条 DROP 指令")
        pair('SQL 摘要',event.get('sha256','')[:24]+'…')
        if v.get('keep'):pair('保留表',v['keep'])
        if v.get('keep_before'):pair('分界表',v['keep_before']+' 之前的表将保留')
        if v.get('replace'):pair('重建表',v['replace']+'  ·  保留原表')
        if v.get('data_only'):pair('表策略','仅向已建的空表导入数据')
        if v.get('trial'):pair('环境','授权的隔离试验库')
        if v.get('parallel'):
            pair('并发上限' if v['engine']=='oceanbase-mysql' else '并行连接',f"{v['parallel']} 路")
        if v.get('local'):pair('装载','允许大表使用内存批量装载')
        self.details_scroll=self.scrolling_body(card,265,355)
        text='写入完成后自动复核。请确认来源可信、空间充足，且已停止其他写入。'
        if action=='resume':text='将重新核对原目标、备份摘要和断点。请先确认没有其他写入。'
        if v.get('trusted_network'):text+=' 已选择受信网络，客户端不额外保证传输加密。'
        u=str(v.get('user') or '').strip().lower()
        if '@sys' in u or u in ('sys','system','sysdba','sysadmin'):
            text+=' 当前使用系统/管理账号连接，请务必再次核对目标业务库。'
        layout.addWidget(label(text,'body',True))
        check=checkbox('我已核对目标和范围，允许写入')
        layout.addWidget(check)
        yes=self.bottom('确认还原' if action=='restore' else '确认续跑','取消')
        yes.setEnabled(False)
        check.toggled.connect(yes.setEnabled)
        self.consent=check;self.yes=yes
