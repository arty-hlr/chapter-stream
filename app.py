#!/usr/bin/env python3
"""chapter-stream: TTS book chapters -> live HLS, kept as seekable VOD.

Endpoints
  GET  /                                  landing page: library explorer + start form
  GET  /player?path=<book>/<chapter>      player for one chapter
  GET  /<book>/<chapter>/index.m3u8       HLS playlist (plus *.m4s, init.mp4)
  GET  /api/library                       books and chapters found in /knowledge
  GET  /api/status                        job states (memory + on-disk)
  POST /api/start  {"book": "...", "chapter": "...", "voice": "sky", "start": 0, "count": 0}
                   or {"src": "/knowledge/...md", "path": "...", "title": "..."}
  POST /api/stop   {"path": "<book>/<chapter>"}     abort rendering, keep what exists
  POST /api/delete {"path": "<book>/<chapter>"}     remove a chapter's audio (not while running)

A job feeds one long-lived ffmpeg (raw PCM on stdin) that writes HLS with
playlist type EVENT: the playlist starts at segment 0 (nothing is lost from the
beginning) and, on SIGINT at the end of synthesis, ffmpeg writes EXT-X-ENDLIST so
the same playlist becomes a complete, seekable VOD.
"""
import io
import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import threading
import time
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DATA_DIR = os.environ.get("DATA_DIR", "/data")
KNOWLEDGE_DIR = os.environ.get("KNOWLEDGE_DIR", "/knowledge")
TTS_URL = os.environ.get("TTS_URL", "https://audio.macstudio.lan/v1/audio/speech")
TTS_KEY = os.environ.get("TTS_API_KEY", "audio")
TTS_MODEL = os.environ.get("TTS_MODEL", "omnivoice")
TTS_INSECURE = os.environ.get("TTS_INSECURE", "1") == "1"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
PLAYER_DIR = os.path.join(APP_DIR, "player")

SEG_SECONDS = os.environ.get("SEG_SECONDS", "2")
PAD_H, PAD_P = 0.55, 0.75

JOBS = {}          # path -> state dict
JOBS_LOCK = threading.Lock()

_SSL_CTX = ssl._create_unverified_context() if TTS_INSECURE else None


# ------------------------------------------------------------------ job persistence
def job_file(path: str) -> str:
    return os.path.join(DATA_DIR, path, "job.json")


def save_job(job: dict):
    """Persist state next to the audio so a container restart does not lose the list."""
    try:
        out = {k: v for k, v in job.items() if k not in ("pid", "stop_requested")}
        out["log"] = job.get("log", [])[-20:]
        tmp = job_file(job["path"]) + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(out, fh)
        os.replace(tmp, job_file(job["path"]))
    except Exception as exc:              # noqa: BLE001
        print(f"warn: could not persist job {job.get('path')}: {exc}", flush=True)


def load_jobs():
    if not os.path.isdir(DATA_DIR):
        return
    for root, _dirs, files in os.walk(DATA_DIR):
        if "job.json" not in files:
            continue
        f = os.path.join(root, "job.json")
        name = os.path.relpath(root, DATA_DIR).replace(os.sep, "/")
        try:
            with open(f) as fh:
                job = json.load(fh)
        except Exception:                 # noqa: BLE001
            continue
        job.setdefault("log", [])
        job["path"] = name
        if job.get("state") == "running":  # the process that owned it is gone
            job["state"] = "interrupted"
            save_job(job)
        JOBS[name] = job


def disk_job(name: str):
    """A job directory that predates job.json (or lost it) still deserves a listing."""
    pl = os.path.join(DATA_DIR, name, "index.m3u8")
    if not os.path.isfile(pl):
        return None
    try:
        with open(pl, errors="replace") as fh:
            text = fh.read()
    except Exception:                     # noqa: BLE001
        return None
    total = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", text))
    pretty = name.replace("/", " · ").replace("-", " ")
    return {"path": name, "title": pretty, "state": "finished" if "#EXT-X-ENDLIST" in text else "partial",
            "blocks_done": 0, "blocks_total": 0, "audio_seconds": round(total, 1),
            "started_at": "", "log": []}


