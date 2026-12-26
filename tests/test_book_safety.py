"""Private, generated audio only. No library, API or user preferences."""
import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import wave
import app
import bookbind_cli as cli


class BookSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.track = self.root / "Chapter 1.wav"
        self.wav(self.track)

    def wav(self, path, rate=8000):
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, rate, 0, "NONE", ""))
            w.writeframes(b"\0\0" * rate)

    def plan(self, **kw):
        p, err = app.build_plan(str(self.root), "Writer", "Book", "", "", None, **kw)
        self.assertIsNone(err)
        return p

    def runbook(self, plan=None):
        j = app.Job(self.plan() if plan is None else plan)
        app.run_job(j)
        return j

    def restored(self, job):
        app.JOBS[job.id] = job
        self.addCleanup(app.JOBS.pop, job.id, None)
        return app.restore(job.id)

    def test_roundtrip(self):
        b = self.track.read_bytes()
        j = self.runbook()
        self.assertEqual(j.state, "done", j.note)
        self.assertFalse(self.track.exists())
        self.assertTrue(self.restored(j)[0])
        self.assertEqual(self.track.read_bytes(), b)
        self.assertFalse(Path(j.out).exists())

    def test_output_collision_preserved(self):
        p = self.plan()
        out = Path(p['out'])
        out.write_bytes(b'current book')
        reject = Path(str(out)+'.rejected')
        reject.write_bytes(b'older book')
        j = self.runbook(p)
        self.assertNotEqual(j.state, "done")
        self.assertEqual(out.read_bytes(), b'current book')
        self.assertEqual(reject.read_bytes(), b'older book')
        self.assertTrue(self.track.exists())

    def test_unrelated_partial_and_empty_directory_preserved(self):
        p = self.plan()
        part = Path(p['out'] + ".partial.m4b")
        part.write_bytes(b'other encode')
        d = self.root / 'Manuscript drafts'
        d.mkdir()
        j = self.runbook(p)
        self.assertEqual(j.state, 'done', j.note)
        self.assertEqual(part.read_bytes(), b'other encode')
        self.assertTrue(d.is_dir())

    def test_changed_source_before_job(self):
        p = self.plan()
        self.track.rename(self.root/'old')
        self.wav(self.track)
        self.assertNotEqual(self.runbook(p).state, 'done')
        self.assertTrue(self.track.exists())
        self.assertFalse(Path(p['out']).exists())

    def test_cancel_during_verification(self):
        j = app.Job(self.plan())
        check = app.verify
        def late_cancel(*args):
            v = check(*args)
            j.cancel.set()
            return v
        with mock.patch.object(app, 'verify', side_effect=late_cancel):
            app.run_job(j)
        self.assertEqual(j.state, 'cancelled')
        self.assertTrue(self.track.exists())
        self.assertFalse(Path(j.out).exists())

    def test_restore_keeps_replacement_book(self):
        j = self.runbook()
        out = Path(j.out)
        out.unlink()
        out.write_bytes(b'my new book')
        ok, msg = self.restored(j)
        self.assertFalse(ok)
        self.assertEqual(out.read_bytes(), b'my new book')
        self.assertTrue(Path(j.manifest).exists())

    def test_restore_keeps_new_chapter(self):
        j = self.runbook()
        self.track.write_bytes(b'independent revision')
        self.assertFalse(self.restored(j)[0])
        self.assertEqual(self.track.read_bytes(), b'independent revision')
        self.assertTrue(Path(j.out).exists())
        self.assertTrue(Path(j.manifest).exists())

    def test_missing_archive_is_not_successful_restore(self):
        j = self.runbook()
        rec = json.loads(Path(j.manifest).read_text())
        (self.root/rec['moved'][0]['to']).unlink()
        self.assertFalse(self.restored(j)[0])
        self.assertTrue(Path(j.out).exists())
        self.assertTrue(Path(j.manifest).exists())

    def test_old_manifest_manual_only(self):
        keep = self.root/'note.txt'
        keep.write_text('leave me alone')
        manifest = self.root/'.bookbind-old.json'
        manifest.write_text(json.dumps({'output':'note.txt','moved':[]}))
        with self.assertRaises(SystemExit) as exc:
            cli.do_restore(str(self.root))
        self.assertNotEqual(exc.exception.code, 0)
        self.assertTrue(keep.exists())
        self.assertTrue(manifest.exists())

    def test_cover_error_does_not_move_sources(self):
        p=self.plan()
        p['cover'] = str(self.root / "no-cover.jpg")
        self.assertNotEqual(self.runbook(p).state, 'done')
        self.assertTrue(self.track.exists())

    def test_archive_collision_chain_and_unrelated_paths(self):
        archive = self.root / app.ORIG
        archive.mkdir()
        for name in ('Chapter 1.wav', 'Chapter 1 (2).wav'):
            (archive/name).write_bytes(name.encode())
        j = self.runbook()
        self.assertEqual(j.state, 'done', j.note)
        self.assertEqual((archive/'Chapter 1 (2).wav').read_bytes(), b'Chapter 1 (2).wav')
        self.assertTrue(self.restored(j)[0])
        self.assertTrue((archive/'Chapter 1.wav').exists())

    def test_duplicate_selected_is_not_queued(self):
        _, err=app.build_plan(str(self.root), 'Writer','Book','','',None,files=[str(self.track)]*2)
        self.assertTrue(err)

    def test_wrong_tags_fail_verification(self):
        p=self.plan()
        p['move']=False
        j=self.runbook(p)
        self.assertEqual(j.state, 'done', j.note)
        wrong=dict(p,author='Other')
        self.assertFalse(app.verify(wrong,j.out)[0])

    def test_wrong_chapter_names_fail_verification(self):
        p=self.plan()
        p['move']=False
        j=self.runbook(p)
        self.assertEqual(j.state, 'done', j.note)
        wrong=dict(p,chapters=[(0,p['total_secs'],'A different chapter')])
        self.assertFalse(app.verify(wrong,j.out)[0])

    def test_same_destination_concurrent_jobs(self):
        p=self.plan()
        p['move']=False
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            jobs=list(pool.map(self.runbook,[p,p.copy()]))
        self.assertEqual(sum(j.state=='done' for j in jobs),1)
        self.assertTrue(app.verify(p,p['out'])[0])
        self.assertTrue(self.track.exists())

    def test_multidisc_tags(self):
        files=['a','b','c','d']
        tags={'a':(2,2),'b':(2,1),'c':(1,2),'d':(1,1)}
        def get(f,**kw):
            d,t=tags[f]
            return {'tracknumber':[str(t)],'discnumber':[str(d)]}
        with mock.patch.object(app,'MFile',side_effect=get):
            self.assertEqual(app.order_files(files,'.')[0],list('dcba'))

    def test_interrupted_archive_is_resumable(self):
        second=self.root/'Chapter 2.wav'
        self.wav(second)
        prior=self.track.read_bytes()
        import shutil
        module, fn = (app, 'move_exclusive') if hasattr(app,'move_exclusive') else (shutil, 'move')
        original=getattr(module,fn)
        def interrupted(src,dst,*args):
            if src==str(second):
                raise OSError('simulated disconnected disk')
            original(src,dst,*args)
        with mock.patch.object(module,fn,side_effect=interrupted):
            j=self.runbook()
        self.assertEqual(j.state,'failed')
        self.assertTrue(Path(j.manifest).is_file())
        self.assertTrue(self.restored(j)[0])
        self.assertEqual(self.track.read_bytes(),prior)
        self.assertEqual(second.read_bytes(),prior)

    def test_explicit_external_track_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            other=Path(td)/'extra.wav'
            self.wav(other)
            j=self.runbook(self.plan(files=[str(self.track),str(other)]))
            self.assertEqual(j.state,'done',j.note)
            self.assertTrue(other.is_file())
            self.assertTrue(self.restored(j)[0])
            self.assertTrue(other.is_file())

    def test_relative_symlink_rejected(self):
        (self.root/'Alias.wav').symlink_to(self.track)
        _,err=app.build_plan(str(self.root),'Writer','Book','','',None)
        self.assertTrue(err)

    def test_mixed_formats_real_playback_order(self):
        import subprocess
        import array
        self.track.unlink()
        for name,freq,rate in [('1.wav',340,8000),('2.flac',560,48000)]:
            subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                            f'sine=frequency={freq}:duration=1','-ar',str(rate),
                            str(self.root/name)],check=True)
        j=self.runbook()
        self.assertEqual(j.state,'done',j.note)
        raw=subprocess.check_output(['ffmpeg','-v','error','-i',j.out,'-map','0:a:0',
                                     '-ac','1','-ar','8000','-f','s16le','-'])
        audio=array.array('h'); audio.frombytes(raw)
        self.assertAlmostEqual(len(audio)/8000,2,delta=.1)
        for start,freq in [(2000,340),(10000,560)]:
            sl=audio[start:start+4000]
            cycles=sum(a<=0<b for a,b in zip(sl,sl[1:]))
            self.assertAlmostEqual(cycles*2,freq,delta=8)

    def test_chapter_metadata_special_characters(self):
        label='Room #1; part=2 \\ section'
        p=self.plan(titles={str(self.track):label})
        j=self.runbook(p)
        self.assertEqual(j.state,'done',j.note)
        self.assertEqual(app.source_chapters(j.out)[0][2],label)

    def test_ignore_locked_requires_an_explicit_choice(self):
        (self.root/'half.aax').write_bytes(b'Not a decodable track')
        _,err=app.build_plan(str(self.root),'Writer','Book','','',None)
        self.assertTrue(err)

    def test_archive_root_symlink_leaves_everything_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            (self.root/app.ORIG).symlink_to(td,target_is_directory=True)
            j=self.runbook()
            self.assertEqual(j.state,'failed')
            self.assertTrue(self.track.exists())
            self.assertEqual(os.listdir(td),[])
            self.assertFalse(Path(j.out).exists())

    def test_ui_review_stale_at_submit(self):
        row=app.file_row(str(self.track),str(self.root))
        reviewed={row["path"]:row["identity"]}
        self.assertTrue(all(isinstance(x,str) for x in row['identity']))
        self.assertIsNone(app.build_plan(str(self.root),'Writer','Book','','',None,reviewed=reviewed)[1])
        self.track.rename(self.root/'first-old')
        self.wav(self.track)
        self.assertTrue(app.build_plan(str(self.root),'Writer','Book','','',None,reviewed=reviewed)[1])
        self.assertTrue(self.track.exists())

    def test_explicit_none_cover_no_folder_fallback(self):
        (self.root/'cover.jpg').write_bytes(b'Not a JPEG')
        p,err=app.build_plan(str(self.root),'Writer','Book','','',False)
        self.assertIsNone(err)
        self.assertFalse(p['cover'])
        j=self.runbook(p)
        self.assertEqual(j.state,'done',j.note)
        self.assertFalse(app.has_attached_pic(j.out))
