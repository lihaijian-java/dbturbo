"""Line-oriented OceanBase dumps, encrypted statement indexes and gapped resume."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from dump import BatchIndex, Dump, Stop
from ob import packets, packets_for_ranges
import batch_cache
import privacy


class Reader(BytesIO):
    seeks=0

    def seek(self,*args):
        self.seeks+=1
        return super().seek(*args)


class DenseInserts(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'input.sql'
        self.cache=self.path.with_suffix('.bin')
        with self.path.open('w',encoding='utf8',newline='\n') as f:
            f.write('CREATE TABLE t (i INT,s VARCHAR(8000));\nCREATE TABLE u (v INT);\n')
            for i in range(1200):
                if i in (71,821):
                    f.write("INSERT INTO u VALUES (6);\n")
                if i==471:
                    f.write('-- '+('x'*8000)+'\n')
                if i%13==0:
                    f.write(f"insert into t (s, i) VALUES ('行; {i}',{i});\r\n")
                elif i%11==1:
                    f.write(f"INSERT  INTO t VALUES   ({i},NULL);\n")
                else:
                    f.write(f"INSERT INTO t VALUES ({i},'n''{i}');\n")
            f.write('CREATE TABLE e (v INT);\n')
        self.dump=Dump(self.path)
        self.t=self.dump.tables['t']

    def test_dense_reads_match_individual_statements_across_gaps(self):
        f=Reader(self.path.read_bytes())
        ranges=[(0,607),(633,1114),(1189,1191)]
        got=list(packets_for_ranges(self.t,f,ranges,2**20,401))
        self.assertLess(f.seeks,15)
        self.assertEqual([i for start,end in ranges for i in range(start,end)],
                         [i for start,end,*_ in got for i in range(start,end)])
        with self.path.open('rb') as stream:
            for start,end,cols,rows,values in got:
                entries=list(self.t.batches[start:end])
                self.assertTrue(all(batch.cols==cols for batch in entries))
                self.assertEqual(rows,sum(batch.rows for batch in entries))
                self.assertEqual(values,b',\n'.join(self.t.read(stream,b) for b in entries))
        self.assertEqual([],list(packets(self.t,f,1200,1024)))

    def test_segmented_index_roundtrip_across_misaligned_frames_and_gaps(self):
        # The frame and record widths do not divide one another. A valid
        # read must not join the original table index into a second full copy.
        ranges=[(0,351),(412,821),(851,1199)]
        data=self.path.read_bytes()
        expected=list(packets_for_ranges(self.t,BytesIO(data),ranges,2**20,401))
        ref=self.t.batches
        def forbid_copy(_):
            raise AssertionError("Unexpected contiguous copy")
        with patch.object(BatchIndex,"BLOCK_ROWS",37),patch.object(privacy,"crypt",self.protected), \
                patch.object(batch_cache,"THRESHOLD",1),patch.object(batch_cache,"_BLOCK",943), \
                patch.object(BatchIndex,"raw",property(forbid_copy)):
            parsed=Dump(self.path)
            parsed.save_cached(self.cache,private=True)
            for t in (parsed.tables["t"],self.read().tables["t"]):
                idx=t.batches
                self.assertGreater(len(list(idx.buffers())),30)
                self.assertEqual(idx.digest(),ref.digest())
                self.assertEqual(idx.byte_size,ref.byte_size)
                self.assertEqual(idx.largest,ref.largest)
                self.assertEqual(list(idx),list(ref))
                self.assertEqual(list(idx[34:164:8]),list(ref[34:164:8]))
                self.assertEqual(idx[-1],ref[-1])
                self.assertEqual(list(packets_for_ranges(t,BytesIO(data),ranges,2**20,401)),expected)

    def test_cached_records_at_exact_block_boundary_and_legacy_compatibility(self):
        with patch.object(BatchIndex,"BLOCK_ROWS",40),patch.object(privacy,"crypt",self.protected):
            item=Dump(self.path)
            self.assertEqual(len(list(item.tables["t"].batches.buffers())),30)
            with patch.object(batch_cache,'THRESHOLD',10**9):
                item.save_cached(self.cache,private=True)
            result=self.read()
            for k,original in self.dump.tables.items():
                loaded=result.tables[k].batches
                self.assertEqual(loaded.raw,original.batches.raw)
                self.assertEqual(loaded.digest(),sha256(original.batches.raw).hexdigest())
                self.assertEqual(loaded.largest,original.batches.largest)
                self.assertEqual(list(loaded.buffers(0,0)),[])
                with self.assertRaises(IndexError):
                    _=loaded[len(loaded)]
                with self.assertRaises(Stop):
                    list(loaded.buffers(0,len(loaded)+1))

    def test_largest_statement_is_preserved_across_cache_formats(self):
        want={k:max((b.size for b in t.batches),default=0) for k,t in self.dump.tables.items()}
        self.assertEqual(want['e'],0)
        self.assertEqual({k:t.batches.largest for k,t in self.dump.tables.items()},want)
        with patch.object(privacy,'crypt',self.protected):
            for threshold in (1,10**9):
                with patch.object(batch_cache,'THRESHOLD',threshold):
                    self.dump.save_cached(self.cache,private=True)
                    loaded=self.read()
                    self.assertEqual({k:t.batches.largest for k,t in loaded.tables.items()},want)

    def test_corrupt_line_and_oversized_statement_stop_before_send(self):
        raw=bytearray(self.path.read_bytes())
        raw[self.t.batches[953].offset+23]^=1
        with self.assertRaisesRegex(Stop,'Backup changed'):
            list(packets(self.t,BytesIO(raw),0,1024))
        with self.assertRaisesRegex(Stop,'packet limit'):
            list(packets(self.t,BytesIO(self.path.read_bytes()),0,12))
        with self.assertRaisesRegex(Stop,'Invalid statement range'):
            list(packets_for_ranges(self.t,BytesIO(raw),[(-1,100)],1024))

    def protected(self,data,*,decrypt=False):
        # Deterministic transport stub for non-Windows build hosts.
        if decrypt:
            self.assertTrue(data.startswith(b'test'))
            return data[4:]
        return b'test'+data

    def read(self):
        return Dump.load_cached(self.cache,self.path,self.dump.digest,None,None,private=True)

    def test_private_index_boundaries_and_old_snapshots(self):
        with patch.object(privacy,'crypt',self.protected):
            self.dump.save_cached(self.cache,private=True)
            self.assertTrue(self.cache.read_bytes().startswith(privacy.MAGIC+b'Z'))
            self.assertEqual(self.read().tables['t'].batches.raw,self.t.batches.raw)
            with patch.object(batch_cache,'THRESHOLD',1),patch.object(batch_cache,'_BLOCK',943):
                self.dump.save_cached(self.cache,private=True)
                saved=self.cache.read_bytes()
                self.assertTrue(saved.startswith(privacy.MAGIC+b'B'))
                result=self.read()
                self.assertEqual(list(result.tables),['t','u','e'])
                for k,table in result.tables.items():
                    self.assertEqual(table.batches.raw,self.dump.tables[k].batches.raw)
                    self.assertEqual(table.batches.columns,self.dump.tables[k].batches.columns)
                self.assertIsNone(Dump.load_cached(self.cache,self.path,self.dump.digest,None,None))
                self.assertIsNone(Dump.load_cached(self.cache,self.path,self.dump.digest,None,'other',private=True))
                with self.assertRaisesRegex(Stop,'Reviewed backup changed'):
                    Dump.load_cached(self.cache,self.path,sha256(b'other').hexdigest(),None,None,private=True)
                for raw in (saved[:-1],saved+b'!',saved[:-1]+bytes([saved[-1]^1])):
                    self.cache.write_bytes(raw)
                    with self.assertRaises(Stop):
                        self.read()

    def test_out_of_order_protected_blocks_are_rejected(self):
        stream=BytesIO()
        with patch.object(privacy,'crypt',self.protected):
            batch_cache._write(stream,2,b'rows')
            stream.seek(0)
            with self.assertRaisesRegex(Stop,'sequence'):
                batch_cache._read(stream,1)

    def test_failed_index_save_keeps_old_file_and_removes_only_own_temp(self):
        self.cache.write_bytes(b'old')
        neighbor=self.cache.with_suffix('.another.tmp')
        neighbor.write_bytes(b'keep')
        with patch.object(privacy,'crypt',self.protected),patch.object(batch_cache,'THRESHOLD',1):
            with patch.object(batch_cache.os,'replace',side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    self.dump.save_cached(self.cache,private=True)
        self.assertEqual(b'old',self.cache.read_bytes())
        self.assertEqual([neighbor],list(self.cache.parent.glob('*.tmp')))


if __name__=='__main__':
    unittest.main()