def walk_jobs():
    """Every directory under DATA_DIR that holds a playlist, as 'book/chapter' keys."""
    if not os.path.isdir(DATA_DIR):
        return
    for root, _dirs, files in os.walk(DATA_DIR):
        if "index.m3u8" in files:
            yield os.path.relpath(root, DATA_DIR).replace(os.sep, "/")


def all_jobs():
    out = dict(JOBS)
    for name in walk_jobs():
        if name not in out:
            d = disk_job(name)
            if d:
                out[name] = d
    return out


# ------------------------------------------------------------------- library
def slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return re.sub(r"-{2,}", "-", s) or "x"


def nice(s: str) -> str:
    """Separators to spaces, case left as authored ('Own-Your-Tech-Career' keeps its capitals)."""
    words = [w for w in re.split(r"[-_\s]+", s.strip()) if w]
    out = " ".join(words)
    return (out[:1].upper() + out[1:]) if out else out


def parse_chapter(stem: str):
    """'OYTC_3_Network' -> (3, 'Network'); 'ASOwMA_Chapter_10:_Foo' -> (10, 'Foo')."""
    m = re.match(r"^(?:[A-Za-z0-9]+_)?0*(\d+)[._\- )]+(.+)$", stem)
    if m:
        return int(m.group(1)), m.group(2)
    m = re.search(r"chapter[ _-]*0*(\d+)", stem, re.I)
    if m:
        rest = re.sub(r"^[\s:_-]+", "", stem[m.end():])
        return int(m.group(1)), (rest or stem)
    m = re.match(r"^(?:ch(?:apter)?[ _-]?)0*(\d+)$", stem, re.I)
    if m:
        return int(m.group(1)), ""
    return 0, stem


def library():
    books = []
    if not os.path.isdir(KNOWLEDGE_DIR):
        return {"books": books}
    done = set(walk_jobs())
    for bname in sorted(os.listdir(KNOWLEDGE_DIR)):
        bdir = os.path.join(KNOWLEDGE_DIR, bname)
        if not os.path.isdir(bdir) or bname.startswith("."):
            continue
        cdir = next((os.path.join(bdir, d) for d in ("full-chapters", "chapters_raw")
                     if os.path.isdir(os.path.join(bdir, d))), None)
        if not cdir:
            continue
        chapters = []
        for fn in sorted(os.listdir(cdir)):
            if not fn.endswith(".md"):
                continue
            num, name = parse_chapter(fn[:-3])
            cslug = f"ch{num:02d}-{slugify(name)}" if num else slugify(name)
            path = f"{slugify(bname)}/{cslug}"
            chapters.append({"file": fn, "num": num, "name": nice(name) if name else f"Chapter {num}",
                             "path": path, "ready": path in done, "src": os.path.join(cdir, fn)})
        if chapters:
            chapters.sort(key=lambda c: (c["num"], c["name"]))
            books.append({"slug": slugify(bname), "title": nice(bname), "dir": bdir, "chapters": chapters})
    return {"books": books}


def resolve_chapter(book: str, chapter: str):
    """Accept a chapter filename, a chapter path ('book/chNN-slug') or just 'chNN'."""
    lib = library()
    for b in lib["books"]:
        if b["slug"] != slugify(book) and slugify(b["title"]) != slugify(book):
            continue
        for c in b["chapters"]:
            if chapter in (c["file"], c["path"], c["path"].split("/")[-1], os.path.basename(c["src"])):
                return b, c
        m = re.match(r"^(?:ch(?:apter)?[ _-]?)?0*(\d+)$", chapter, re.I)
        if m:
            for c in b["chapters"]:
                if c["num"] == int(m.group(1)):
                    return b, c
    return None, None


