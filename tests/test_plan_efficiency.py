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
        # Exact presentation times, independently set in the generated source.
        self.assertEqual([x[0] for x in plan["chapters"]], [0, .45, 1])
        self.assertEqual([x[1] for x in plan["chapters"]], [.45, 1, 2])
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
        self.assertEqual([c[2] for c in fallback["chapters"]], [c[2] for c in plan["chapters"]])
        self.assertEqual(fallback["chapters"][0], plan["chapters"][0])

    def test_track_length_is_not_a_codec_mismatch(self):
        for index, length in enumerate(["0.5", "1.0"]):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(self.wav),
                            "-t", length, "-c:a", "aac", str(self.book / f"{index}.m4a")],
                           check=True)
        p = self.plan()
        self.assertTrue(p["lossless"])
        self.assertEqual(p["chapters"], [(0.0, .5, "0"), (.5, 1.5, "1")])

    def test_many_edited_aac_sources_verify_and_seek_on_presentation_timeline(self):
        import array
        import hashlib
        import random
        # A burst of unpitched, invented noise identifies the actual point of
        # playback without using music or relying on silence/duration alone.
        rng = random.Random(42)
        burst = array.array("h", (rng.randint(-12000, 12000) for _ in range(4800)))
        sample = self.root / "marker.wav"
        with wave.open(str(sample), "wb") as w:
            w.setparams((1, 2, 48000, 0, "NONE", ""))
            w.writeframes(bytes(48000) + burst.tobytes() + bytes(38400))
        one = self.root / "marker.m4a"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(sample),
                        "-c:a", "aac", str(one)], check=True)
        for index in range(96):
            shutil.copyfile(one, self.book / f"Chapter {index:03d}.m4a")
        plan = self.plan()
        self.assertTrue(plan["lossless"])
        self.assertAlmostEqual(plan["total_secs"], 96, places=6)
        self.assertAlmostEqual(plan["chapters"][-1][0], 95, places=6)
        plan["move"] = False
        j = app.Job(plan)
        app.run_job(j)
        self.assertEqual(j.state, "done", j.checks)
        got = app.source_chapters(j.out)
        self.assertEqual(len(got), 96)
        raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-ss",
                                      str(got[-1][0] + .015), "-i", j.out, "-t", "0.9",
                                      "-map", "0:a:0", "-ar", "48000", "-ac", "1",
                                      "-f", "s16le", "-"])
        decoded = array.array("h")
        decoded.frombytes(raw)
        first = next(i for i, value in enumerate(decoded) if abs(value) > 1800)
        self.assertAlmostEqual(.015 + first / 48000, .5, delta=.04)
        h = hashlib.sha256(one.read_bytes()).digest()
        self.assertEqual(len(plan["files"]), 96)
        for f in plan["files"]:
            self.assertEqual(hashlib.sha256(Path(f).read_bytes()).digest(), h)
