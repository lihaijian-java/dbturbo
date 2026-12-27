"""Local task history, clear compatibility labels and a live restore view."""
from pathlib import Path
import time
from datetime import datetime,timedelta
from PySide6.QtCore import Qt,QTimer,Signal,QSize,QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget,QFrame,QLabel,QProgressBar,QTableWidget,QTableWidgetItem,QTextBrowser,
                              QAbstractItemView,QHeaderView,QSizePolicy,QHBoxLayout)
import runtime
from form import NAMES
from art import SEA,SECOND,icon,glyph
from ui_parts import (TOP,LEFT,CENTER,RIGHT,VC,HAND,GROW,FIT,frame,box,scroll,field,edit,combo,rule,Dialog,
                      label,button,symbol,ElideLabel,flag,notice,duration,size_text)
from engine_bridge import jobs


class History(QWidget):
    chosen=Signal(object)
    create=Signal()
    def __init__(self):
        super().__init__()
        l=box(self)
        self.area,self.body=scroll()
        l.addWidget(self.area)
    def refresh(self):
        while self.body.count():
            a=self.body.takeAt(0)
            if a.widget():a.widget().deleteLater()
        try:entries=jobs()
        except Exception:
            entries=None
        if not entries:
            card,l=frame('card',m=(25,55,25,55),s=14)
            l.setAlignment(CENTER)
            l.addWidget(symbol('past',SEA,44),0,CENTER)
            l.addWidget(label('暂无还原任务' if entries==[] else '无法读取历史任务','heading'),0,CENTER)
            l.addWidget(label('开始写入后会在本机创建断点，预检和取消不会生成任务。' if entries==[]
                 else '请检查本机账户和加密存储权限。','muted',True),0,CENTER)
            l.addSpacing(5)
            l.addWidget(button('新建还原','main','plus',self.create.emit),0,CENTER)
            self.body.addWidget(card)
        else:
            self.body.addWidget(label(f'共 {len(entries)} 个本机任务    ·    续跑和复核需要原备份文件','muted'))
            for item in entries:
                card,l=frame('card',m=(20,17,20,16),s=11)
                card.setSizePolicy(GROW,FIT)
                v=item['config'];status=item['phase']
                summary={'verified':('已复核','badge'),'paused':('已暂停','amber'),
                    'locked':('不可读取','grey'),'failed':('需检查','amber'),
                    'interrupted':('待续跑','amber'),'ready':('待复核','grey')}
                title,look=summary.get(status,('待检查','grey'))
                row=box(h=True,s=10)
                row.addWidget(symbol('db',SEA,20))
                row.addWidget(label(NAMES.get(item['kind'],'加密记录'),'heading'))
                row.addWidget(label(title,look))
                row.addStretch()
                row.addWidget(label(datetime.fromtimestamp(item['stamp']).strftime('%Y-%m-%d  %H:%M'),'muted'))
                l.addLayout(row)
                info=box(h=True,s=12)
                desc=box(s=6)
                backup=Path(v.get('backup','')).name
                desc.addWidget(ElideLabel((backup+'    →    '+v.get('database','')) if backup else '连接与文件信息未保存','body'))
                desc.addWidget(label(f"{item['tables']:,} 个对象    ·    {item['rows']:,} 行    ·    {item['id'][:8]}",'muted'))
                info.addLayout(desc,1)
                if status!='locked':
                    open_btn=button('复核任务' if item['complete'] else '继续任务','alt','refresh' if item['complete'] else 'play')
                    open_btn.clicked.connect(lambda _,it=item:self.chosen.emit(it))
                    info.addWidget(open_btn)
                l.addLayout(info)
                self.body.addWidget(card)
        self.body.addStretch()