# --------------------------------------------------------- markdown -> blocks
# Fences appear mid-paragraph in some chapters ("… the code. ``` void f() { … } ```"),
# so the anchors are deliberately loose; the closing fence is matched by backreference.
FENCE_RE = re.compile(r"(`{3,}|~{3,})[ \t]*([A-Za-z0-9_+#.-]*)[ \t]*\n?(?:(?!\1).)*?\1", re.S)
IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK_RE = re.compile(r"\[([^\]]+)\]\((?:[^()\s]|\([^)]*\))*(?:\s+\"[^\"]*\")?\)")
REF_LINK_RE = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
INLINE_CODE_RE = re.compile(r"`([^`]+)`")
BARE_URL_RE = re.compile(r"<?https?://[^\s<>)]+>?")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def clean_block(s: str) -> str:
    s = re.sub(r"^\s*[-*]\s+", "", s, flags=re.M)
    s = re.sub(r"[\uf0a1\uf0b1\u2022]", "", s)
    s = re.sub(r"^#+\s*", "", s, flags=re.M)
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", s)   # unescape markdown: THREE\_HOURS -> THREE_HOURS
    s = s.replace("\u2014", " \u2014 ").replace("\u2013", " \u2014 ")
    s = re.sub(r"\s+-\s+(?=[A-Z])", " ", s)
    s = IMAGE_RE.sub(" image omitted. ", s)   # ![alt](src) -> marker, never the path
    s = LINK_RE.sub(r"\1", s)                # [label](url) -> label: never read a URL aloud
    s = REF_LINK_RE.sub(r"\1", s)       # [label][ref] -> label
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = INLINE_CODE_RE.sub(r"\1", s)    # `foo` -> foo: keep the identifier
    s = BARE_URL_RE.sub("", s)          # bare URLs have no label: drop them entirely
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)   # **bold** -> bold
    s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", s)  # *italic* -> italic
    s = re.sub(r"~~([^~]+)~~", r"\1", s)       # ~~strike~~ -> strike
    return re.sub(r"\s+", " ", s).strip()


def is_table(block: str) -> bool:
    lines = [l for l in block.splitlines() if l.strip()]
    if len(lines) < 2:
        return False
    piped = [l for l in lines if l.strip().startswith("|")]
    return len(piped) == len(lines) and any(TABLE_SEP_RE.match(l) for l in lines)


def drop_indented_code(raw: str) -> str:
    """Indented (4-space / tab) code blocks -> "code omitted." where they are real code.

    A group is treated as code only when none of its lines looks like a nested list
    item, table row or quote, so sub-bullets survive.
    """
    lines = raw.splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        starts_code = re.match(r"^(    |\t)\S", line) and (i == 0 or not lines[i - 1].strip())
        if starts_code:
            j = i
            while j < len(lines) and (re.match(r"^(    |\t)", lines[j]) or not lines[j].strip()):
                j += 1
            body = [g for g in lines[i:j] if g.strip()]
            looks_like_markup = any(re.match(r"^\s{0,8}([-*+]\s|\d+\.\s|\||>|#)", b) for b in body)
            if body and not looks_like_markup:
                out.append("code omitted.")
                out.append("")
                i = j
                continue
        out.append(line)
        i += 1
    return "\n".join(out)


def format_markdown(raw: str):
    """Markdown -> [(kind, spoken text)] for TTS.

    Skipped wholesale, replaced by a short spoken marker: fenced code (keeps the
    language as the label), tables, and images. Link labels survive, URLs do not;
    inline code keeps its identifier. Nothing here needs the audio to guess.
    """
    # Fenced code: "<lang> code omitted." so the listener knows what was dropped.
    raw = FENCE_RE.sub(lambda m: "\n\n%s code omitted.\n\n" % (m.group(2).strip() or ""), raw)
    raw = drop_indented_code(raw)
    raw = re.sub(r"\s*##\s+(?=\d+\.[\d.]+)", "\n\n## ", raw)
    raw = re.sub(r"\s*##\s+(?=[A-Z]{3,})", "\n\n## ", raw)
    out = []
    for b in re.split(r"\n\s*\n", raw):
        b = b.strip()
        if not b:
            continue
        if is_table(b):
            out.append(("P", "table omitted."))
            continue
        kind = "H" if (b.startswith("#") or re.match(r"^[A-Z][A-Z0-9 ,\-':]{4,}$", b)) else "P"
        txt = clean_block(b)
        txt = re.sub(r"^(!\s*)?code omitted\.$", "code omitted.", txt)
        if txt:
            out.append((kind, txt))
    return out


