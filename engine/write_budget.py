"""Bound concurrent, already-validated OceanBase INSERTs. Never change tenant settings."""
from collections import deque
from contextlib import contextmanager
import threading
import time


def connection_lost(exc):
    """A dead connection cannot service an optional probe or a catalog fallback."""
    return (isinstance(exc,(ConnectionError,TimeoutError)) or
            bool(getattr(exc,'args',()) and exc.args[0] in (2006,2013,2055)))


class WriteBudget:
    """One shared limit for the restore pool, including overlapping DDL and DML lanes."""

    def __init__(self,limit):
        self.capacity=self.ceiling=self.limit=max(1,limit)
        self.active=self.good=0
        self.condition=threading.Condition()
        self.pending=deque()
        self.next_sample=0
        self.usage=None
        self.small=False

    def observe(self,rows):
        # The tenant can span several servers. Respect the tightest headroom.
        ratios=[(used/cap,span/trigger if trigger else 0,cap)
                for used,cap,span,trigger in rows if cap>0 and used>=0]
        if not ratios:
            return
        used=max(r[0] for r in ratios)
        fill=max(r[1] for r in ratios)
        small=min(r[2] for r in ratios)<2*1024**3
        ceiling=min(self.capacity,4 if small else self.capacity)
        # An OceanBase node may keep a substantial baseline in memory after
        # a freeze. Moderate occupancy by itself is not a reason to serialize.
        if used>=.80:
            ceiling=1
        elif used>=.60 or fill>=.95:
            ceiling=min(ceiling,2)
        elif used>=.54 or fill>=.88:
            ceiling=max(1,(ceiling*3)//4)
        with self.condition:
            self.small=small
            self.usage=round(100*used)
            self.ceiling=ceiling
            self.limit=min(self.limit,ceiling)
            self.condition.notify_all()

    def sample(self,db):
        # Optional read-only view. Ordinary business users may not see it.
        try:
            values=db.all("SELECT MEMSTORE_USED,MEMSTORE_LIMIT,ACTIVE_SPAN,FREEZE_TRIGGER "
                          "FROM oceanbase.GV$OB_MEMSTORE")
            self.observe([tuple(map(int,row)) for row in values])
        except Exception as exc:
            if connection_lost(exc):
                raise
            # Keep latency feedback even when this view is unavailable. Never
            # retry the INSERT itself or change database privileges.
            with self.condition:
                self.next_sample=float('inf')

    def snapshot(self):
        with self.condition:
            out={'writer_limit':self.limit}
            if self.usage is not None:
                out['memstore_pct']=self.usage
            return out

    def feedback(self,elapsed):
        if elapsed>2.5:
            self.limit=max(1,self.limit//2)
            self.good=0
        elif elapsed<.75:
            self.good+=1
            if self.good>=max(4,self.limit*2):
                self.limit=min(self.limit+1,self.ceiling)
                self.good=0
        else:
            self.good=0

    @contextmanager
    def slot(self,db):
        with self.condition:
            # A worker draining a large table can reacquire a released slot
            # immediately, indefinitely blocking small tables in the DDL lane.
            # Preserve arrival order under contention, even after a limit drop.
            if self.pending or self.active>=self.limit:
                ticket=object()
                self.pending.append(ticket)
                try:
                    self.condition.wait_for(lambda: self.pending[0] is ticket and self.active<self.limit)
                finally:
                    self.pending.remove(ticket)
                    if self.pending:
                        self.condition.notify_all()
            self.active+=1
            now=time.monotonic()
            refresh=now>=self.next_sample
            if refresh:
                self.next_sample=now+3
        start=None
        try:
            if refresh:
                self.sample(db)
            start=time.monotonic()
            yield
        finally:
            with self.condition:
                self.active-=1
                if start is not None:
                    self.feedback(time.monotonic()-start)
                self.condition.notify_all()