class Live(QWidget):
    leaving=Signal()
    pause=Signal()
    records=Signal()
    def __init__(self):
        super().__init__()
        root=box(self)
        area,l=scroll();root.addWidget(area,1)
        lead,body=frame('card',m=(24,22,24,23),s=18)
        head=box(h=True,s=12)
        self.sign=symbol('activity',SEA,25)
        self.headline=label('准备任务','heading')
        self.elapsed=label('00:00','mono')
        head.addWidget(self.sign);head.addWidget(self.headline,1);head.addWidget(self.elapsed)
        body.addLayout(head)
        self.source=ElideLabel('','body')
        body.addWidget(self.source)
        self.pbar=QProgressBar();self.pbar.setTextVisible(False)
        body.addWidget(self.pbar)
        self.detail=label('','muted',True)
        body.addWidget(self.detail)
        body.addWidget(rule())
        metrics=box(h=True,s=14)
        self.metrics=[]
        for name in ('已完成对象','本轮处理行数','近期写入速度','预计写完'):
            m=box(s=6)
            q=label('—','value');self.metrics.append(q)
            m.addWidget(label(name,'muted'));m.addWidget(q)
            metrics.addLayout(m,1)
        body.addLayout(metrics)
        l.addWidget(lead)
        self.flow=[]
        flowcard,flow=frame('card',m=(24,20,24,22),s=14)
        flow.addWidget(label('执行步骤','heading'))
        for i,name in enumerate(('检查 SQL 与目标环境','核对写入范围','还原与检查点','独立复核')):
            h=box(h=True,s=10)
            badge=symbol('timer','#90A2A4',18);text=label(name,'body');status=label('等待','muted')
            h.addWidget(badge);h.addWidget(text,1);h.addWidget(status)
            self.flow.append((badge,text,status))
            flow.addLayout(h)
        l.addWidget(flowcard)
        self.reason=label('','body',True);self.reason.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l.addWidget(self.reason)
        l.addStretch()
        foot,f=frame('foot',True,(32,15,32,15),10)
        f.addWidget(label('写入时间不包括后续索引和复核。','muted'),1)
        self.history=button('任务记录','alt','past',self.records.emit)
        self.stop=button('安全暂停','alt','pause',self.request_pause)
        self.back=button('返回工作区','main',slot=self.leaving.emit)
        for btn in (self.history,self.stop,self.back):f.addWidget(btn)
        root.addWidget(foot)
        self.clock=QTimer(self);self.clock.setInterval(500);self.clock.timeout.connect(self.tick)
    def tick(self):self.elapsed.setText(duration(time.monotonic()-self.start_time))
    def start(self,action,v):
        self.action=action;self.ocean=v['engine']=='oceanbase-mysql';self.state={};self.index=0;self.pausing=False
        self.start_time=time.monotonic();self.clock.start();self.tick()
        self.source.display(NAMES[v['engine']]+'     /     '+Path(v['backup']).name+'     →     '+v['database'])
        self.reason.clear()
        self.stop.hide();self.stop.setText('安全暂停');self.stop.setEnabled(True)
        self.history.hide();self.back.hide()
        self.pbar.setRange(0,0)
        for m in self.metrics:m.setText('—')
        self.update_event({'phase':'verify' if action=='verify' else 'planning'})
    def request_pause(self):
        self.pausing=True
        self.stop.setEnabled(False);self.stop.setText('正在等待断点')
        self.detail.setText('已请求暂停。将在下一个可恢复的提交边界停下，请保持窗口打开。')
        self.pause.emit()
    def update_event(self,msg):
        phase=msg.get('phase','')
        self.state.update(msg)
        state=self.state
        mapping={'planning':(0,'正在分析备份'),'preflight':(0,'正在预检目标库'),'confirm':(1,'等待本机确认'),
                 'restore':(2,'正在还原'),'resume':(2,'正在续跑'),'verify':(3,'正在独立复核'),
                 'verified':(4,'复核通过'),'cancelled':(1,'已取消，未写入'),'paused':(2,'已安全暂停')}
        ended=phase in ('verified','cancelled','paused','error','failed')
        if phase in mapping:self.index,title=mapping[phase]
        else:title='操作未完成'
        idx=self.index
        self.headline.setText(title)
        self.sign.setPixmap(glyph('ok' if phase=='verified' else 'error' if ended else 'activity',
                          '#AE552D' if ended and phase!='verified' else SEA,25))
        if phase in ('restore','resume') and not ended:self.stop.show()
        else:self.stop.hide()
        for i,(badge,word,status) in enumerate(self.flow):
            skip=(self.action=='verify' and i<3)
            done=i<idx and not skip
            current=i==idx
            if skip:note='本次跳过'
            elif done:note='已完成'
            elif not current:note='等待' if not ended else '未执行'
            elif phase=='paused':note='已暂停'
            elif phase=='cancelled':note='已取消'
            elif ended:note='已停止'
            elif phase=='confirm':note='待确认'
            else:note='进行中'
            status.setText(note)
            flag(status,'look','success' if done or (current and not ended) else 'muted')
            badge.setPixmap(glyph('ok' if done else ('error' if ended else 'activity') if current else 'timer',
                                SEA if done else ('#B96232' if ended else SEA) if current else '#90A2A4',18))
        rows=state.get('rows');total=state.get('tables')
        count=state.get('attempted_rows',state.get('written'))
        completed=state.get('objects')
        if phase=='verified':completed=total
        if completed is not None or total is not None:
            self.metrics[0].setText(f"{completed or 0:,} / {total:,}" if total is not None else f'{completed:,}')
        if count is not None:self.metrics[1].setText(f'{count:,}')
        speed=msg.get('rows_per_second')
        self.metrics[2].setText(f'{int(speed):,} /s' if speed and speed>=1 else '—')
        eta=msg.get('data_only_eta_seconds')
        if eta and eta<30*86400:
            target_dt=datetime.now()+timedelta(seconds=eta)
            stamp=target_dt.strftime('%H:%M' if target_dt.date()==datetime.now().date() else '%m-%d %H:%M')
        elif phase in ('restore','resume') and not ended:
            stamp='计算中'
        else:
            stamp='—'
        self.metrics[3].setText(stamp)
        desc='读取备份并检查对象，期间不会写入目标表。'
        if phase=='verify':desc='正在核查已完成表结构、行数和任务记录。'
        if phase in ('restore','resume','confirm'):
            desc='任务已预检，正在等待确认。' if phase=='confirm' else '正在并发建表与写入数据。'
            if rows is not None:desc+=f'   备份共 {rows:,} 行。'
            wrows=state.get('write_rows') or 0
            if wrows>0 and count is not None:
                row_ratio=min(1.0,count/wrows)
                if total and completed is not None and total>10:
                    obj_ratio=min(1.0,completed/total)
                    ratio=0.25*obj_ratio+0.75*row_ratio
                else:
                    ratio=row_ratio
                self.pbar.setRange(0,100);self.pbar.setValue(min(98,int(98*ratio)))
            elif total and completed is not None and phase in ('restore','resume'):
                self.pbar.setRange(0,100);self.pbar.setValue(min(98,int(98*completed/max(1,total))))
        if phase=='verify':self.pbar.setRange(0,0)
        if ended:
            self.clock.stop();self.tick()
            self.back.show();self.history.setVisible(phase!='cancelled')
            self.pbar.setRange(0,100)
            if phase=='verified':
                self.pbar.setValue(100)
                desc='本次还原检查已通过。请继续核对关键业务指标。'
                if rows is not None:desc+=f'   备份共 {rows:,} 行。'
                self.reason.setText('若指定了 OceanBase 重建表，原表会以 prior 备份表保留。请在业务验收后单独安排清理。'
                                    if self.ocean else '断点已保留在本机，可从任务记录重新复核。')
            else:
                if phase=='cancelled':self.pbar.setValue(0)
                desc={'cancelled':'本次未提交写入请求。','paused':'已保存断点，请从任务记录继续。'}.get(
                    phase,'请保留现场。若已经开始写入，请先检查任务记录，不要重复导入。')
                self.reason.setText(msg.get('reason',''))
        if not self.pausing or ended:self.detail.setText(desc)


