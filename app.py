#!/usr/bin/env python3
"""Bookbind -- merge a folder of loose audio files into one chaptered .m4b.

This is the whole program apart from its window. The .app starts it and points a
web view at it; run it by hand and any browser will do. Nothing is ever deleted:
originals are moved into an `_originals` subfolder only after the output passes
verification, and can be restored with one click. Run with:  python3 app.py
"""
import hashlib
import json
import math
import os
import platform
import plistlib
import queue
import re
import select
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
PORT = int(os.environ.get("BOOKBIND_PORT") or 8765)
ORIG = "_originals"
REPO = "aghamorad/bookbind"
SESSION = os.environ.get("BOOKBIND_SESSION") or os.urandom(32).hex()
START_PROOF = hashlib.sha256(("Bookbind readiness:" + SESSION).encode()).hexdigest()

# What a bare checkout reports. A released .app carries an Info.plist and that
# number wins, because it is the one this copy was actually cut at.
VERSION = "1.5.5"


def version():
    """The version of the copy that is running, and never a guess.

    The bundle's Info.plist is the authority, and it sits in a different place
    depending on how this copy was put together: above the server inside a
    self-contained build (the server is copied into `Contents/Resources`),
    beside it in a release, and inside the .app in a checkout. A copy with no
    plist anywhere is the bare source, and the constant above is its answer.
    """
    candidates = []
    current = HERE
    for _ in range(6):
        if current.endswith(".app"):
            candidates.append(os.path.join(current,"Contents","Info.plist"))
            break
        current=os.path.dirname(current)
    candidates.append(os.path.join(HERE,"Bookbind.app","Contents","Info.plist"))
    for candidate in candidates:
        try:
            with open(candidate, "rb") as fh:
                found = plistlib.load(fh).get("CFBundleShortVersionString")
        except Exception:
            continue
        if found and str(found).strip():
            return str(found).strip()
    return VERSION


_STABLE = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
_RELEASES = "https://github.com/" + REPO + "/releases"
_REVIEWS = {}
_REVIEW_LOCK = threading.Lock()
MAX_ARCHIVE = 650 * 1024 * 1024

def is_newer_version(remote, local):
    a, b = [str(x).removeprefix("v") for x in (remote,local)]
    return bool(re.fullmatch(_STABLE,a) and re.fullmatch(_STABLE,b)
                and tuple(map(int,a.split("."))) > tuple(map(int,b.split("."))))

def parse_sha256sums(text, asset_name):
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", asset_name):
        return None
    rows = [r.split() for r in str(text).splitlines()]
    hits = [r[0] for r in rows if len(r)==2 and r[1].removeprefix("*")==asset_name]
    return hits[0].lower() if len(hits)==1 and re.fullmatch("[a-fA-F0-9]{64}",hits[0]) else None

def is_allowed_update_url(url):
    return bool(re.fullmatch(re.escape(_RELEASES) + r"/download/v" + _STABLE
        + r"/(?:Bookbind-" + _STABLE + r"-macos(?:-(?:silicon|intel|universal))?\.zip|SHA256SUMS\.txt)", str(url)))

def is_bundled_install():
    """True when this copy is a standalone build carrying its own engine and ffmpeg."""
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        return True
    roots = [HERE, os.path.dirname(HERE)]
    cur = os.path.abspath(HERE)
    for _ in range(5):
        if cur.endswith(".app"):
            roots.append(os.path.join(cur, "Contents", "Resources"))
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    for root in roots:
        for name in ("BookbindServer", "ffmpeg"):
            if os.path.isfile(os.path.join(root, "bin", name)):
                return True
    return False

def select_macos_asset(assets, machine=None, tag=None, bundled=None):
    arch = {"arm64":"silicon","aarch64":"silicon","x86_64":"intel","amd64":"intel"}.get((machine or platform.machine()).lower())
    if not arch or not re.fullmatch("v"+_STABLE,str(tag)): return None,None,None
    if bundled is None: bundled = is_bundled_install()
    base = _RELEASES+"/download/"+tag+"/"
    def exact(name):
        urls = [x.get("browser_download_url") for x in assets if isinstance(x,dict) and x.get("name")==name]
        return urls[0] if urls==[base+name] else None
    candidates = [f"Bookbind-{tag[1:]}-macos-{arch}.zip", f"Bookbind-{tag[1:]}-macos-universal.zip"]
    if not bundled:
        candidates.append(f"Bookbind-{tag[1:]}-macos.zip")
    sums = exact("SHA256SUMS.txt")
    for name in candidates:
        url = exact(name)
        if url:
            return (name, url, sums)
    return None, None, None

def _release_fetch(url, limit, sink=None, method="GET"):
    """Permit only owner metadata or a pinned download start, and bounded trusted redirects."""
    api="https://api.github.com/repos/"+REPO+"/releases/latest"
    latest=_RELEASES+"/latest"
    if url not in (latest,api) and not is_allowed_update_url(url):
        raise ValueError("Unexpected release URL.")
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            u=urllib.parse.urlsplit(newurl)
            ok=(url==latest and re.fullmatch(re.escape(_RELEASES)+"/tag/v"+_STABLE,newurl)) or (
                is_allowed_update_url(url) and u.scheme=="https" and u.netloc in
                ("objects.githubusercontent.com","release-assets.githubusercontent.com") and not u.fragment)
            if not ok: raise ValueError("Unexpected release redirect.")
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    opener=urllib.request.build_opener(urllib.request.HTTPSHandler(context=trusting_context()),Redirect())
    req=urllib.request.Request(url,method=method,headers={"User-Agent":"Bookbind","Accept":"application/vnd.github+json" if url==api else "*/*"})
    with opener.open(req,timeout=30) as resp:
        if resp.status!=200: raise ValueError("Release host returned an error.")
        if method=="HEAD": return resp.geturl()
        total=0; result=bytearray(); digest=hashlib.sha256()
        while True:
            data=resp.read(min(1024*1024,limit-total+1))
            if not data: break
            total+=len(data)
            if total>limit: raise ValueError("Release download exceeded the size limit.")
            if sink: sink.write(data); digest.update(data)
            else: result.extend(data)
        return digest.hexdigest() if sink else bytes(result)

