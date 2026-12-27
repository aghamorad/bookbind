## 1.5.5 — Lightweight macOS Update (`Bookbind-1.5.5-macos.zip` only)

- Reviewed chapter identity is carried from the list to the engine. A changed input or existing output stops the job; original chapters remain recoverable.
- Mixed-format chapters are normalized independently and validated against decoded output. A partial book with unreadable tracks requires explicit consent.
- Undo is recoverable and retains the verified merged copy, rather than deleting it. Older identity-free receipts require manual review.
- The window authenticates its own local server and does not adopt strangers. Updates are checksum-verified archive handoffs (with quarantine intact), never automatic replacement, and never downgrade a bundled install to a lightweight archive.
- Late folder scans and failed status requests cannot silently substitute another book. Long errors preserve reachable recovery controls.

### Distribution, External Dependencies & Signing Notice

- **Lightweight-only asset contract:** Matching `v1.5.4`, this release distributes **`Bookbind-1.5.5-macos.zip`** + **`SHA256SUMS.txt`** only (universal `arm64` + `x86_64` Swift window shell plus Python source, hash-pinned `requirements-qa.lock`, and UI assets, with zero bundled FFmpeg/Python binaries).
- **External local dependencies (PEP 668–safe app venv):** Requires `python3`, `ffmpeg`/`ffprobe`, and an isolated app-specific virtual environment created once with hash verification (no global `pip` and no `--break-system-packages`):
  ```bash
  brew install python3 ffmpeg
  python3 -m venv "$HOME/Library/Application Support/Bookbind/venv"
  "$HOME/Library/Application Support/Bookbind/venv/bin/pip" install --require-hashes --no-deps -r "/Applications/Bookbind.app/Contents/Resources/requirements-qa.lock"
  ```
  `Bookbind.app` discovers `~/Library/Application Support/Bookbind/venv/bin/python3` automatically under ordinary Finder `PATH` and fails honestly without auto-downloading if the environment is absent or broken.
- **Manual upgrade security notice for `v1.5.4` users:** `v1.5.4` checks `releases/latest` on launch, and its legacy in-app installer falls through checksum-fetch errors and strips macOS quarantine before auto-swapping. **Do not use `v1.5.4`'s legacy in-app install button.** Download `Bookbind-1.5.5-macos.zip` and `SHA256SUMS.txt` manually from GitHub Releases, verify with `shasum -a 256 -c SHA256SUMS.txt`, and replace the app manually. `v1.5.5` removes legacy auto-swap and hands off verified quarantined ZIPs only.
- **Signing disclosure:** This archive is an **ad-hoc signed** macOS development build (`Signature=adhoc`, `TeamIdentifier=not set`); it is **not Developer ID–signed and not Apple-notarized**. Do **not** weaken macOS security settings or bypass Gatekeeper. If you prefer a locally built copy, inspect the source repository and run `python3 app.py` or build the native wrapper with `./build/make_window.sh`.
- **Verification & held gates:** Verified with offline synthetic non-musical tests (`74/74` unit, `11/11` UI state, `7/7` harness, Finder-PATH app-venv + 3-track synthetic bind/undo regression, privacy scan `0` hits, and isolated sandboxed foreground visual/AX/lifecycle smoke). Bundled `macos-silicon` and `macos-intel` archives remain **held** pending GPLv3 §6 corresponding-source hosting for static FFmpeg, native Intel hardware verification, and Developer ID notarization. Previous `v1.5.4` remains intact for rollback.

## 1.5.2 — progress stays live while a bind is running

The job worker held the queue's lock for the whole encode. The page asks the job
list for an update once a second so it can move the progress bar, and that
question waited behind ffmpeg until the encode ended. The screen therefore sat
at "Waiting for the engine", the stage never changed, and Stop looked broken.