# ---------------------------------------------------------------------- TTS call
def synth(text: str, voice: str = "sky", retries: int = 3) -> bytes:
    body = json.dumps({"model": TTS_MODEL, "voice": voice, "input": text}).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                TTS_URL, data=body,
                headers={"Authorization": f"Bearer {TTS_KEY}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300, context=_SSL_CTX) as r:
                data = r.read()
            if data[:4] != b"RIFF":
                raise RuntimeError(data[:200].decode("utf-8", "replace"))
            return data
        except Exception as exc:          # noqa: BLE001
            last = exc
            time.sleep(2 * (attempt + 1))
    raise last


# ------------------------------------------------------------------------- a job
def run_job(job: dict):
    path = job["path"]
    outdir = os.path.join(DATA_DIR, path)
    os.makedirs(outdir, exist_ok=True)
    for f in os.listdir(outdir):          # a job owns its directory
        if f.endswith((".m4s", ".mp4", ".m3u8")):
            os.remove(os.path.join(outdir, f))

    blocks = format_markdown(open(job["src"], encoding="utf-8").read())
    start = job.get("start", 0)
    count = job.get("count", 0)
    selected = blocks[start:start + count] if count else blocks[start:]
    job.update(blocks_total=len(selected), blocks_done=0, audio_seconds=0.0,
               state="running", error="")

    playlist = os.path.join(outdir, "index.m3u8")
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error",
         "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", "pipe:0",
         "-c:a", "aac", "-b:a", "64k", "-f", "hls",
         "-hls_time", SEG_SECONDS, "-hls_playlist_type", "event",
         "-hls_segment_type", "fmp4", "-hls_flags", "independent_segments",
         "-hls_fmp4_init_filename", "init.mp4", playlist],
        stdin=subprocess.PIPE)
    job["pid"] = proc.pid
    t0 = time.time()
    try:
        for kind, txt in selected:
            if job.get("stop_requested"):
                break
            data = synth(txt, job.get("voice", "sky"))
            w = wave.open(io.BytesIO(data))
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != 24000:
                raise RuntimeError("unexpected WAV format from TTS")
            pad = PAD_H if kind == "H" else PAD_P
            frames = w.readframes(w.getnframes()) + b"\x00\x00" * int(w.getframerate() * pad)
            proc.stdin.write(frames)
            proc.stdin.flush()
            dur = len(frames) / 2 / w.getframerate()
            with JOBS_LOCK:
                job["blocks_done"] += 1
                job["audio_seconds"] = round(job["audio_seconds"] + dur, 1)
                job["last_text"] = txt[:70]
            job["log"].append(f"[{job['blocks_done']:03d}/{job['blocks_total']}] {kind} "
                              f"{dur:5.1f}s  ({time.time()-t0:5.1f}s elapsed)")
            save_job(job)
    except Exception as exc:              # noqa: BLE001
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["state"] = "failed"
    finally:
        try:
            proc.stdin.close()
        except Exception:                 # noqa: BLE001
            pass
        time.sleep(0.5)
        proc.send_signal(signal.SIGINT)   # finalise playlist -> EXT-X-ENDLIST
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        if job["state"] != "failed":
            job["state"] = "stopped" if job.get("stop_requested") else "finished"
        job["wall_seconds"] = round(time.time() - t0, 1)
        job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        save_job(job)


# ----------------------------------------------------------------------- handlers
MIME = {".m3u8": "application/vnd.apple.mpegurl", ".m4s": "video/iso.segment",
        ".mp4": "video/mp4", ".js": "application/javascript", ".html": "text/html; charset=utf-8",
        ".css": "text/css", ".ico": "image/x-icon", ".png": "image/png",
        ".webmanifest": "application/manifest+json"}


