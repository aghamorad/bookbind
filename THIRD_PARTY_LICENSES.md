# Third-Party Licenses & Corresponding Source Notice

## 1. Lightweight Archive (`Bookbind-<version>-macos.zip`)

The lightweight macOS archive contains only Bookbind's own Swift window shell (`build/window.swift`), Python source (`app.py`, `bookbind_cli.py`), and static UI assets. It does **not** redistribute FFmpeg, Python, PyInstaller, or Mutagen binaries; users supply their own local `python3`, `mutagen`, and `ffmpeg`/`ffprobe`.

## 2. Bundled Archives (`Bookbind-<version>-macos-{silicon,intel}.zip`)

When bundled archives are assembled, they incorporate the following pinned third-party components:

### FFmpeg & ffprobe `9.1` (Static macOS Builds by Martin Riedl)
- **License:** GNU General Public License v3.0 or later (`--enable-gpl --enable-version3`, statically linking GPL/LGPL/Apache-2.0/BSD libraries including `x264`, `x265`, `lame`, `libass`, `dav1d`, `openssl 3.6.5`, `aom`, `opus`, `vpx`, `vvenc`, `zvbi`, etc.).
- **Pinned Upstream Artifacts (verified 2026-12-27):**
  - `arm64/ffmpeg.zip`: `https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip`  
    SHA-256: `1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1`
  - `arm64/ffprobe.zip`: `https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffprobe.zip`  
    SHA-256: `6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd`
  - `amd64/ffmpeg.zip`: `https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/ffmpeg.zip`  
    SHA-256: `35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e`
  - `amd64/ffprobe.zip`: `https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/ffprobe.zip`  
    SHA-256: `41ca7b7cba7992e33f1da3f1bf54db8ec103a4d387b1bfac3162062e8b1074ad`
- **Upstream Build Metadata & Scripts:**
  - `https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/versions.txt`
  - `https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/versions.txt`
  - Build script repository: `https://git.martin-riedl.de/ffmpeg/build-script`
  - FFmpeg 9.1 source: `https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz`
- **GPLv3 §6 Corresponding-Source Distribution Gate:** Publicly redistributing bundled `ffmpeg`/`ffprobe` binaries compiled under GPLv3 requires making the exact Corresponding Source (FFmpeg `9.1` + every statically linked library version listed in `versions.txt` + build scripts) available from the same distribution channel. Until that corresponding-source archive is hosted alongside the binaries (or replaced with a self-built source-matched archive), public release of the bundled ZIPs remains held.

### Python Runtime & Pinned Build Dependencies (`requirements-build.lock`)
- **CPython 3.12 (`python-build-standalone`):** PSF License Version 2.
- **`mutagen==1.48.1`:** GNU General Public License v2.0 or later (`GPL-2.0-or-later`). Source: `https://pypi.org/project/mutagen/1.48.1/` (sdist SHA-256 `8f95637ab9f6f305cec6bd1294e197debe207998e3e068596563c74f86b0a173`).
- **`pyinstaller==6.22.3`:** GPL-2.0-or-later with the PyInstaller Bootloader Exception (allowing distribution of bundled applications).
- **`pyinstaller-hooks-contrib==2026.11`:** Apache-2.0 / GPL-2.0-or-later.
- **`altgraph==0.17.5`, `macholib==1.16.4`, `setuptools==84.2.1`:** MIT License.
- **`packaging==26.4`:** Apache-2.0 OR BSD-2-Clause.