def check_self_update():
    cur=version(); base={"currentVersion":cur,"latestVersion":cur,"updateAvailable":False,"canSelfReplace":False,"releaseUrl":_RELEASES+"/latest"}
    try:
        sums_text = None
        try:
            data=json.loads(_release_fetch("https://api.github.com/repos/"+REPO+"/releases/latest",1024*1024))
        except (OSError,ValueError):
            url=_release_fetch(_RELEASES+"/latest",0,method="HEAD")
            if not re.fullmatch(re.escape(_RELEASES)+"/tag/v"+_STABLE,url): raise ValueError("Unknown release.")
            tag=url.rsplit("/",1)[1]
            base.update(latestVersion=tag[1:], releaseUrl=_RELEASES+"/tag/"+tag)
            if not is_newer_version(tag,cur): return base
            sums_url = _RELEASES+"/download/"+tag+"/SHA256SUMS.txt"
            sums_text = _release_fetch(sums_url, 256*1024).decode()
            v = tag[1:]
            all_names = (
                f"Bookbind-{v}-macos-silicon.zip",
                f"Bookbind-{v}-macos-intel.zip",
                f"Bookbind-{v}-macos-universal.zip",
                f"Bookbind-{v}-macos.zip",
            )
            rows = [r.split() for r in sums_text.splitlines()]
            discovered = ["SHA256SUMS.txt"]
            for n in all_names:
                mentions = [r for r in rows if len(r) == 2 and r[1].removeprefix("*") == n]
                if not mentions:
                    continue
                if not parse_sha256sums(sums_text, n):
                    raise ValueError("Missing or ambiguous checksum for this Mac.")
                discovered.append(n)
            data={"tag_name":tag,"assets":[{"name":n,"browser_download_url":_RELEASES+"/download/"+tag+"/"+n} for n in discovered]}
        tag=data.get("tag_name","")
        if data.get("draft") or data.get("prerelease") or not re.fullmatch("v"+_STABLE,tag): raise ValueError("No stable release.")
        base.update(latestVersion=tag[1:], releaseUrl=_RELEASES+"/tag/"+tag)
        if not is_newer_version(tag,cur): return base
        name,url,sums=select_macos_asset(data.get("assets",[]),tag=tag)
        if not url or not sums: raise ValueError("Missing supported archive or SHA256SUMS.txt.")
        if sums_text is None:
            sums_text = _release_fetch(sums,256*1024).decode()
        digest=parse_sha256sums(sums_text,name)
        if not digest: raise ValueError("Missing or ambiguous checksum for this Mac.")
        ticket=uuid.uuid4().hex
        with _REVIEW_LOCK:
            _REVIEWS.clear()
            _REVIEWS[ticket]=(name,url,digest,tag,time.monotonic()+900)
        return dict(base,updateAvailable=True,assetName=name,reviewId=ticket)
    except Exception:
        return dict(base,error="Could not verify the current release. Your installed app is unchanged.")

def _inspect_archive(path,tag):
    import zipfile
    with zipfile.ZipFile(path) as z:
        info=z.getinfo("Bookbind.app/Contents/Info.plist")
        exe="Bookbind.app/Contents/MacOS/Bookbind"
        names=z.namelist()
        if info.file_size>1024*1024 or len(names)!=len(set(names)) or exe not in names:
            raise ValueError("Unexpected app archive.")
        for n in names:
            if not n.startswith("Bookbind.app/") or ".." in n.split("/") or "\\" in n:
                raise ValueError("Unexpected package entry.")
        with z.open(info) as f: p=plistlib.loads(f.read(1024*1024+1))
        if (p.get("CFBundleIdentifier"),p.get("CFBundleExecutable"),p.get("CFBundleShortVersionString")) != ("local.morad.bookbind","Bookbind",tag[1:]):
            raise ValueError("App identity or version differs from the reviewed release.")

def install_self_update(review_id=None):
    with _REVIEW_LOCK:
        reviewed=_REVIEWS.pop(review_id,None) if isinstance(review_id,str) else None
    if not reviewed or reviewed[-1]<time.monotonic():
        return False,False,"Check for updates again before downloading.",None
    name,url,digest,tag,_=reviewed; folder=None
    try:
        folder=tempfile.mkdtemp(prefix="Bookbind Update ",dir=os.path.expanduser("~/Downloads"))
        target=os.path.join(folder,name)
        with open(target,"xb") as f: actual=_release_fetch(url,MAX_ARCHIVE,sink=f)
        if actual!=digest: raise ValueError("The archive does not match the reviewed checksum.")
        _inspect_archive(target,tag)
        subprocess.run(["/usr/bin/xattr","-w","com.apple.quarantine",f"0083;{int(time.time()):x};Bookbind;{uuid.uuid4()}",target],check=True,capture_output=True,timeout=10)
        return True,False,"Verified archive saved in Downloads/"+os.path.basename(folder)+". Open it in Finder when ready. Your installed app has not changed.",None
    except Exception:
        if folder: shutil.rmtree(folder,ignore_errors=True)
        return False,False,"Could not verify and save this update. Nothing was installed.",_RELEASES+"/tag/"+tag


AUDIO_EXT = {".mp3", ".m4a", ".m4b", ".aac", ".flac", ".opus", ".wav", ".ogg", ".wma"}
AAC_EXT = {".m4a", ".m4b", ".aac"}
IMAGE_EXT = {".jpg", ".jpeg", ".png"}
SKIP_EXT = {".aa", ".aax"}                     # Audible-encrypted, needs keys we do not have

from mutagen import File as MFile


# ---------------------------------------------------------------- audio helpers

def natkey(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def scan_audio(root):
    """Every audio file under root, ignoring mac metadata and our own folders."""
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".") and d != ORIG
                  and d != "__MACOSX"]
        for f in sorted(fns):
            if f.startswith("._") or f.startswith("."):
                continue
            if os.path.splitext(f)[1].lower() in AUDIO_EXT:
                out.append(os.path.join(dp, f))
    return sorted(out, key=lambda p: natkey(os.path.relpath(p, root)))


def find_locked(root):
    """Audible's encrypted .aa under root. They hold audio we cannot read, so a
    folder containing them is a folder with a piece missing -- see build_plan."""
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".") and d != ORIG
                  and d != "__MACOSX"]
        for f in sorted(fns):
            if not f.startswith(("._", ".")) and \
                    os.path.splitext(f)[1].lower() in SKIP_EXT:
                out.append(os.path.relpath(os.path.join(dp, f), root))
    return out


def source_files(folder, chosen=None):
    """The files a job will actually use, in scan order.

    What was chosen wins. Otherwise it is the folder's own audio minus anything
    that is a finished book in its own right: an .m4b sitting beside the tracks
    is the book, not a chapter of one. That is the same rule the file list
    applies, and it has to live in one place -- a folder holding a completed
    book plus the tracks it was built from would otherwise merge the book into
    itself. Adding an .m4b by hand still works; it just cannot be the default.
    """
    if chosen:
        return list(chosen)
    return [f for f in scan_audio(folder)
            if os.path.splitext(f)[1].lower() != ".m4b"]


def probe(fp):
    """(seconds, bitrate, sample_rate, channels) -- None entries when unknown."""
    try:
        i = MFile(fp).info
        return (getattr(i, "length", None), getattr(i, "bitrate", None),
                getattr(i, "sample_rate", None), getattr(i, "channels", None))
    except Exception:
        return (None, None, None, None)


def duration(fp):
    return probe(fp)[0]


def order_files(files, root, method="auto"):
    """Track/disc tags win when every file carries a number; else natural path order."""
    if method == "path":
        return files, "path"
    tagged = []
    for f in files:
        t = d = None
        try:
            a = MFile(f, easy=True)
            t = (a.get("tracknumber") or [None])[0]
            d = (a.get("discnumber") or [None])[0]
            t = int(str(t).split("/")[0]) if t else None
            d = int(str(d).split("/")[0]) if d else 1
        except Exception:
            t = None
        tagged.append((d or 1, t, f))
    if all(t is not None for _, t, _ in tagged):
        if len({(d,t) for d, t, _ in tagged}) == len(tagged):
            return [f for _, _, f in sorted(tagged, key=lambda r: (r[0], r[1]))], "tags"
    return files, "path"


def first_tag(fp, key):
    try:
        v = (MFile(fp, easy=True).get(key) or [None])[0]
    except Exception:
        return None
    if not v or re.search(r"unknown|various|^[\W_]*$", str(v), re.I):
        return None
    return str(v).strip()