class Help(QWidget):
    def __init__(self):
        super().__init__()
        root=box(self)
        area,l=scroll();root.addWidget(area)
        cards=[
          ('upload','快速导出','用只读账号连接源库，点「选择表」可搜索并勾选普通表。导出前请暂停写入。仅生成基础结构和数据，不含存储过程、权限、触发器和完整的约束定义。压缩文件未加密。导出完成后可转到还原并重新选择目标。'),
          ('file','选择可信备份','支持单库 UTF-8 SQL、Gzip 与单脚本 ZIP。压缩包会在本机临时展开。Oracle Data Pump 的 DMP 使用 impdp，SQL Server 的 BAK 使用 SSMS，PostgreSQL 专用归档使用 pg_restore。'),
          ('shield','保护业务数据','仅使用必要权限的业务账号。口令通过本机匿名管道交给当次工作进程，不写入连接记录。勾选受信专网不会自动加密连接。远程访问应核验证书或使用可信隧道。开始前核对磁盘、事务日志、账号权限、目标写入和回退方案。'),
          ('tune','接管已有还原','先确认之前的写入已停止。用“还原选项”精确指定已完成的保留表或分界表。只有 OceanBase MySQL 支持重建指定同名表。旧表和暂存表会占用额外空间。预检通过仅表示已完成检查，实际写入仍需足够权限与资源。'),
          ('past','暂停、续跑和复核','安全暂停会等到已记录的提交边界。通过任务记录重新选择原任务。保持文件、数据库、模式、用户和表策略一致。遇到提交状态不明确、结构或数据变化，程序会停止，请先核对现场。切勿手动修改断点。'),
          ('chip','管理驱动','驱动中心可获取推荐版本，或选择可信的本地 JAR 和依赖。驱动能读取连接信息，请核对厂商与文件摘要。自检不连接数据库。')]
        for sym,title,desc in cards:
            card,b=frame('card',m=(20,16,20,18),s=9)
            line=box(h=True,s=9);line.addWidget(symbol(sym,SEA,18));line.addWidget(label(title,'strong'),1)
            b.addLayout(line)
            copy=label(desc,'body',True);copy.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            b.addWidget(copy)
            l.addWidget(card)
        about,a=frame('quiet',m=(12,4,12,10),s=8)
        a.addWidget(label(f'{runtime.WINDOW_TITLE}   {runtime.app_version()}     ·     Python 3.11   /   OpenJDK 21   /   Qt 6','muted',True))
        btns=box(h=True,s=8)
        btns.addWidget(button('使用说明','link','file',lambda:self.open('使用说明.md')))
        btns.addWidget(button('查看第三方组件说明','link','file',lambda:self.open('THIRD_PARTY.md')))
        btns.addWidget(button('打开本机任务目录','link','folder',lambda:self.open('profiles')))
        btns.addWidget(button('获取新版','link','refresh',lambda:QDesktopServices.openUrl(
            QUrl(runtime.LATEST_RELEASE))))
        btns.addStretch()
        a.addLayout(btns);l.addWidget(about)
        l.addStretch()
    def reader(self,name):
        files={'使用说明.md':'使用说明','THIRD_PARTY.md':'第三方组件说明',
               'LGPL-3.0.txt':'LGPL 3.0','GPL-3.0.txt':'GPL 3.0','Go-LICENSE.txt':'Go 许可'}
        if name not in files:raise ValueError('Unknown document')
        d=Dialog(self,files[name],720)
        d.resize(min(900,max(600,self.window().width()-70)),min(715,d.limit))
        area=QTextBrowser(d)
        area.setOpenLinks(False)
        area.setOpenExternalLinks(False)
        area.setStyleSheet('QTextBrowser {padding: 11px; border:1px solid #DBE5E5; border-radius:8px; background:white;color:#213C44;}')
        doc=(runtime.BASE/name).read_text(encoding="utf-8")
        if name.endswith('.md'):area.setMarkdown(doc)
        else:area.setPlainText(doc)
        def link(url):
            dest=url.toString()
            if dest in files:self.open(dest)
            elif url.scheme()=='https' and url.host():QDesktopServices.openUrl(url)
        area.anchorClicked.connect(link)
        d.layout_box.addWidget(area,1)
        d.bottom('关闭',None)
        return d
    def open(self,name):
        p=runtime.private_home()/'profiles'/runtime.ALIAS if name=='profiles' else runtime.BASE/name
        if not p.exists():return notice(self,'暂无内容','还没有创建本机任务记录。')
        if name!='profiles':
            d=self.reader(name)
            d.exec();d.deleteLater()
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))):
            notice(self,'请在本机打开',str(p))
