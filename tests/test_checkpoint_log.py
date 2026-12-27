"""Large task journal lifecycle and fail-closed recovery on all development hosts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
from dump import Stop
from job import Journal
import privacy


class LargeJournalTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        threshold=patch.object(Journal,'LOG_THRESHOLD',6)
        self.addCleanup(threshold.stop)
        threshold.start()
        # The packaged round trip additionally runs real OS protection.
        fake=patch.object(privacy,'crypt',lambda data,**kw:data)
        self.addCleanup(fake.stop)
        fake.start()

    def make_job(self,count=12):
        data=dict(order=[str(i) for i in range(count)],complete=False)
        with Journal(self.root,private=True) as writer:
            writer.save(writer.file,data)
            for k in data['order']:
                state={}
                writer.update(k,state,'committing',rows=0)
                writer.update(k,state,'done',rows=42)
        return writer

    def test_partial_replay_append_and_compact(self):
        writer=self.make_job()
        with self.assertRaises(Stop):
            privacy.unseal(writer.parts_file.read_bytes())
        with Journal(self.root,private=True) as reader:
            self.assertEqual(reader.part('6')['rows'],42)
            reader.update('6',reader.part('6'),'done',rows=45)
        with Journal(self.root,private=True) as reader:
            data=reader.read(reader.file)
            self.assertEqual(reader.part('6')['rows'],45)
            data['complete']=True
            reader.save(reader.file,data)
        snapshot=privacy.unseal(reader.parts_file.read_bytes())
        self.assertEqual(len(snapshot),12)
        self.assertEqual(snapshot['6']['rows'],45)
        self.assertNotIn('part_log_id',reader.read(reader.file))
        self.assertTrue(reader.read(reader.file)['complete'])

    def test_truncated_spliced_or_duplicated_delta_never_replays(self):
        writer=self.make_job()
        raw=writer.parts_file.read_bytes()
        from checkpoint_log import _MAGIC
        for changed in (raw[:-1],raw+raw[len(_MAGIC):],raw+b'x',_MAGIC):
            writer.parts_file.write_bytes(changed)
            with self.assertRaises(Stop):
                Journal(self.root,private=True).part('11')
        writer.parts_file.write_bytes(raw)
        data=writer.read(writer.file)
        data['part_log_id']='other'
        writer.save(writer.file,data)
        with self.assertRaises(Stop):
            Journal(self.root,private=True).part('0')

    def test_small_and_legacy_checkpoints(self):
        small=self.make_job(2)
        self.assertEqual(len(privacy.unseal(small.parts_file.read_bytes())),2)
        self.assertEqual(Journal(self.root,private=True).part('1')['phase'],'done')
        old=Journal(self.root/'previous')
        old.base.mkdir()
        old.checkpoint('t').write_text(json.dumps({'key':'t','phase':'loading','rows':8}))
        self.assertEqual(old.part('t')['rows'],8)
        old.update('t',old.part('t'),'done',rows=11,_immediate=True)
        self.assertEqual(Journal(old.base).part('t')['rows'],11)

    def test_uncertain_sync_error_never_appends_again(self):
        writer=self.make_job()
        with patch('checkpoint_log.os.fsync',side_effect=OSError('test error')):
            with self.assertRaisesRegex(OSError,'test error'):
                with Journal(self.root,private=True) as j:
                    j.update('0',j.part('0'),'committing',rows=80)
        size=writer.parts_file.stat().st_size
        with self.assertRaises(Stop):
            j.flush()
        self.assertEqual(writer.parts_file.stat().st_size,size)