def file_row(path, base=None):
    """One line of the file list: what the page needs to show a track and let
    somebody reorder it. `base` is the folder it is displayed relative to."""
    witness = identity(path)
    secs = duration(path) or 0.0
    return {"path": path, "identity": [str(i) for i in witness],
            "rel": os.path.relpath(path, base) if base else os.path.basename(path),
            "name": os.path.basename(path), "secs": round(secs, 2),
            "size": os.path.getsize(path), "title": first_tag(path, "title") or "",
            "track": first_tag(path, "tracknumber") or ""}


# ------------------------------------------------------------- catalogue lookup

def trusting_context():
    """A TLS context that actually has roots in it.

    A python.org Python on macOS ships with no root certificates until its
    "Install Certificates.command" has been run, and nothing says so until the
    first https request: urllib then fails with CERTIFICATE_VERIFY_FAILED —
    "unable to get local issuer certificate" — which reads like a broken network
    rather than an empty trust store. That is exactly what the catalogue search
    showed on this Mac.

    So the bundle is named rather than assumed: certifi's copy when it is
    installed (it is, beside this interpreter's site-packages), and macOS's own
    /etc/ssl/cert.pem when it is not. If neither exists the interpreter's default
    is kept, because a context with no roots at all would fail later and less
    clearly.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    for path in ("/etc/ssl/cert.pem", "/usr/local/etc/openssl/cert.pem",
                 "/opt/homebrew/etc/openssl@3/cert.pem"):
        if os.path.exists(path):
            try:
                return ssl.create_default_context(cafile=path)
            except Exception:
                continue
    return ssl.create_default_context()


def itunes_search(author, title, limit=12):
    terms = [t for t in (author, title) if t]
    if not terms:
        return []
    q = urllib.parse.urlencode({"term": " ".join(terms), "media": "audiobook",
                                "entity": "audiobook", "limit": limit, "country": "us"})
    req = urllib.request.Request("https://itunes.apple.com/search?" + q,
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20, context=trusting_context()) as r:
        data = json.load(r)
    out = []
    for c in data.get("results", []):
        art = (c.get("artistName") or "").strip()
        parts = [p.strip() for p in re.split(r"[,/&]| - ", art) if p.strip()]
        out.append({
            "title": c.get("collectionName") or "",
            "author": parts[0] if parts else art,
            "narrator": ", ".join(parts[1:]) if len(parts) > 1 else "",
            "year": (c.get("releaseDate") or "")[:4],
            "cover": (c.get("artworkUrl100") or "").replace("100x100bb", "1200x1200bb"),
            "narrator_note": "catalogue lists", "source": "iTunes",
        })
    return out


def fetch_cover(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30, context=trusting_context()) as r:
        blob = r.read()
    tmp = dest + ".dl"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    # normalise to jpeg -- an h264 or odd png in attached_pic trips the muxer
    r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", tmp,
                        "-frames:v", "1", "-q:v", "3", dest],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(dest):
        os.replace(tmp, dest)
    elif os.path.exists(tmp):
        os.remove(tmp)
    return dest


# ------------------------------------------------------------------ build steps

def inside(path, folder):
    return os.path.commonpath([os.path.abspath(path), os.path.abspath(folder)]) \
        == os.path.abspath(folder)


def identity(path):
    import stat
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file: " + os.path.basename(path))
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def source_ids(paths):
    facts = {f: identity(f) for f in paths}
    if len({tuple(v[:2]) for v in facts.values()}) != len(paths):
        raise ValueError("the same source was selected twice")
    return facts


def check_sources(plan):
    if (source_ids(plan["files"]) != plan["identities"]
            or directory_id(plan["folder"]) != plan["directory_id"]):
        raise ValueError("the book folder or a chapter changed; review it again")


def directory_id(path):
    st = os.stat(path)
    return [st.st_dev, st.st_ino]


def build_plan(folder, author, title, year, narrator, cover_path, order_method="auto",
               bitrate_kbps=None, files=None, titles=None, skip_locked=False, reviewed=None):
    """Everything the encoder needs, or an error string explaining what is wrong.

    Hand it `files` and those are the sources, in that order, whatever order they
    were given in -- the page lets a track be dropped or the chapters resequenced.
    Leave them out and the folder is scanned instead, which is what asking for a
    folder on its own does.

    One file is a job like any other: nothing needs merging, so what comes back is
    that file retagged, with the cover and the chapter list written into it.
    """
    chosen = [os.path.abspath(os.path.expanduser(f)) for f in (files or [])]
    titles = {os.path.abspath(os.path.expanduser(k)): v.strip()
              for k, v in (titles or {}).items() if (v or "").strip()}

    folder = os.path.abspath(os.path.expanduser(folder)) if folder else ""
    if chosen and not folder:
        # Nobody named a folder, so it is whatever holds the files -- that is where
        # the book goes and where the originals are moved to. Files gathered off
        # several volumes have no such folder, and merging across them is not
        # something to guess at.
        folder = os.path.commonpath([os.path.dirname(f) for f in chosen])
        if folder == os.path.sep:
            return None, "those files are not all in one folder -- choose the folder first"
    if not os.path.isdir(folder):
        return None, "that folder does not exist"

    gone = [os.path.basename(f) for f in chosen if not os.path.isfile(f)]
    if gone:
        return None, "these files are not there any more: " + ", ".join(gone[:4])
    files = source_files(folder, chosen)
    if not files:
        return None, "no audio files in that folder"

    # An encrypted Audible file is audio you own and Bookbind cannot read, so a
    # folder holding one is missing part of its book. Refusing is the honest
    # answer: merging the readable files would quietly hand back an abridged
    # copy. Naming the files by hand is a decision, not an accident, so that
    # case is left alone.
    if not chosen or reviewed is not None:
        locked = find_locked(folder)
        if locked and not skip_locked:
            return None, ("encrypted Audible source, needs keys: "
                          + ", ".join(locked[:4])
                          + (f" (+{len(locked)-4} more)" if len(locked) > 4 else "")
                          + " -- pass --ignore-locked to merge the rest anyway")

    exts = {os.path.splitext(f)[1].lower() for f in files}
    if exts & SKIP_EXT:
        return None, f"encrypted Audible source ({', '.join(sorted(exts & SKIP_EXT))}) needs keys"
    # a partial output from an earlier attempt is an audio file sitting in the same
    # folder; it must never be picked up as one of its own sources
    out_dir = folder
    out_name = safe_name(author, title, year) + ".m4b"
    out = os.path.join(out_dir, out_name)
    files = [f for f in files if os.path.abspath(f) != os.path.abspath(out)]
    if not files:
        return None, ("the only audio here is the book this job would write -- "
                      "rename the output, or move that file aside first")

    if not author or not title:
        return None, "author and title are both required to name the file"

    try:
        # Alias roots (e.g. /tmp on macOS) are fine; linked children are not.
        for f in files:
            if any(c in f for c in ("\r", "\n")):
                raise ValueError("rename tracks with newlines before binding")
            if inside(f, folder):
                rel = os.path.relpath(f, folder)
                if (os.path.realpath(f) != os.path.join(os.path.realpath(folder), rel)
                        or rel.split(os.sep)[0] == ORIG):
                    raise ValueError("archive entries and linked tracks are not sources")
            if os.path.splitext(f)[1].lower() not in AUDIO_EXT:
                raise ValueError("not a supported audio file: " + os.path.basename(f))
        ids = source_ids(files)
        if reviewed is not None and reviewed != {k:[str(i) for i in v] for k,v in ids.items()}:
            raise ValueError("the reviewed chapters changed; rescan the folder and choose them again")
        dir_id = directory_id(folder)
    except (OSError, ValueError) as e:
        return None, str(e)
    # every source must be readable before we commit to a long encode
    bad, total, params = [], 0.0, set()
    durs = {}
    max_bitrate = 0
    for f in files:
        secs, br, sr, ch = probe(f)
        if not secs or secs <= 0:
            bad.append(os.path.basename(f))
            continue
        total += secs
        durs[os.path.abspath(f)] = secs
        params.add((sr, ch))
        max_bitrate = max(max_bitrate, br or 0)
    if bad:
        return None, ("these files could not be read: " + ", ".join(bad[:4])
                      + (f" (+{len(bad)-4} more)" if len(bad) > 4 else ""))

    ordered, how = (chosen, "you chose") if chosen else order_files(files, folder, order_method)
    ordered = [f for f in ordered if os.path.abspath(f) != os.path.abspath(out)]

    skip_cover = cover_path is False
    if not cover_path and not skip_cover:
        for c in ("cover.jpg", "folder.jpg", "Cover.jpg", "cover.png", "folder.png"):
            p = os.path.join(folder, c)
            if os.path.exists(p):
                cover_path = p
                break
    if not cover_path and not skip_cover:
        imgs = [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                if os.path.splitext(f)[1].lower() in IMAGE_EXT]
        cover_path = imgs[0] if imgs else None

    # The chapter list for the finished book, laid out on the merged timeline. A
    # source that already carries a chapter track keeps it: re-tagging a finished
    # .m4b must not flatten thirty named chapters into one. A title typed against
    # a file still wins for that file, since that is a decision, not a default.
    chapter_list, cur = [], 0.0
    # Inspect eligible AAC stream parameters and chapter metadata together.
    # Retain only the first stream shape, not a second list of all chapters.
    inspect_aac = exts <= AAC_EXT and len(params) == 1
    lossless = inspect_aac
    first_shape = None
    for f in ordered:
        d = durs.get(os.path.abspath(f), 0.0)
        typed = titles.get(os.path.abspath(f))
        if inspect_aac:
            shape, subs, presentation = aac_plan_metadata(f, chapters=not typed)
            if presentation is not None:
                # The MP4 edit list trims encoder priming/padding. Chapters and
                # seeks follow its presentation timeline, not padded frame count.
                total += presentation - d
                d = presentation
            if first_shape is None:
                first_shape = shape
            lossless = lossless and shape.get("codec_name") == "aac" and shape == first_shape
        else:
            subs = [] if typed else source_chapters(f)
        if subs:
            for j, (s, e, t) in enumerate(subs):
                s = max(0.0, min(s, d))
                e = d if j == len(subs) - 1 else max(s, min(e, d))
                chapter_list.append((cur + s, cur + e, t))
            # a source whose chapter track stops short of its own end would leave
            # a silent hole in the book; the last chapter runs to the file's end
            if chapter_list and chapter_list[-1][1] < cur + d:
                chapter_list[-1] = (chapter_list[-1][0], cur + d,
                                    chapter_list[-1][2])
        else:
            chapter_list.append((cur, cur + d, typed or default_label(f)))
        cur += d

    normalize = len(ordered) > 1 and not lossless
    channels = min(2, max(ch or 2 for sr, ch in params))
    br = None
    if not lossless:
        br = int(bitrate_kbps) * 1000 if bitrate_kbps else (max_bitrate or 64000)
        br = max(64000, min(br, 160000))

    free = shutil.disk_usage(out_dir).free
    need = total * ((br or 128000) / 8) * 1.15
    estimate = need
    if normalize:
        need += total * 48000 * channels * 4 * 1.15  # maximum space for temporary lossless PCM
    if free < need:
        return None, (f"not enough space: need about {need/1e9:.1f} GB, "
                      f"{free/1e9:.1f} GB free")

    return dict(folder=folder, identities=ids, directory_id=dir_id, files=ordered, out=out, out_name=out_name,
                total_secs=total, normalize=normalize, channels=channels, lossless=lossless, bitrate=br, order=how,
                author=author, title=title, year=str(year or ""),
                narrator=narrator or "", cover=cover_path, titles=titles,
                skip_cover=skip_cover, chapters=chapter_list, n=len(ordered), n_chapters=len(chapter_list),
                est_bytes=int(estimate), peak_bytes=int(need)), None


def safe_name(author, title, year):
    def clean(s):
        s = (s or "").strip()
        # a colon is nearly always "Title: Subtitle", so keep the space the
        # colon was holding instead of collapsing it into a bare dash
        s = re.sub(r":\s+", " - ", s)
        s = re.sub(r"[/\\:*?\"<>|]", "-", s)
        return re.sub(r"\s+", " ", s).strip(" .")
    base = f"{clean(author)}, {clean(title)}"
    if str(year or "").strip():
        base += f" ({clean(str(year))})"
    return base


def write_concat(files, path):
    with open(path, "w", encoding="utf-8") as fh:
        for f in files:
            fh.write("file '" + f.replace("'", "'\\''") + "'\n")


def default_label(fp):
    """What a chapter is called when nothing else names it: its own file name."""
    label = os.path.splitext(os.path.basename(fp))[0]
    return re.sub(r"^\s*\d{1,3}\s*[-_.)\]]\s*", "", label).strip() or label


def aac_plan_metadata(fp, chapters):
    """Read the actual stream shape and, when needed, chapter tags in one child."""
    fields = ("stream=codec_name,profile,sample_rate,channels,channel_layout,"
              "extradata_hash,start_time,duration:format=start_time,duration")
    if chapters:
        fields += ":chapter=start_time,end_time:chapter_tags=title"
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                             "-show_entries", fields, "-show_data_hash", "sha256",
                             "-of", "json", fp], capture_output=True)
    if result.returncode:
        # Never copy an unproven stream, or lose chapters because a combined read failed.
        return {}, source_chapters(fp) if chapters else [], None
    data = json.loads(result.stdout or b"{}")
    streams = data.get("streams", [])
    stream = streams[0] if streams else {}
    container = data.get("format") or {}
    # Only use a known, zero-origin AAC/MP4 presentation with matching container
    # and audio duration. Raw ADTS, unknown values and unrelated video tails
    # retain the previous conservative duration. Timing is not codec identity.
    start = stream.pop("start_time", None)
    duration = stream.pop("duration", None)
    presentation = None
    if stream.get("codec_name") == "aac" and os.path.splitext(fp)[1].lower() in {".m4a", ".m4b"}:
        try:
            seconds = float(duration)
            if (float(start) == float(container["start_time"]) == 0
                    and math.isfinite(seconds) and seconds > 0
                    and seconds == float(container["duration"])):
                presentation = seconds
        except (KeyError, TypeError, ValueError):
            pass
    return stream, _chapter_rows(data.get("chapters", [])), presentation


def source_chapters(fp):
    """(start, end, title) for a file that already carries a chapter track.

    Only the containers that can hold one are asked, so a folder of mp3 parts
    does not pay a probe per file for a track that cannot be there.
    """
    if os.path.splitext(fp)[1].lower() not in {".m4a", ".m4b", ".mp4", ".aac"}:
        return []
    r = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", fp],
                       capture_output=True, text=True)
    try:
        raw = json.loads(r.stdout).get("chapters", [])
    except Exception:
        return []
    return _chapter_rows(raw)


def _chapter_rows(raw):
    out = []
    for c in raw:
        try:
            s, e = float(c["start_time"]), float(c["end_time"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append((s, e, (c.get("tags") or {}).get("title") or ""))
    return out


def write_chapters(plan, path):
    def escaped(value):
        return "".join(("\\" + c if c in "\\=;#\n" else c) for c in str(value))
    meta = [";FFMETADATA1", "title="+escaped(plan["title"]), "artist="+escaped(plan["author"]),
            "album="+escaped(plan["title"])]
    if plan["year"]:
        meta.append("date="+escaped(plan["year"]))
    if plan["narrator"]:
        meta += ["composer="+escaped(plan["narrator"]), "comment=Narrated by "+escaped(plan["narrator"])]
    meta += ["genre=Audiobook", "media_type=2"]
    for start, end, label in plan["chapters"]:
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}",
                 f"END={int(end * 1000)}", "title="+escaped((label or "").strip() or "Chapter")]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(meta) + "\n")


def ffmpeg_command(plan, concat, chapters, out):
    # every -i must come before the output options: an -i placed after -map_metadata
    # makes ffmpeg bind that option to the wrong input and it refuses to run
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-progress", "pipe:1", "-nostats",
           "-f", "concat", "-safe", "0", "-i", concat, "-i", chapters]
    if plan["cover"] or plan.get("normalize"):
        cmd += ["-i", plan["cover"] or plan["files"][0]]
    cmd += ["-map_metadata", "1", "-map_chapters", "1", "-dn", "-sn", "-map", "0:a"]
    if plan["cover"]:
        cmd += ["-map", "2:v:0"]
    elif plan.get("normalize") and not plan.get("skip_cover"):
        cmd += ["-map", "2:v:0?"]  # PCM has no artwork. Use original first track.
    elif not plan.get("skip_cover"):
        cmd += ["-map", "0:v:0?"]           # keep cover art already in the sources
    cmd += ["-c:v", "mjpeg", "-disposition:v:0", "attached_pic"]
    cmd += ["-c:a", "copy"] if plan["lossless"] else ["-c:a", "aac", "-b:a", str(plan["bitrate"])]
    cmd += ["-movflags", "+faststart", out]
    return cmd


# ------------------------------------------------------------------ verification

def ffprobe_duration(fp):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", fp], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def count_chapters(fp):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", fp],
                       capture_output=True, text=True)
    try:
        return len(json.loads(r.stdout).get("chapters", []))
    except Exception:
        return 0


def has_attached_pic(fp):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v",
                        "-show_entries", "stream_disposition=attached_pic",
                        "-of", "csv=p=0", fp], capture_output=True, text=True)
    return "1" in r.stdout


def decodes(fp, start=None, length=12):
    """Decode a slice to nowhere -- catches a truncated or malformed file."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-t", str(length), "-i", fp, "-f", "null", "-"]
    return subprocess.run(cmd, capture_output=True, text=True).returncode == 0


