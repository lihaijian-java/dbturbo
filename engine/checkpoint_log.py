"""Incremental encrypted checkpoint records for large desktop restores."""
import os
from struct import Struct

from dump import require

_MAGIC=b'DBTJ1\0'
_LENGTH=Struct('>I')
_MAX=128*1024**2


class PartLog:
    """Only the job's locked writer appends. Completed jobs use the original single snapshot."""

    def __init__(self,path,job_id):
        self.path=path
        self.job_id=job_id
        self.offset=self.sequence=0
        self.failed=False

    def load(self):
        from privacy import unseal
        require(self.path.resolve()==self.path,'Unexpected checkpoint link')
        parts={}
        with self.path.open('rb') as f:
            size=os.fstat(f.fileno()).st_size
            if f.read(len(_MAGIC))!=_MAGIC:
                return None  # 1.3.2 snapshot or compacted job
            while f.tell()<size:
                head=f.read(_LENGTH.size)
                require(len(head)==_LENGTH.size,'Truncated checkpoint length')
                length,=_LENGTH.unpack(head)
                require(0<length<_MAX and length<=size-f.tell(),'Truncated checkpoint data')
                token,seq,delta=unseal(f.read(length))
                require(token==self.job_id and seq==self.sequence and isinstance(delta,dict),
                        'Mismatched checkpoint sequence')
                require(all(isinstance(v,dict) and v.get('key')==k for k,v in delta.items()),
                        'Invalid checkpoint entries')
                parts.update(delta)
                self.sequence+=1
            require(self.sequence and f.tell()==size,'Missing checkpoint data')
            self.offset=size
        return parts

    def append(self,delta):
        from privacy import atomic,seal
        require(not self.failed,'Previous checkpoint write failed')
        require(self.path.resolve()==self.path,'Unexpected checkpoint link')
        raw=seal([self.job_id,self.sequence,delta])
        require(0<len(raw)<_MAX,'Checkpoint delta too large')
        record=_LENGTH.pack(len(raw))+raw
        # Never append a second record after an ambiguous write. A torn final
        # record is a hard error on reopen, not permission to replay a commit.
        self.failed=True
        if self.offset:
            with self.path.open('r+b') as f:
                require(f.seek(0,os.SEEK_END)==self.offset,'Checkpoint changed')
                require(f.write(record)==len(record),'Short checkpoint write')
                f.flush()
                os.fsync(f.fileno())
        else:
            require(not self.path.exists(),'Unexpected existing checkpoint')
            atomic(self.path,_MAGIC+record)
            self.offset=len(_MAGIC)
        self.offset+=len(record)
        self.sequence+=1
        self.failed=False
