#!/usr/bin/env python3
"""macOS hidden native regression. Optional argument: alternate build/window.swift for a red baseline."""
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

def main():
    here = Path(__file__).resolve().parent
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else here.parents[1] / "build/window.swift"
    with tempfile.TemporaryDirectory(prefix="bookbind-native-fixture-") as tmp:
        root = Path(tmp)
        contents = root / "ShellFixture.app/Contents"
        binary = contents / "MacOS/ShellFixture"
        child = contents / "Resources/bin/BookbindServer"
        binary.parent.mkdir(parents=True)
        child.parent.mkdir(parents=True)
        (root / "home").mkdir()
        (root / "temp").mkdir()
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "local.bookbind.fixture.x" + uuid.uuid4().hex,
            "CFBundleExecutable": binary.name, "CFBundlePackageType": "APPL", "LSUIElement": True,
        }))
        shutil.copyfile(here / "fake_server.py", child)
        child.chmod(0o700)
        # Same instrumentation on baseline and candidate. No production mode/port
        # override, no regular Dock app, no shared cookies, frame autosave, or log.
        text = source.read_text()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        for old, new in [
            ("@main\nstruct Bookbind", "struct Bookbind"),
            ("8765...8774", f"{port}...{port}"),
            ("w.makeKeyAndOrderFront(nil)", "w.orderOut(nil)"),
            ('w.setFrameAutosaveName("BookbindWindow")', "// no frame defaults"),
            ("let config = WKWebViewConfiguration()", "let config = WKWebViewConfiguration(); config.websiteDataStore = .nonPersistent()"),
            ("a.runModal()", 'fatalError("Fixture startup alert: " + text)'),
        ]:
            if text.count(old) != 1:
                raise SystemExit("fixture seam changed: " + old)
            text = text.replace(old, new)
        instrumented = root / "Window.swift"
        instrumented.write_text(text)
        subprocess.run(["/usr/bin/swiftc", "-parse-as-library", "-swift-version", "5", "-O",
                        str(instrumented), str(here / "ShellFixture.swift"), "-o", str(binary)], check=True)
        env = {"HOME": str(root / "home"), "CFFIXED_USER_HOME": str(root / "home"),
               "TMPDIR": str(root / "temp"), "SHELL_FIXTURE": str(root), "PATH": "/usr/bin:/bin",
               "LANG": "en_US.UTF-8"}
        subprocess.run([binary, "--verify-local-startup"], cwd=root, env=env, timeout=60, check=True)


if __name__ == "__main__":
    main()