def checked_process(cmd, cancel=None):
    """Wait without retaining media output; cancellation also interrupts verification."""
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as proc:
        while True:
            if cancel is not None and cancel.is_set():
                proc.kill()
                proc.wait()
                raise InterruptedError("stopped; originals untouched")
            try:
                return proc.wait(timeout=.10) == 0
            except subprocess.TimeoutExpired:
                continue


def verify(plan, out, cancel=None):
    """Read the finished file back and prove it against what went in."""
    checks, dur = [], ffprobe_duration(out)
    if dur <= 0:
        return False, [("readable", False, "the file could not be opened")]
    # Container duration also includes chapter metadata. Independently decode
    # the actual audio, and check its stream duration rather than its chapter tail.
    a = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                        "-show_entries", "stream=duration", "-of", "csv=p=0", out],
                       capture_output=True, text=True)
    try:
        dur = float(a.stdout.strip())
    except ValueError:
        dur = 0
    checks.append(("duration", abs(dur - plan["total_secs"]) <= max(0.10, min(2.0, plan["n"] * 0.060)),
                   f"{dur/3600:.2f}h out vs {plan['total_secs']/3600:.2f}h in"))
    actual = source_chapters(out)
    ch = len(actual)
    same_chapters = ch == len(plan["chapters"]) and all(
        abs(s1-s2) <= .075 and abs(e1-e2) <= .075 and
        (name1.strip() or "Chapter") == name2
        for (s1,e1,name1),(s2,e2,name2) in zip(plan["chapters"], actual))
    checks.append(("chapters", ch == plan["n_chapters"] and same_chapters,
                   f"{ch} chapters for {plan['n_chapters']} expected"))
    checks.append(("audio decodes", checked_process(["ffmpeg","-nostdin","-v","error","-xerror",
                   "-i",out,"-map","0:a:0","-f","null","-"], cancel), "entire audio stream"))
    try:
        a = MFile(out, easy=True)
        got = (a.get("artist") or [""])[0]
        checks.append(("tags", got == plan["author"] and (a.get("title") or [""])[0] == plan["title"], f"artist tag = {got!r}"))
    except Exception:
        checks.append(("tags", False, "no readable tags"))
    # cover art is only a promise when we had one to embed -- a book with no
    # cover anywhere is a perfectly good book and must not fail the gate
    try:
        art = has_attached_pic(out)
        checks.append(("cover art", art or not plan["cover"],
                       "embedded" if art else
                       ("MISSING" if plan["cover"] else "none available")))
    except Exception:
        checks.append(("cover art", not plan["cover"], "could not verify artwork"))
    return all(c[1] for c in checks), checks


