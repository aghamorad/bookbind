#!/usr/bin/python3 -I
"""Blank local fixture. No imports from Bookbind; never opens media or contacts providers."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import resource
import signal
from pathlib import Path
import time

root = Path(os.environ["SHELL_FIXTURE"])
pid = os.getpid()
(root / "child.pid").write_text(str(pid))
parent = int(os.environ["BOOKBIND_PARENT"])
began = time.monotonic()
samples = root / f"cpu-{pid}"
def sample_cpu(*_):
    r = resource.getrusage(resource.RUSAGE_SELF)
    with samples.open("a") as out:
        print(r.ru_utime + r.ru_stime, file=out)
signal.signal(signal.SIGUSR1, sample_cpu)
proof = hashlib.sha256(("Bookbind readiness:" + os.environ["BOOKBIND_SESSION"]).encode()).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/ready":
            valid = time.monotonic() - began >= 1.0
            payload = json.dumps({"pid": pid, "proof": proof if valid else "not ready"}).encode()
            if valid:
                (root / f"ready-{pid}").touch()
            kind = "application/json"
        elif self.path == "/":
            if not (root / f"ready-{pid}").exists():
                (root / f"early-load-{pid}").touch()
            (root / f"load-{pid}").touch()
            payload = b"<title>Shell fixture</title><p>Owned child</p>"
            kind = "text/html"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class OwnedServer(HTTPServer):
    def service_actions(self):
        if os.getppid() != parent:
            os._exit(0)  # Fixture runner interrupted; do not orphan its child.


OwnedServer(("127.0.0.1", int(os.environ["BOOKBIND_PORT"])), Handler).serve_forever()
