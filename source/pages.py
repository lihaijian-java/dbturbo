"""Local task history, clear compatibility labels and a live restore view."""
from collections import deque
from pathlib import Path
import time
from datetime import datetime,timedelta
from PySide6.QtCore import Qt,QTimer,Signal,QSize,QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget,QFrame,QLabel,QProgressBar,QTableWidget,QTableWidgetItem,QTextBrowser,
                              QAbstractItemView,QHeaderView,QSizePolicy,QHBoxLayout,QCheckBox)
import runtime
from form import NAMES
from art import SEA,SECOND,icon,glyph
from ui_parts import (TOP,LEFT,CENTER,RIGHT,VC,HAND,GROW,FIT,frame,box,scroll,field,edit,combo,rule,Dialog,
                      label,button,symbol,ElideLabel,flag,notice,duration,size_text)
from engine_bridge import jobs
from transfer_ui import describe_stage, ratio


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
        def make_bar(name):
            line=QWidget()
            row=box(line,h=True,s=12)
            title=label(name,'muted')
            bar=QProgressBar();bar.setTextVisible(False)
            fraction=label('','mono')
            fraction.setAlignment(RIGHT|VC)
            fraction.setMinimumWidth(fraction.fontMetrics().horizontalAdvance('100.0%')+4)
            row.addWidget(title);row.addWidget(bar,1);row.addWidget(fraction)
            return line,title,bar,fraction
        line,self.progress_title,self.pbar,self.fraction=make_bar('任务进度')
        self.table_line,_,self.table_bar,self.table_fraction=make_bar('表进度')
        bars=box(s=9)
        bars.addWidget(line);bars.addWidget(self.table_line)
        body.addLayout(bars)
        self.detail=label('','muted',True)
        body.addWidget(self.detail)
        self.readouts=QWidget()
        readouts=box(self.readouts,s=13)
        readouts.addWidget(rule())
        metrics=box(h=True,s=14)
        self.metrics=[];self.captions=[]
        for name in ('已处理表','本轮处理行数','近期写入速度','预计写完数据'):
            m=box(s=6)
            q=label('—','value');self.metrics.append(q)
            self.captions.append(label(name,'muted'))
            m.addWidget(self.captions[-1]);m.addWidget(q)
            metrics.addLayout(m,1)
        readouts.addLayout(metrics)
        body.addWidget(self.readouts)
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
        self.note=label('','muted',True)
        f.addWidget(self.note,1)
        self.history=button('任务记录','alt','past',self.records.emit)
        self.cancel_check=button('取消预检','alt')
        self.cancel_check.hide()
        f.addWidget(self.cancel_check)
        self.stop=button('安全暂停','alt','pause',self.request_pause)
        self.back=button('返回工作区','main',slot=self.leaving.emit)
        for btn in (self.history,self.stop,self.back):f.addWidget(btn)
        root.addWidget(foot)
        self.clock=QTimer(self);self.clock.setInterval(500);self.clock.timeout.connect(self.tick)
    def tick(self):
        now=time.monotonic()
        self.elapsed.setText(duration(now-self.start_time))
        if self.verifying_since is not None:
            self.metrics[3].setText(duration(now-self.verifying_since))
        if getattr(self,'table_mode',False) and not self.tables_moving(now):
            self.metrics[2].setText('—')
        if getattr(self,'watch_writes',False) and now-self.last_write>=20:
            if self.tables_moving(now):
                if not self.table_mode:
                    self.table_mode=True
                    self.show_table_rate(now)
            else:
                self.metrics[2].setText('—')
            self.captions[3].setText('处理状态')
            self.metrics[3].setText('处理剩余表' if self.tables_moving(now) else '等待回执')
            if not self.pausing:
                self.detail.setText(self.waiting_text(now))

    @staticmethod
    def measured(seconds):
        if seconds is None:return '—'
        if seconds<0.01:return '<0.01 秒'
        if seconds<60:return f'{seconds:.2f} 秒'
        return duration(round(seconds))

    set_ratio=staticmethod(ratio)

    def tables_moving(self,now):
        return self.last_table is not None and now-self.last_table<20

    def show_table_rate(self,now):
        # After the large table is finished, a preceding burst in rows/s can
        # be several orders of magnitude above the current rate. Count only
        # tables completed during this run and do not infer an ETA from them.
        self.captions[2].setText('近期表处理速度')
        q=self.table_samples
        while q and now-q[0][0]>30:
            q.popleft()
        if not self.tables_moving(now) or not q or now-q[0][0]<3:
            self.metrics[2].setText('—')
            return
        count=self.prev_tables-q[0][1]
        rate=count/(now-q[0][0])
        value=f'{rate:,.1f}' if rate>=.1 else '<0.1'
        self.metrics[2].setText(value+' 表/s' if count>0 else '—')

    def budget_text(self):
        cap=self.state.get('writer_limit')
        pct=self.state.get('memstore_pct')
        if not self.ocean or not cap:
            return ''
        memory=f'，MemStore 采样 {pct}%' if pct is not None else ''
        return f'   写入并发上限 {cap}{memory}。'

    def waiting_text(self,now):
        if self.tables_moving(now):
            return '表处理仍在推进，等待下一批数据后再估算写入时间。'+self.budget_text()
        elapsed=duration(now-self.last_write)
        since=f'距上批数据处理已过 {elapsed}' if self.prev_count else f'已等待首批数据 {elapsed}'
        return since+'，收到新进度后继续估算。'+self.budget_text()
    def start(self,action,v):
        self.action=action;self.ocean=v['engine']=='oceanbase-mysql';self.state={};self.index=0;self.pausing=False
        self.has_write_goal=False;self.prev_count=0;self.watch_writes=False;self.last_write=time.monotonic()
        self.prev_tables=self.last_table=None
        self.table_samples=deque(maxlen=35)
        self.table_mode=False
        self.table_tail=False
        self.verifying_since=None
        self.note.setText('预检期间不会写入目标表。确认写入范围后才会开始还原。' if action=='restore'
                          else '确认后将核对备份、断点和目标状态。')
        for i,s in enumerate(('本轮处理行数','近期写入速度','预计写完数据'),1):
            self.captions[i].setText(s)
        self.start_time=self.last_write;self.clock.start();self.tick()
        self.source.display(NAMES[v['engine']]+'     /     '+Path(v['backup']).name+'     →     '+v['database'])
        self.reason.clear()
        self.stop.hide();self.stop.setText('安全暂停');self.stop.setEnabled(True)
        self.cancel_check.setEnabled(True)
        self.checking=False
        self.history.hide();self.back.hide()
        self.progress_title.setText('任务进度')
        self.table_line.hide()
        self.fraction.clear();self.fraction.setToolTip('')
        self.pbar.setAccessibleDescription('')
        self.pbar.setToolTip('')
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
        if msg.get('activity'):
            self.checking=True
            title,info,current,total=describe_stage(msg)
            self.headline.setText(title)
            self.progress_title.setText('阶段进度')
            self.table_line.hide()
            self.set_ratio(self.pbar,self.fraction,current,total,info)
            if not self.pausing:
                self.detail.setText(info)
            return
        if self.checking and phase not in ('failed','error','paused'):
            self.fraction.clear()
            self.pbar.setToolTip('')
            self.pbar.setRange(0,0)
            self.progress_title.setText('任务进度')
            self.checking=False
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
        self.cancel_check.setVisible(phase in ('preflight','planning') and self.action in ('restore','resume'))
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
        verifying=phase in ('verify','verified')
        self.captions[0].setText('已复核表' if verifying else '已处理表')
        completed=state.get('checked_tables',0) if verifying else state.get('objects')
        if phase=='verified':completed=total
        if completed is not None or total is not None:
            self.metrics[0].setText(f"{completed or 0:,} / {total:,}" if total is not None else f'{completed:,}')
        if count is not None:self.metrics[1].setText(f'{count:,}')
        active=phase in ('restore','resume')
        self.readouts.setVisible(active or verifying or phase=='paused' or (ended and count is not None))
        if active:
            self.note.setText('累计行数包含保留表和断点。估时仅含行写入，建表、索引和复核另计。')
        elif phase=='cancelled':
            self.note.setText('可以返回工作区重新选择文件或目标库。')
        elif phase in ('failed','error'):
            self.note.setText('请先核对失败原因和目标库状态。')
        wrows=state.get('write_rows')
        indexing=active and msg.get('index_active',0)
        written=active and wrows is not None and count is not None and count>=wrows
        now=time.monotonic()
        if active and completed is not None and wrows is not None:
            if self.prev_tables is not None and completed>self.prev_tables:
                self.last_table=now
            self.prev_tables=completed
            if not self.table_samples or now-self.table_samples[-1][0]>=1:
                self.table_samples.append((now,completed))
        remaining=max(0,(total or 0)-(completed or 0))
        # The last few rows can belong to thousands of small tables. Never
        # extrapolate the previous large-table burst through a DDL-heavy tail.
        main_goal=state.get('main_write_rows')
        in_main=bool(active and main_goal and (count or 0)<main_goal)
        if (active and total and count is not None and wrows and
                (count>=main_goal if main_goal else
                 remaining>=max(16,total//20) and count*10>=wrows*9)):
            self.table_tail=True
        table_tail=bool(active and remaining and self.table_tail)
        if active and wrows is not None and not getattr(self,'has_write_goal',False):
            self.last_write=time.monotonic()
            self.has_write_goal=True
        if active and count is not None and count>self.prev_count:
            self.last_write=time.monotonic()
            self.prev_count=count
        speed=msg.get('rows_per_second') or 0
        eta=msg.get('data_only_eta_seconds')
        self.watch_writes=bool(active and wrows and not indexing and not written)
        stale=self.watch_writes and time.monotonic()-self.last_write>=20
        show_rate=active and not indexing and not stale and speed>0
        rate=f'{speed:,.0f}' if speed>=1 else '<1'
        self.table_mode=bool(active and not indexing and remaining and wrows is not None
                             and (table_tail or not wrows or (stale and self.tables_moving(now))))
        if self.table_mode:
            self.show_table_rate(now)
        else:
            self.captions[2].setText('近期写入速度')
            self.metrics[2].setText(rate+' 行/s' if show_rate else '—')
        if indexing:
            stamp='索引处理中'
        elif self.table_mode and not stale:
            stamp='处理剩余表'
        elif written:
            stamp='无需写入' if wrows==0 else '已处理完'
        elif not active:
            stamp='—'
        elif stale:
            stamp='处理剩余表' if self.tables_moving(time.monotonic()) else '等待回执'
        elif eta and 0<eta<30*86400 and show_rate:
            now=datetime.now()
            target_dt=now+timedelta(seconds=eta)
            stamp=target_dt.strftime('%H:%M' if target_dt.date()==now.date() else '%m-%d %H:%M')
            if eta<60:stamp='不足 1 分钟'
        else:
            stamp='采样中'
        if active:
            caption='预计大表写完' if in_main else '预计写完数据'
            self.captions[3].setText('处理状态' if indexing or self.table_mode or written or stale else caption)
        self.metrics[3].setText(stamp)
        if verifying:
            if self.action=='verify':
                self.captions[1].setText('备份行数')
                self.captions[2].setText('备份大小')
                self.metrics[1].setText(f'{rows:,}' if rows is not None else '—')
                self.metrics[2].setText(size_text(state['bytes']) if 'bytes' in state else '—')
                self.note.setText('本次只读复核不会向目标表写入数据。')
            else:
                self.captions[2].setText('还原用时')
                self.metrics[2].setText(self.measured(state.get('restore_seconds')))
                self.note.setText('还原用时包含建表、数据和索引处理，不含预检、等待确认和独立复核。')
            self.captions[3].setText('复核用时')
            if phase=='verify':
                if self.verifying_since is None:self.verifying_since=time.monotonic()
                self.metrics[3].setText(duration(time.monotonic()-self.verifying_since))
            else:
                self.metrics[3].setText(self.measured(state.get('verify_seconds')))
        if phase!='verify':
            self.verifying_since=None
        desc='读取备份并检查对象，期间不会写入目标表。'
        if phase=='verify':desc='正在核查已完成表结构、行数和任务记录。'
        if phase=='confirm' and self.action=='restore':
            self.progress_title.setText('预检进度')
            self.set_ratio(self.pbar,self.fraction,1,1,'预检完成，等待核对写入目标。')
        if active and self.progress_title.text()=='预检进度':
            self.progress_title.setText('任务进度')
            self.set_ratio(self.pbar,self.fraction,0,0,'准备写入')
        if active or phase=='confirm':
            if phase=='confirm':
                desc='正在等待续跑确认。' if self.action=='resume' else '任务已预检，正在等待确认。'
            elif indexing:desc='正在处理索引或整理暂存数据，暂不估算写入时间。'
            elif table_tail:desc=f'还有 {remaining:,} 张表需要处理，暂不估算写入时间。'
            elif written:desc='正在完成剩余对象和检查点，随后将独立复核。'
            elif not count:desc='正在核对目标和处理表结构，等待首批数据。'
            elif in_main:desc=f'优先写入大表，估时只含该表。本轮已处理 {count:,} / {main_goal:,} 行。'
            else:desc='正在写入数据，本轮行数含待提交批次。'
            if rows is not None and (not active or count is None or wrows is None):
                desc+=f'   备份共 {rows:,} 行。'
            if active and count is not None and wrows is not None:
                # Work already on disk counts towards progress, never towards the current rate.
                combined=max(wrows,rows or 0)
                maximum=combined or max(total or 1,1)
                processed=(combined-max(0,wrows-count)) if combined else (completed or 0)
                processed=min(maximum,max(0,processed))
                self.progress_title.setText('行进度' if combined else '表进度')
                if combined and not in_main:
                    desc+=f'   累计 {processed:,} / {maximum:,} 行。'
                tooltip=(f'累计已处理 {processed:,} / {maximum:,} 行，包含保留表和已有断点。'
                         if combined else f'已处理 {processed:,} / {maximum:,} 张表。')
                self.set_ratio(self.pbar,self.fraction,processed,maximum,tooltip)
                split=bool(combined and total and total>1)
                self.table_line.setVisible(split)
                if split:
                    self.set_ratio(self.table_bar,self.table_fraction,completed or 0,total,
                                   f'已处理 {completed or 0:,} / {total:,} 张表。')
                if stale:
                    desc=self.waiting_text(time.monotonic())
                elif not indexing and not written:
                    desc+=self.budget_text()
        if phase=='verify':
            self.table_line.hide()
            self.progress_title.setText('复核进度')
            if total and completed:
                self.set_ratio(self.pbar,self.fraction,completed,total,
                               f'已复核 {completed:,} / {total:,} 张表。')
            else:
                self.fraction.clear()
                self.pbar.setToolTip('')
                self.pbar.setRange(0,0)
        if ended:
            self.clock.stop();self.tick()
            self.back.show();self.history.setVisible(phase!='cancelled')
            if self.pbar.maximum()==0:
                self.pbar.setRange(0,1000)
                self.pbar.setValue(0)
            if phase=='verified':
                self.table_line.hide()
                self.progress_title.setText('复核进度')
                self.set_ratio(self.pbar,self.fraction,1,1,'本次独立复核已通过。')
                desc='本次还原检查已通过。请继续核对关键业务指标。'
                if rows is not None:desc+=f'   备份共 {rows:,} 行。'
                seconds=state.get('restore_seconds')
                if self.action!='verify' and seconds and count:
                    avg=count/seconds
                    rate=f'{avg:,.0f}' if avg>=1 else '<1'
                    desc+=f'   本轮还原平均 {rate} 行/s。'
                self.reason.setText('若指定了 OceanBase 重建表，原表会以 prior 备份表保留。请在业务验收后单独安排清理。'
                                    if self.ocean else '断点已保留在本机，可从任务记录重新复核。')
            else:
                if phase=='cancelled':self.pbar.setValue(0)
                desc={'cancelled':'本次未提交写入请求。','paused':'已保存断点，请从任务记录继续。'}.get(
                    phase,'请保留现场。若已经开始写入，请先检查任务记录，不要重复导入。')
                self.reason.setText(msg.get('reason',''))
        if not self.pausing or ended:self.detail.setText(desc)


class Help(QWidget):
    check_updates=Signal()

    def __init__(self):
        super().__init__()
        root=box(self)
        area,l=scroll();root.addWidget(area)
        cards=[
          ('upload','快速导出','建议使用只读账号。可按表名筛选和反选，导出基础表结构和数据，或只导出表结构。支持的库还能只导出数据。请暂停源库写入。导出文件不含存储过程、权限、触发器和完整约束，压缩文件未加密。'),
          ('file','选择可信备份','支持单库 UTF-8 SQL、Gzip 与单脚本 ZIP。压缩包会在本机临时展开。预检后点「表清单」查看各表的行数和计划操作。Oracle Data Pump 的 DMP 使用 impdp，SQL Server 的 BAK 使用 SSMS，PostgreSQL 专用归档使用 pg_restore。'),
          ('shield','保护业务数据','仅使用必要权限的业务账号。口令通过本机匿名管道交给当次工作进程，不写入连接记录。勾选受信专网不会自动加密连接。远程访问应核验证书或使用可信隧道。开始前核对磁盘、事务日志、账号权限、目标写入和回退方案。'),
          ('tune','接管已有还原','先确认之前的写入已停止。用“还原选项”精确指定已完成的保留表或分界表。只有 OceanBase MySQL 支持重建指定同名表。旧表和暂存表会占用额外空间。预检通过仅表示已完成检查，实际写入仍需足够权限与资源。'),
          ('past','暂停、续跑和复核','安全暂停会等到已记录的提交边界。通过任务记录重新选择原任务。保持文件、数据库、模式、用户和表策略一致。遇到提交状态不明确、结构或数据变化，程序会停止，请先核对现场。切勿手动修改断点。'),
          ('chip','管理驱动','驱动中心可获取推荐版本，或选择可信的本地 JAR 和依赖。驱动能读取连接信息，请核对厂商与文件摘要。自检不连接数据库。'),
          ('refresh','更新客户端','客户端运行且空闲时，每 24 小时向 GitHub 查询一次公开正式版。签名通过后下载，文件核验成功后在窗口内提醒。点「安装并重启」才会替换程序，保留旧版备份。可以关闭自动下载，改用左下角手动检查。')]
        for sym,title,desc in cards:
            card,b=frame('card',m=(20,16,20,18),s=9)
            line=box(h=True,s=9);line.addWidget(symbol(sym,SEA,18));line.addWidget(label(title,'strong'),1)
            b.addLayout(line)
            copy=label(desc,'body',True);copy.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            b.addWidget(copy)
            if sym=='refresh':
                self.daily=QCheckBox('每天自动检查并下载更新')
                b.addWidget(self.daily)
            l.addWidget(card)
        about,a=frame('quiet',m=(12,4,12,10),s=8)
        a.addWidget(label(f'{runtime.WINDOW_TITLE}   {runtime.app_version()}     ·     Python 3.11   /   OpenJDK 21   /   Qt 6','muted',True))
        btns=box(h=True,s=8)
        btns.addWidget(button('使用说明','link','file',lambda:self.open('使用说明.md')))
        btns.addWidget(button('查看第三方组件说明','link','file',lambda:self.open('THIRD_PARTY.md')))
        btns.addWidget(button('打开本机任务目录','link','folder',lambda:self.open('profiles')))
        self.update_button=button('检查更新','link','refresh',lambda:self.check_updates.emit())
        btns.addWidget(self.update_button)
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