# ------------------------------------------------------------------- job engine

JOBS, JOBS_LOCK = {}, threading.Lock()
QUEUE = queue.Queue()
WORKERS = 2


class Job:
    def __init__(self, plan):
        self.id = uuid.uuid4().hex[:12]
        self.plan = plan
        self.state = "queued"
        self.pct = 0.0
        self.note = ""
        self.log = []
        self.checks = []
        self.out = plan["out"]
        self.manifest = None
        self.cancel = threading.Event()
        self.proc = None
        self.t0 = None
        self.t1 = None

    def say(self, msg):
        self.log.append(msg)
        del self.log[:-200]


def checked_path(base, rel):
    if (not isinstance(rel, str) or os.path.isabs(rel)
            or any(bit in ("", ".", "..") for bit in rel.split(os.sep))):
        raise ValueError("invalid recovery path")
    path = os.path.join(base, rel)
    if os.path.realpath(path) != os.path.join(os.path.realpath(base), rel):
        raise ValueError("linked recovery path; inspect the folder manually")
    return path


def move_exclusive(source, target, expected):
    """Same-volume, no-replace rename. Don't fall back to copy/delete."""
    import ctypes
    if identity(source) != expected:
        raise ValueError("file changed: " + os.path.basename(source))
    system = platform.system()
    libc = ctypes.CDLL(None, use_errno=True)
    if system == "Darwin":
        rc = libc.renamex_np(os.fsencode(source), os.fsencode(target), 4)  # RENAME_EXCL
    elif system == "Linux" and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    else:
        raise RuntimeError("no safe exclusive move on this platform")
    if rc:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), os.path.basename(target))
    if identity(target) != expected:
        raise ValueError("file changed during move; retained, inspect recovery paths")


