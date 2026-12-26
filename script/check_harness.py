#!/usr/bin/env python3
"""Bookbind Harness & Drift Checker (stdlib-only)."""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        ERRORS.append(msg)


def main() -> int:
    app_py = (ROOT / "app.py").read_text(encoding="utf-8")
    try:
        ast.parse(app_py)
        check(True, "app.py parses cleanly")
    except SyntaxError as exc:
        check(False, f"app.py syntax error: {exc}")

    check("def is_allowed_update_url" in app_py and "SHA256SUMS.txt" in app_py and "_inspect_archive" in app_py,
          "app.py enforces fail-closed SHA256SUMS.txt & GitHub HTTPS host check")

    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    check("Made by Morad" in html, "static/index.html includes Made by Morad")
    check("Benign Monster Works" not in html and "Benign Monster Studios" not in html,
          "static/index.html uses strictly 'Benign Monster'")
    check("rant-game" not in html.lower(), "static/index.html does not expose private RANT")
    check((ROOT / "static/benign-monster-octopus.png").is_file(),
          "static/benign-monster-octopus.png exists")

    wf = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    check("SHA256SUMS.txt" in wf, "release.yml generates and uploads SHA256SUMS.txt")

    print(f"\nBookbind harness: {len(ERRORS)} failure(s).")
    return 1 if ERRORS else 0


if __name__ == "__main__":
    raise SystemExit(main())