The lock now guards the job-table claim only. Work runs outside it, and
`task_done()` sits in a `finally` block so a failed job cannot leave the queue
unbalanced. Measured with the same three 150-second tracks: engine 1.5.1 held
`/api/jobs` for 4.2 seconds and never showed the encoding stage; 1.5.2 answered
the same poll in 1–2 ms and reported `encoding` while ffmpeg ran. The finished
7 MB M4B has all three chapter marks, the title, artist and album tags.

Housekeeping carries this engine, so its version now needs to be 1.5.2 as well.

## The catalogue search works again

**Search online catalogue** was failing on this Mac with

    CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate

which reads like a broken connection and is not one. A python.org Python on macOS
ships with **no root certificates** until its `Install Certificates.command` has
been run, and Python says nothing about that until the first https request: every
TLS connection then fails verification because there is nothing to verify against.
Bookbind's own catalogue search was the first thing on this machine to make one.

The trust store is now chosen rather than assumed — `certifi`'s bundle when it is
installed, macOS's own `/etc/ssl/cert.pem` when it is not — so the search works on
any Mac that has either, and continues to work on a Python that has been set up
properly. The failure message, if it ever comes back, now says the catalogue could
not be reached and that both fields can be filled by hand.

Verified on this Mac: `Greg Grandin` / `Empire's Workshop` returns the audiobook
from the iTunes catalogue, cover included.

### The bundle now says which version it is

Every bundled release so far reported **1.5.0** in its Info.plist, whatever it
actually carried, because the version was written by hand in the repository and the
release workflow copied that file as-is. The workflow now stamps the tag's version
into the bundle before it packages it, and the download check fails if the zip's
Info.plist disagrees with its tag.

## Drop a folder on it, and watch the run finish

Two things are new, and both are about not having to guess what Bookbind is doing.

### Drag and drop

Drag a folder of audio from the Finder onto the window and it becomes *the book's
folder* — the one the finished `.m4b` is written into, and the one the originals
are moved aside inside. Its files land in the chapter list in order.

Drag loose audio files instead and they are **added** to the list you already
have; if you have not chosen a folder yet, Bookbind works out which folder they
all live in and uses that. A dotted strip in the first card says the window takes
drops, and a veil comes up while you are holding files over it, so you can see it
has noticed you. A drop holding nothing playable says so instead of doing nothing.

The drop is caught by the app rather than by the page, because a web page is
deliberately never told where a dropped file lives — and without the real path a
dropped folder cannot become a real folder. Only file URLs are registered, so
dragging text into the title field still behaves as it always did.

### The run panel

**Make the audiobook** now opens a panel and keeps it for the life of that one run:

1. *Reading the files*, while it probes lengths and lays out the chapters.
2. *Binding the audio*, with a real percentage and the audio done out of the total.
3. *Checking the result*, as it compares the new file against what it asked for.
4. *Moving the originals aside* into `_originals`.
5. **Saved**, with the exact path the book was written to and **Show in Finder**.

**Stop** cancels the run and leaves the originals alone. **Keep running in the
background** closes the panel without stopping anything, and **Progress** on the
job in the list brings it back. **Try again** appears only after a failure or a
stop. Closing the panel never stops a run.

### Also in this version

A source that already carries a chapter track keeps it, so re-tagging a finished
`.m4b` no longer flattens thirty named chapters into one; a title typed against a
file still wins for that file, because that is a decision rather than a default.
The command line reports the real chapter count rather than the file count.

## Which build to take

Three builds of the same app. Take whichever suits the machine.

**`-macos.zip`** — 2 MB, starts instantly. Needs Python and ffmpeg installed:

    brew install python3 ffmpeg
    python3 -m pip install mutagen

**`-macos-silicon.zip`** — M-series Macs. **`-macos-intel.zip`** — everything
older. Both are around 70–100 MB and install nothing: Python and ffmpeg are
inside them, built for that architecture.

Either way: unzip, put `Bookbind.app` wherever you like, and double-click it.

**First launch.** The app is not signed or notarized, so macOS refuses a plain
double-click. Right-click `Bookbind.app` → **Open** → **Open**. After that it
launches normally.

If something is missing, the app names it and prints the command to fix it.
