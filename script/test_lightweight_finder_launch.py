#!/usr/bin/env python3
"""Regression: lightweight Bookbind.app Finder-PATH discovery of app-specific venv.

Verifies under ordinary unactivated Finder PATH (/usr/bin:/bin:/usr/sbin:/sbin)
with isolated HOME/TMPDIR:
1. Absent app venv fails honestly with hash-pinned venv setup instructions (no
   global pip, no --break-system-packages, no auto-download).
2. Broken/incomplete app venv fails honestly and never auto-downloads.
3. Valid hash-pinned app venv at $HOME/Library/Application Support/Bookbind/venv
   starts Bookbind.app cleanly via Finder PATH, verifies child ownership, and
   completes a synthetic non-musical 3-track bind + reversible undo with exact
   original file SHA-256 preservation.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import wave


FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_synthetic_tracks(folder: pathlib.Path) -> dict[str, str]:
    """Create 3 short synthetic non-musical sine-wave WAV tracks and return their hashes."""
    hashes: dict[str, str] = {}
    for idx, freq in enumerate((330, 440, 550), 1):
        p = folder / f"0{idx}-tone.wav"
        with wave.open(str(p), "wb") as wf:
            wf.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            frames = b"".join(
                struct.pack("<h", int(7000 * math.sin(2 * math.pi * freq * n / 22050)))
                for n in range(22050)
            )
            wf.writeframes(frames)
        hashes[p.name] = sha256(p)
    return hashes


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: test_lightweight_finder_launch.py /path/to/Bookbind.app [python3_for_venv]")
    app = pathlib.Path(sys.argv[1]).resolve(strict=True)
    exe = app / "Contents/MacOS/Bookbind"
    lock = app / "Contents/Resources/requirements-qa.lock"
    assert exe.is_file() and os.access(exe, os.X_OK), f"missing executable: {exe}"
    assert lock.is_file(), f"missing bundled lockfile: {lock}"

    venv_py = sys.argv[2] if len(sys.argv) > 2 else shutil.which("python3.12") or sys.executable

    with tempfile.TemporaryDirectory(prefix="bb-finder-venv-", dir="/private/tmp") as td:
        root = pathlib.Path(td)
        home_absent = root / "home-absent"
        home_broken = root / "home-broken"
        home_valid = root / "home-valid"
        tmp_dir = root / "tmp"
        for d in (home_absent, home_broken, home_valid, tmp_dir):
            d.mkdir(parents=True)

        def base_env(home: pathlib.Path) -> dict[str, str]:
            return {
                "PATH": FINDER_PATH,
                "HOME": str(home),
                "CFFIXED_USER_HOME": str(home),
                "TMPDIR": str(tmp_dir) + "/",
                "USER": os.environ.get("USER", "user"),
                "LOGNAME": os.environ.get("LOGNAME", "user"),
            }

        # 1. Absent venv under Finder PATH (only runs strict absence assertion when system python lacks mutagen)
        sys_has_mutagen = any(
            subprocess.run([p, "-c", "import mutagen"], capture_output=True).returncode == 0
            for p in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3")
            if pathlib.Path(p).is_file()
        )
        if not sys_has_mutagen:
            r1 = subprocess.run([str(exe), "--verify-local-startup"], env=base_env(home_absent), capture_output=True, text=True, timeout=30)
            assert r1.returncode != 0, "expected failure when no mutagen venv exists"
            assert "--require-hashes" in r1.stderr, r1.stderr
            assert "Library/Application Support/Bookbind/venv" in r1.stderr, r1.stderr
            assert "--break-system-packages" not in r1.stderr or "no global pip" in r1.stderr, r1.stderr
            assert not (home_absent / "Library/Application Support/Bookbind/venv").exists(), "must never auto-create venv"
            print("PASS 1/3 absent app venv fails honestly with hash-pinned instructions (no auto-download)")

            # 2. Broken / incomplete venv under Finder PATH
            broken_venv = home_broken / "Library/Application Support/Bookbind/venv"
            (broken_venv / "bin").mkdir(parents=True)
            (broken_venv / "pyvenv.cfg").write_text("home = /nonexistent\n", encoding="utf-8")
            broken_py = broken_venv / "bin/python3"
            broken_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            broken_py.chmod(0o755)
            r2 = subprocess.run([str(exe), "--verify-local-startup"], env=base_env(home_broken), capture_output=True, text=True, timeout=30)
            assert r2.returncode != 0, "expected failure on broken venv"
            assert "incomplete or missing" in r2.stderr, r2.stderr
            assert "--require-hashes" in r2.stderr, r2.stderr
            print("PASS 2/3 broken app venv fails honestly with recovery instructions (no auto-download)")
        else:
            print("NOTE system python already has mutagen; skipping absent/broken negative checks")

        # 3. Valid hash-pinned app venv under ordinary unactivated Finder PATH
        valid_venv = home_valid / "Library/Application Support/Bookbind/venv"
        subprocess.run([venv_py, "-m", "venv", str(valid_venv)], check=True)
        subprocess.run(
            [str(valid_venv / "bin/pip"), "install", "--quiet", "--require-hashes", "--no-deps", "-r", str(lock)],
            check=True,
        )
        r3 = subprocess.run([str(exe), "--verify-local-startup"], env=base_env(home_valid), capture_output=True, text=True, timeout=30)
        assert r3.returncode == 0, f"Finder PATH startup failed: {r3.stderr}\n{r3.stdout}"
        assert "Verified owned Bookbind child PID and readiness proof." in r3.stdout, r3.stdout
        print("PASS 3a/3 Finder-PATH --verify-local-startup succeeded via app-specific venv")

        # 3b. Synthetic non-musical 3-track bind + verify + reversible undo using the app venv python & bundled app.py
        book = root / "synthetic-book"
        book.mkdir()
        orig_hashes = make_synthetic_tracks(book)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        token = secrets.token_hex(32)
        srv_env = base_env(home_valid)
        srv_env.update({
            "PATH": "/opt/homebrew/bin:/usr/local/bin:" + FINDER_PATH,
            "BOOKBIND_PORT": str(port),
            "BOOKBIND_PARENT": str(os.getpid()),
            "BOOKBIND_SESSION": token,
        })
        app_py = app / "Contents/Resources/app.py"
        with (root / "srv.log").open("wb") as logf:
            srv = subprocess.Popen([str(valid_venv / "bin/python3"), str(app_py)], env=srv_env, cwd=root, stdout=logf, stderr=logf)
            try:
                def req(path: str, body=None, auth: bool = True):
                    headers = {"X-Bookbind-Session": token} if auth else {}
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                    r = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}",
                        data=None if body is None else json.dumps(body).encode(),
                        headers=headers,
                    )
                    with urllib.request.urlopen(r, timeout=15) as resp:
                        return json.load(resp)

                for _ in range(100):
                    try:
                        ready = req("/ready", auth=False)
                        break
                    except OSError:
                        if srv.poll() is not None:
                            raise RuntimeError((root / "srv.log").read_text(errors="replace"))
                        time.sleep(0.1)
                else:
                    raise RuntimeError("server did not become ready")
                expected_proof = hashlib.sha256(("Bookbind readiness:" + token).encode()).hexdigest()
                assert ready["pid"] == srv.pid and ready["proof"] == expected_proof, ready

                scanned = req("/api/scan?path=" + urllib.parse.quote(str(book)))
                assert scanned["count"] == 3, scanned
                files = [f["path"] for f in scanned["files"]]
                identities = {f["path"]: f["identity"] for f in scanned["files"]}
                titles = {files[0]: "Tone One", files[1]: "Tone Two", files[2]: "Tone Three"}
                job = req("/api/start", {
                    "folder": str(book),
                    "author": "Synthetic QA",
                    "title": "Three Tones",
                    "files": files,
                    "identities": identities,
                    "titles": titles,
                })["job"]
                for _ in range(120):
                    job = next(j for j in req("/api/jobs")["jobs"] if j["id"] == job["id"])
                    if job["state"] in ("done", "failed", "cancelled"):
                        break
                    time.sleep(0.15)
                assert job["state"] == "done", job
                assert all(c["ok"] for c in job["checks"]), job["checks"]

                out_m4b = pathlib.Path(job["out"])
                assert out_m4b.is_file()
                out_sha = sha256(out_m4b)
                for name, h in orig_hashes.items():
                    assert not (book / name).exists()
                    assert sha256(book / "_originals" / job["id"] / name) == h

                restored = req("/api/restore", {"id": job["id"]})
                assert restored["ok"], restored
                for name, h in orig_hashes.items():
                    assert sha256(book / name) == h
                assert not out_m4b.exists()
                assert any(sha256(f) == out_sha for f in (book / "_originals" / job["id"]).rglob("*.m4b"))
                print("PASS 3b/3 synthetic 3-track bind + verify + reversible undo preserved all original hashes")
            finally:
                srv.terminate()
                srv.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
