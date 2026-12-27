"""Plan-parity tests on private generated silence; no network or user media."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import wave

import app


class PlanEfficiency(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = self.root / "source"
        self.book.mkdir()
        self.wav = self.root / "sample.wav"
        with wave.open(str(self.wav), "wb") as w:
            w.setparams((1, 2, 48000, 0, "NONE", ""))
            w.writeframes(bytes(48000 * 2))

    def plan(self, **kw):
        plan, err = app.build_plan(str(self.book), "Author", "Example", "", "", False, **kw)
        self.assertIsNone(err)
        return plan

    def test_transcode_uses_already_read_bitrates(self):
        source = self.book / "One.wav"
        shutil.copyfile(self.wav, source)
        with mock.patch.object(app, "probe", wraps=app.probe) as reads:
            p = self.plan()
        self.assertFalse(p["lossless"])
        self.assertEqual(p["bitrate"], 160000)
        self.assertEqual(reads.call_count, 1)
        # Replacing a path is not a cache hit on the next plan or in an old job.
        os.replace(self.wav, source)
        with self.assertRaises(ValueError):
            app.check_sources(p)
        with mock.patch.object(app, "probe", wraps=app.probe) as reads:
            p2 = self.plan(bitrate_kbps=96)
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(p2["bitrate"], 96000)
        self.assertNotEqual(p2["identities"], p["identities"])

    def test_aac_shape_and_chapters_share_one_probe_each(self):
        meta = self.root / "chapters.txt"
        meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\n"
                        "END=450\ntitle=Alpha\n[CHAPTER]\nTIMEBASE=1/1000\n"
                        "START=450\nEND=1000\ntitle=Omega\n")
        one = self.book / "Part 1.m4a"
        two = self.book / "Part 2.m4a"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(self.wav),
                        "-i", str(meta), "-map_chapters", "1", "-map", "0:a:0",
                        "-c:a", "aac", str(one)], check=True)
        shutil.copyfile(one, two)
        with mock.patch.object(app.subprocess, "run", wraps=subprocess.run) as runs:
            plan = self.plan(titles={str(two): "My exact label"})
        self.assertTrue(plan["lossless"])
        self.assertEqual([x[2] for x in plan["chapters"]], ["Alpha", "Omega", "My exact label"])
        # Mutagen includes encoder padding in some containers; preserve the
        # reviewed source duration rather than assuming an exact one second.
        d = app.probe(str(one))[0]
        self.assertEqual([x[0] for x in plan["chapters"]], [0, .45, d])
        self.assertEqual([x[1] for x in plan["chapters"]], [.45, d, 2*d])
        self.assertEqual(runs.call_count, 2)

        # An unsupported combined query must fall back to the chapter-only
        # reader and transcode, never flatten source chapters or force copying.
        original_run = subprocess.run
        def fail_combined(cmd, *args, **kwargs):
            if "-show_data_hash" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")
            return original_run(cmd, *args, **kwargs)
        with mock.patch.object(app.subprocess, "run", side_effect=fail_combined):
            fallback = self.plan(titles={str(two): "My exact label"})
        self.assertFalse(fallback["lossless"])
        self.assertEqual(fallback["chapters"], plan["chapters"])