class Handler(BaseHTTPRequestHandler):
    server_version = "chapter-stream/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    # --- helpers
    def _send(self, code, body: bytes, ctype="application/json", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode())

    def _file(self, fs_path):
        if not os.path.isfile(fs_path):
            return self._json(404, {"error": "not found"})
        ext = os.path.splitext(fs_path)[1]
        # playlists and the app's own assets must never be served stale
        cache = ("no-store" if ext in (".m3u8", ".html", ".js", ".css", ".webmanifest")
                 else "public, max-age=3600")
        with open(fs_path, "rb") as fh:
            self._send(200, fh.read(), MIME.get(ext, "application/octet-stream"), cache)

    # --- routes
    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        p = u.path
        if p in ("/", ""):
            return self._file(os.path.join(PLAYER_DIR, "home.html"))
        # /player and /player/ are the same resource: serve the index directly.
        if p in ("/player", "/player/"):
            return self._file(os.path.join(PLAYER_DIR, "index.html"))
        if p.startswith("/player/"):
            return self._file(os.path.join(PLAYER_DIR, os.path.basename(p[len("/player/"):])))
        if p in ("/manifest.webmanifest", "/sw.js") or re.match(r"^/icon-\d+\.png$", p):
            return self._file(os.path.join(PLAYER_DIR, os.path.basename(p)))
        if p == "/api/library":
            return self._json(200, library())
        if p == "/api/status":
            with JOBS_LOCK:
                jobs = all_jobs()
                return self._json(200, {k: {kk: vv for kk, vv in v.items() if kk != "log"}
                                        | {"log": v["log"][-5:]} for k, v in jobs.items()})
        if p == "/api/jobs":
            return self._json(200, sorted(
                d for d in os.listdir(DATA_DIR)
                if os.path.isdir(os.path.join(DATA_DIR, d))) if os.path.isdir(DATA_DIR) else [])
        m = re.match(r"^/(.+)/([^/]+)$", p)
        if m and re.match(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+){0,2}$", m.group(1)):
            job, name = m.group(1), os.path.basename(m.group(2))
            return self._file(os.path.join(DATA_DIR, job, name))
        self._json(404, {"error": "unknown route"})

    def do_POST(self):  # noqa: N802
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})

        if u.path == "/api/start":
            src = payload.get("src", "")
            path = payload.get("path", "")
            title = payload.get("title", "")

            if not src and payload.get("book") and payload.get("chapter"):
                book, ch = resolve_chapter(payload["book"], payload["chapter"])
                if not ch:
                    return self._json(404, {"error": f"chapter not found: {payload['book']} / {payload['chapter']}"})
                src, path = ch["src"], ch["path"]
                title = title or f"{book['title']} — Chapter {ch['num']}: {ch['name']}" if ch["num"] \
                    else f"{book['title']} — {ch['name']}"
            if not src:
                return self._json(400, {"error": "either src, or book+chapter, is required"})
            if not os.path.isfile(src):
                return self._json(400, {"error": f"src not found: {src}"})
            if not path:
                path = "misc/" + slugify(os.path.basename(src)[:-3])
            if not re.match(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+){0,2}$", path):
                return self._json(400, {"error": "bad path name"})
            with JOBS_LOCK:
                busy = next((k for k, j in JOBS.items()
                             if j.get("state") in ("running", "starting")), None)
                if busy:
                    return self._json(409, {"error": f"a job is already running: {busy} — stop it first"})
                job = {"path": path, "src": src, "title": title or path,
                       "start": int(payload.get("start", 0)), "count": int(payload.get("count", 0)),
                       "voice": payload.get("voice", "sky"), "state": "starting",
                       "blocks_total": 0, "blocks_done": 0, "audio_seconds": 0.0, "log": [],
                       "stop_requested": False, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                JOBS[path] = job
            threading.Thread(target=run_job, args=(job,), daemon=True).start()
            return self._json(202, {"started": path, "title": job["title"],
                                    "player": f"/player?path={path}"})

        if u.path == "/api/stop":
            path = payload.get("path")
            job = JOBS.get(path)
            if not job:
                return self._json(404, {"error": "unknown job"})
            job["stop_requested"] = True
            return self._json(202, {"stopping": path})

        if u.path == "/api/delete":
            path = payload.get("path", "")
            if not re.match(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+){0,2}$", path):
                return self._json(400, {"error": "bad path name"})
            if JOBS.get(path, {}).get("state") == "running":
                return self._json(409, {"error": "job is running — stop it before deleting"})
            target = os.path.join(DATA_DIR, path)
            if not os.path.isdir(target):
                return self._json(404, {"error": "not found"})
            shutil.rmtree(target)
            JOBS.pop(path, None)
            # a book folder with nothing rendered left in it is noise
            parent = os.path.dirname(target)
            if parent != DATA_DIR and os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)
            return self._json(200, {"deleted": path})

        self._json(404, {"error": "unknown route"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    os.makedirs(DATA_DIR, exist_ok=True)
    load_jobs()
    print(f"chapter-stream listening on :{port} (data={DATA_DIR}, tts={TTS_URL}, jobs={len(JOBS)})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