def build_receipt(plan, job_id, partial):
    rows = []
    for f in plan["files"]:
        if not inside(f, plan["folder"]):
            continue  # explicit extra tracks may be read, never automatically moved
        rel = os.path.relpath(f, plan["folder"])
        archived = os.path.join(ORIG, job_id, rel)
        dest = checked_path(plan["folder"], archived)
        if os.path.lexists(dest):
            raise FileExistsError("archive entry already exists")
        rows.append({"from": rel, "to": archived, "identity": plan["identities"][f]})
    return {"schema": 2, "id": job_id, "folder_id": plan["directory_id"],
            "output": plan["out_name"], "output_id": identity(partial), "moved": rows}


def publish_book(job, plan, partial):
    """Record all locations before the first move. Interrupted restores can resume."""
    import fcntl
    base = plan["folder"]
    fd = os.open(base, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        check_sources(plan)
        if job.cancel.is_set():
            raise InterruptedError("stopped; originals untouched")
        if os.path.lexists(plan["out"]):
            raise FileExistsError("a book with that name already exists; choose a different title")
        receipt = build_receipt(plan, job.id, partial) if plan.get("move", True) else None
        job.state = "moving originals" if receipt else "publishing"
        if receipt is not None:
            dest = os.path.join(base, ".bookbind-" + job.id + ".json")
            # Write privately, fsync, then publish the complete record atomically.
            tmp = os.path.join(os.path.dirname(partial), "receipt.json")
            with open(tmp, "x", encoding="utf-8") as fh:
                json.dump(receipt, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            move_exclusive(tmp, dest, identity(tmp))
            job.manifest = dest
        move_exclusive(partial, plan["out"], identity(partial))
        if receipt is not None:
            job.state = "moving originals"
            for row in receipt["moved"]:
                src, dst = (checked_path(base, row[k]) for k in ("from", "to"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                move_exclusive(src, dst, row["identity"])
        return len(receipt["moved"]) if receipt else 0
    finally:
        os.close(fd)


def run_job(job):
    plan = job.plan
    job.state, job.t0 = "encoding", time.time()
    scratch = None
    try:
        check_sources(plan)
        if os.path.lexists(plan["out"]):
            raise FileExistsError("a book with that name already exists; choose a different title")
        if job.cancel.is_set():
            raise InterruptedError("stopped; originals untouched")
        scratch = tempfile.TemporaryDirectory(prefix=".bookbind-work-", dir=plan["folder"])
        concat = os.path.join(scratch.name, "inputs.txt")
        chapters = os.path.join(scratch.name, "chapters.txt")
        partial = os.path.join(scratch.name, "verified.m4b")
        if plan["cover"]:
            cpath = os.path.join(scratch.name, "cover.jpg")
            fetch_cover(plan["cover"], cpath) if plan["cover"].startswith("http") else shutil.copyfile(plan["cover"], cpath)
            plan = dict(plan, cover=cpath)

        inputs = plan["files"]
        if plan.get("normalize"):
            # concat demuxing mixed codecs interprets later bytes as the first
            # codec. Decode each independently to a consistent lossless stream.
            inputs = []
            job.say("preparing mixed sources as temporary 48 kHz lossless audio")
            for idx, f in enumerate(plan["files"]):
                staged = os.path.join(scratch.name, str(idx) + ".flac")
                if not checked_process(["ffmpeg","-nostdin","-v","error","-xerror","-i",f,
                                        "-map","0:a:0","-vn","-sn","-dn","-map_metadata","-1",
                                        "-ar","48000","-ac",str(plan["channels"]),"-c:a","flac",staged], job.cancel):
                    raise ValueError("could not decode chapter: " + os.path.basename(f))
                inputs.append(staged)
        write_concat(inputs, concat)
        write_chapters(plan, chapters)
        job.say(f"encoding {plan['n']} files, {plan['total_secs']/3600:.2f} h "
                f"({plan['order']} order, {'copy' if plan['lossless'] else str(plan['bitrate']//1000)+'k aac'})")

        cmd = ffmpeg_command(plan, concat, chapters, partial)
        # One drained pipe, not an unread stderr that can stall a noisy encoder.
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors="replace", bufsize=1) as proc:
            job.proc = proc
            if job.cancel.is_set():
                proc.kill()
            err = ""
            for line in proc.stdout:
                k, _, v = line.strip().partition("=")
                if k == "out_time_us":
                    try:
                        job.pct = min(99.0, int(v)/1e6 / plan["total_secs"] * 100)
                    except ValueError:
                        pass
                elif not _:
                    err = (err + " " + line.strip())[-600:]
            proc.wait()
        if job.cancel.is_set():
            if os.path.exists(partial):
                os.remove(partial)
            job.state, job.note = "cancelled", "stopped; originals untouched"
            return
        if job.proc.returncode != 0:
            if os.path.exists(partial):
                os.remove(partial)
            job.state, job.note = "failed", err[:600] or "ffmpeg failed"
            return

        job.state, job.pct = "verifying", 100.0
        ok, checks = verify(plan, partial, job.cancel)
        job.checks = [{"name": c[0], "ok": c[1], "detail": c[2]} for c in checks]
        if not ok:
            os.remove(partial)
            job.state, job.note = "failed", "output did not pass verification"
            return

        count = publish_book(job, plan, partial)
        job.state, job.note = "done", (
            f"book written; {count} local originals archived" if count else
            "book written; sources left where they are")
    except InterruptedError as e:
        job.state, job.note = "cancelled", str(e)
    except Exception as e:
        job.state, job.note = "failed", f"{type(e).__name__}: {e}"
        if job.manifest:
            job.note += "; recovery receipt retained"
    finally:
        job.t1 = time.time()
        if scratch is not None:
            scratch.cleanup()


def worker():
    while True:
        job = QUEUE.get()
        if job is None:
            return
        try:
            # The lock guards the job table, not the work. Holding it for the
            # whole encode made every /api/jobs poll wait behind ffmpeg, so the
            # page sat on "Waiting for the engine" for the length of the run.
            with JOBS_LOCK:
                queued = job.state == "queued"
            if queued:
                run_job(job)
        finally:
            QUEUE.task_done()


for _ in range(WORKERS):
    threading.Thread(target=worker, daemon=True).start()


def restore_receipt(path):
    """Resume an undo safely; refuse legacy receipts lacking file identities."""
    import fcntl
    path = os.path.abspath(path)
    base = os.path.dirname(path)
    m = re.fullmatch(r"\.bookbind-([0-9a-f]{12})\.json", os.path.basename(path))
    if not m or os.path.islink(path):
        raise ValueError("legacy or linked receipt; restore the originals manually")
    fd = os.open(base, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        receipt_id = identity(path)
        with open(path, encoding="utf-8") as fh:
            man = json.load(fh)
        jid = m[1]
        if (man.get("schema") != 2 or man.get("id") != jid or
                man.get("folder_id") != directory_id(base)):
            raise ValueError("receipt does not identify this book folder; restore manually")
        name = man["output"]
        if os.path.basename(name) != name or not name.lower().endswith(".m4b"):
            raise ValueError("not a book output")
        out = checked_path(base, name)
        held = checked_path(base, os.path.join(ORIG, jid, ".undone", name))
        todo, seen = [], set()
        for row in man["moved"]:
            rel = row["from"]
            if (row["to"] != os.path.join(ORIG, jid, rel)
                    or rel.split(os.sep)[0] == ORIG
                    or os.path.splitext(rel)[1].lower() not in AUDIO_EXT
                    or rel in seen or rel == name):
                raise ValueError("invalid chapter in receipt")
            seen.add(rel)
            src, dst = checked_path(base, row["to"]), checked_path(base, rel)
            if os.path.lexists(src):
                if os.path.lexists(dst) or identity(src) != row["identity"]:
                    raise ValueError("chapter changed or its old name is occupied; nothing replaced")
                todo.append((src,dst,row["identity"]))
            elif not os.path.lexists(dst) or identity(dst) != row["identity"]:
                raise ValueError("original chapter missing or changed; book and receipt retained")
        if os.path.lexists(out):
            if os.path.lexists(held) or identity(out) != man["output_id"]:
                raise ValueError("the book changed; not removing it")
        elif os.path.lexists(held) and identity(held) != man["output_id"]:
            raise ValueError("recovery copy changed; inspect it manually")
        for src, dst, ident in todo:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            move_exclusive(src,dst,ident)
        if os.path.lexists(out):
            os.makedirs(os.path.dirname(held), exist_ok=True)
            move_exclusive(out, held, man["output_id"])
        # Retain the receipt without presenting it as an outstanding job.
        move_exclusive(path, path + ".restored", receipt_id)
        return len(todo), name
    finally:
        os.close(fd)


def restore(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job or not job.manifest:
        return False, "no recovery receipt for this job"
    try:
        count, _ = restore_receipt(job.manifest)
        job.manifest = None
        job.state, job.note = "restored", "original chapters are back in place"
        return True, f"{count} files restored; the merged copy is kept in {ORIG}/"
    except (OSError, ValueError, KeyError, TypeError) as e:
        return False, str(e)


# ------------------------------------------------------------------- web server

def jsonable(job):
    return {"id": job.id, "can_restore": bool(job.manifest and job.state in ("done", "failed")), "state": job.state, "pct": round(job.pct, 1),
            "note": job.note, "log": job.log[-40:], "checks": job.checks,
            "name": job.plan["out_name"], "folder": job.plan["folder"],
            "out": job.plan["out"],          # the file itself, for "saved to"
            "est_bytes": job.plan.get("est_bytes", 0),
            "n": job.plan["n"], "n_chapters": job.plan["n_chapters"],
            "secs": job.plan["total_secs"],
            "elapsed": round((job.t1 or time.time()) - job.t0, 1) if job.t0 else 0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        blob = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","frame-ancestors 'none'; base-uri 'none'; object-src 'none'; connect-src 'self'; form-action 'none'")
        self.end_headers()
        self.wfile.write(blob)

    def _trusted(self, api=True):
        port=self.server.server_port
        if self.headers.get_all("Host") not in ([f"localhost:{port}"],[f"127.0.0.1:{port}"]):
            return False
        origin=self.headers.get_all("Origin")
        if origin is not None and origin!=["http://"+self.headers["Host"]]: return False
        if self.headers.get("Sec-Fetch-Site","") in ("cross-site","same-site"): return False
        return not api or self.headers.get_all("X-Bookbind-Session")==[SESSION]

    def do_GET(self):
        path=urllib.parse.urlsplit(self.path).path
        if not self._trusted(api=path.startswith("/api/")):
            return self._send(403,{"error":"Open the link from the current Bookbind session."})
        if path=="/ready":
            return self._send(200,{"proof":START_PROOF,"pid":os.getpid()})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)

        if u.path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if u.path.startswith("/static/"):
            p = os.path.join(STATIC, os.path.basename(u.path))
            if os.path.exists(p):
                ct = {"css": "text/css", "js": "text/javascript",
                      "html": "text/html; charset=utf-8",
                      "png": "image/png", "svg": "image/svg+xml",
                      "json": "application/json"}.get(
                    p.rsplit(".", 1)[-1], "application/octet-stream")
                with open(p, "rb") as fh:
                    return self._send(200, fh.read(), ct)
            return self._send(404, {"error": "not found"})

        if u.path == "/api/version":
            return self._send(200, {"version": version(), "repo": REPO})

        if u.path == "/api/update/check":
            return self._send(200, check_self_update())

        if u.path == "/api/health":
            # What the app asks before it trusts a server it did not start. An
            # old copy answering on the port would otherwise be adopted and the
            # fixed engine would never run.
            return self._send(200, {"ok": True, "version": version(),
                                    "pid": os.getpid(),
                                    "parent": os.environ.get("BOOKBIND_PARENT"),
                                    "workers": WORKERS,
                                    "jobs": len(JOBS)})

        if u.path == "/api/home":
            return self._send(200, {"home": os.path.expanduser("~"),
                                    "desktop": os.path.expanduser("~/Desktop"),
                                    "volumes": ["/Volumes/" + v for v in
                                                sorted(os.listdir("/Volumes"))]})
        if u.path == "/api/browse":
            path = (q.get("path") or [os.path.expanduser("~")])[0]
            path = os.path.abspath(os.path.expanduser(path))
            if not os.path.isdir(path):
                return self._send(400, {"error": "not a folder"})
            dirs, files, audio = [], [], 0
            try:
                for name in sorted(os.listdir(path), key=natkey):
                    if name.startswith("."):
                        continue
                    full = os.path.join(path, name)
                    if os.path.isdir(full):
                        dirs.append({"name": name, "path": full})
                    elif os.path.splitext(name)[1].lower() in AUDIO_EXT:
                        audio += 1
                        if os.path.splitext(name)[1].lower() not in SKIP_EXT:
                            files.append({"name": name, "path": full})
            except PermissionError:
                return self._send(403, {"error": "no permission for that folder"})
            parent = os.path.dirname(path)
            return self._send(200, {"path": path, "dirs": dirs, "files": files,
                                    "audio": audio,
                                    "parent": parent if parent != path else None})

        if u.path == "/api/scan":
            folder = (q.get("path") or [""])[0]
            folder = os.path.abspath(os.path.expanduser(folder))
            if not os.path.isdir(folder):
                return self._send(400, {"error": "that folder does not exist"})
            # An .m4b sitting in the folder is a book, not a chapter of one -- either
            # an earlier run of this or something already finished. Never a source;
            # it gets named below the list instead. (Adding one by hand still works.)
            here = [f for f in scan_audio(folder)
                    if os.path.splitext(f)[1].lower() not in SKIP_EXT]
            already = [os.path.relpath(f, folder) for f in here
                       if os.path.splitext(f)[1].lower() == ".m4b"]
            files = [f for f in here if os.path.splitext(f)[1].lower() != ".m4b"]
            try:
                rows = [file_row(f, folder) for f in files]
            except (OSError, ValueError) as e:
                return self._send(409, {"error": str(e) + "; review the source folder again"})
            total = sum(r["secs"] for r in rows)
            tagged = sum(1 for r in rows if r["track"])
            return self._send(200, {
                "path": folder, "count": len(rows), "secs": total,
                "tagged": tagged, "size": sum(r["size"] for r in rows),
                "files": rows,
                "sample": [r["rel"] for r in rows[:6]],
                "orig": os.path.isdir(os.path.join(folder, ORIG)),
                "already": already, "locked": find_locked(folder)})

        if u.path == "/api/look":
            # Describe loose files -- the ones added by hand from somewhere else, so
            # the list can show a length and a title for them like any other.
            paths = [p for p in (q.get("path") or [])
                     if os.path.isfile(p) and os.path.splitext(p)[1].lower() in AUDIO_EXT]
            if not paths:
                return self._send(400, {"error": "no audio files in that"})
            try:
                rows = [file_row(p) for p in paths]
            except (OSError, ValueError) as e:
                return self._send(409, {"error": str(e) + "; choose the source files again"})
            return self._send(200, {"files": rows})

        if u.path == "/api/where":
            # Loose files with no folder chosen yet: the folder Bookbind would use is
            # the one that holds them all, and this is how the page finds that out
            # without guessing at it in JavaScript.
            paths = [p for p in (q.get("path") or []) if os.path.isfile(p)]
            if len(paths) == 1:
                return self._send(200, {"folder": os.path.dirname(paths[0])})
            if not paths:
                return self._send(400, {"error": "no such files"})
            return self._send(200, {"folder": os.path.commonpath(
                [os.path.dirname(p) for p in paths])})

        if u.path == "/api/search":
            try:
                res = itunes_search((q.get("author") or [""])[0], (q.get("title") or [""])[0])
                return self._send(200, {"results": res})
            except Exception as e:
                # The raw exception is kept, because "which failure" matters; the
                # sentence in front of it says what to do about the common one.
                return self._send(200, {"results": [], "error":
                    "The catalogue could not be reached (%s). Filling the fields "
                    "by hand works, and so does dropping the cover image in."
                    % e})

        if u.path == "/api/jobs":
            with JOBS_LOCK:
                jobs = sorted(JOBS.values(), key=lambda j: j.t0 or 0, reverse=True)
            return self._send(200, {"jobs": [jsonable(j) for j in jobs[:30]]})

        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._trusted():
            return self._send(403,{"error":"This request is not from this Bookbind session."})
        if self.headers.get_content_type()!="application/json":
            return self._send(415,{"error":"Expected a JSON request."})
        u=urllib.parse.urlparse(self.path)
        try:
            sizes=self.headers.get_all("Content-Length",[])
            if self.headers.get("Transfer-Encoding") or len(sizes)!=1 or not re.fullmatch("[0-9]{1,10}",sizes[0]):
                raise ValueError
            n=int(sizes[0])
            if not 0<n<=2*1024*1024: return self._send(413,{"error":"Request size is outside the limit."})
            self.connection.settimeout(8)
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict): raise ValueError
        except (ValueError,OSError):
            return self._send(400,{"error":"Invalid request body."})

        strings=("folder","author","title","year","narrator","cover","order","id","reviewId","path")
        arrays=("files","paths")
        if (any(body.get(k) is not None and not isinstance(body[k],str) for k in strings)
            or any(body.get(k) is not None and (not isinstance(body[k],list)
                or not all(isinstance(v,str) for v in body[k])) for k in arrays)
            or (body.get("bitrate") is not None and not isinstance(body["bitrate"],(str,int)))
            or (body.get("titles") is not None and (not isinstance(body["titles"],dict)
                or not all(isinstance(v,str) for v in body["titles"].values())))):
            return self._send(400,{"error":"Unexpected field type in request."})
        for key in ("author","title","year","narrator"):
            if body.get(key) is None: body[key]=""

        if u.path == "/api/drop":
            # What a drop actually was. The page cannot see where a dropped file
            # lives, so the app hands over the paths the Finder gave it and this
            # sorts them out: a folder is a book folder, an audio file is a
            # chapter, anything else is left alone.
            folders, audio, other = [], [], []
            for raw in (body.get("paths") or []):
                path = os.path.abspath(os.path.expanduser(str(raw)))
                if os.path.isdir(path):
                    folders.append(path)
                elif os.path.isfile(path) and os.path.splitext(path)[1].lower() in AUDIO_EXT:
                    audio.append(path)
                else:
                    other.append(path)
            return self._send(200, {"folders": folders, "audio": audio, "other": other})

        if u.path == "/api/start":
            plan, err = build_plan(
                body.get("folder", ""), body.get("author", "").strip(),
                body.get("title", "").strip(), body.get("year", "").strip(),
                body.get("narrator", "").strip(), body.get("cover") or None,
                body.get("order", "auto"), body.get("bitrate"),
                body.get("files"), body.get("titles"), skip_locked=body.get("skip_locked") is True, reviewed=body.get("identities"))
            if err:
                return self._send(400, {"error": err})
            job = Job(plan)
            with JOBS_LOCK:
                JOBS[job.id] = job
            QUEUE.put(job)
            return self._send(200, {"job": jsonable(job), "est_bytes": plan["est_bytes"]})

        if u.path == "/api/cancel":
            with JOBS_LOCK:
                job = JOBS.get(body.get("id"))
            if not job:
                return self._send(404, {"error": "no such job"})
            job.cancel.set()
            if job.proc and job.proc.poll() is None:
                job.proc.kill()
            return self._send(200, {"ok": True})

        if u.path == "/api/restore":
            ok, msg = restore(body.get("id"))
            return self._send(200 if ok else 400, {"ok": ok, "message": msg})

        if u.path == "/api/update/install":
            ok, restarting, msg, fallback = install_self_update(body.get("reviewId"))
            return self._send(200 if ok else 400, {
                "ok": ok,
                "restarting": restarting,
                "message": msg,
                "fallbackUrl": fallback,
            })

        if u.path == "/api/reveal":
            # Folder or file -- `open -R` shows the file selected inside its folder,
            # which is what "show me that one" means for a single track.
            target = body.get("folder") or body.get("path") or ""
            if os.path.isdir(target):
                subprocess.Popen(["/usr/bin/open", "-R", os.path.abspath(target)])
                return self._send(200, {"ok": True})
            if os.path.isfile(target):
                subprocess.Popen(["open", "-R", target])
                return self._send(200, {"ok": True})
            return self._send(400, {"error": "no such folder"})

        return self._send(404, {"error": "not found"})


def follow_parent():
    """Quit when the app that launched us does.

    The app passes its own pid in BOOKBIND_PARENT. Without this, force-quitting the
    app leaves this server running, and the next launch finds the port already
    answered and quietly reuses the old one -- so an updated app talks to the code
    from before the update. Only set when the app starts us, so running this by
    hand keeps behaving like any other server.
    """
    raw_pid = os.environ.get("BOOKBIND_PARENT")
    if not (raw_pid and raw_pid.isdigit()):
        return
    pid = int(raw_pid)
    if os.getppid() != pid:
        os._exit(0)

    # On macOS, the kernel can notify us when our exact launching parent exits.
    # No recurring wakeups while the parent is alive. Recheck after registration
    # to close the exit-before-registration race; preserve the portable fallback.
    if hasattr(select, "kqueue"):
        watcher = None
        try:
            watcher = select.kqueue()
            event = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ENABLE | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT)
            watcher.control([event], 0, 0)
            if os.getppid() != pid:
                os._exit(0)
            events = watcher.control(None, 1, None)
            if any(e.ident == pid and e.fflags & select.KQ_NOTE_EXIT for e in events):
                os._exit(0)
        except (OSError, OverflowError):
            # Kernel facility unavailable or the parent disappeared during setup.
            pass
        finally:
            if watcher is not None:
                watcher.close()

    while True:
        if os.getppid() != pid:
            os._exit(0)
        time.sleep(1)


if __name__ == "__main__":
    threading.Thread(target=follow_parent, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if not os.environ.get("BOOKBIND_PARENT"):
        print(f"Open this private Bookbind link: http://127.0.0.1:{srv.server_port}/#session={SESSION}",flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
