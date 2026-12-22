"""HTTP layer: static player, HLS files, and the small JSON API.

Routes
------
``GET  /``                            landing page: library explorer + start form
``GET  /player?path=<book>/<chapter>`` player for one chapter
``GET  /<book>/<chapter>/index.m3u8``  playlist (plus ``*.m4s`` and ``init.mp4``)
``GET  /api/library``                  books and chapters found in KNOWLEDGE_DIR
``GET  /api/status``                   job states (registry + on-disk)
``POST /api/start``                    ``{"book", "chapter", "voice", "start", "count"}``
``POST /api/stop``                     ``{"path"}`` abort rendering, keep what exists
``POST /api/delete``                   ``{"path"}`` remove a chapter's audio
"""

import json
import os
import re
import shutil
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .config import DATA_DIR, PATH_RE, STATIC_DIR
from .jobs import JOBS, JOBS_LOCK, all_jobs
from .library import library, resolve_chapter, slugify
from .stream import start_job

MIME = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".m4s": "video/iso.segment",
    ".mp4": "video/mp4",
    ".js": "application/javascript",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json",
}

#: Playlists and the app's own assets must never be served stale; segments may be cached.
NO_STORE = (".m3u8", ".html", ".js", ".css", ".webmanifest")

PLAYER_PREFIX = "/player"


class Handler(BaseHTTPRequestHandler):
    server_version = "chapter-stream/1.0"

    def log_message(self, format, *args):  # noqa: A002 - signature fixed by http.server
        print(f"{self.address_string()} - {format % args}", flush=True)

    # ------------------------------------------------------------------ helpers
    def _send(self, code, body: bytes, ctype="application/json", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, payload):
        self._send(code, json.dumps(payload).encode())

    def _static(self, fs_path):
        """Serve one file from the static dir or from a job directory."""
        if not os.path.isfile(fs_path):
            return self._json(404, {"error": "not found"})
        ext = os.path.splitext(fs_path)[1]
        cache = "no-store" if ext in NO_STORE else "public, max-age=3600"
        with open(fs_path, "rb") as fh:
            self._send(200, fh.read(), MIME.get(ext, "application/octet-stream"), cache)

    # ------------------------------------------------------------------- routes
    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", ""):
            return self._static(os.path.join(STATIC_DIR, "home.html"))
        # /player and /player/ are the same resource: serve the page directly, no redirect.
        if path in (PLAYER_PREFIX, PLAYER_PREFIX + "/"):
            return self._static(os.path.join(STATIC_DIR, "index.html"))
        if path.startswith(PLAYER_PREFIX + "/"):
            return self._static(os.path.join(STATIC_DIR, os.path.basename(path[len(PLAYER_PREFIX) + 1:])))
        # PWA files live at the root so the manifest's scope covers the whole app.
        if path in ("/manifest.webmanifest", "/sw.js") or re.match(r"^/icon-\d+\.png$", path):
            return self._static(os.path.join(STATIC_DIR, os.path.basename(path)))
        if path == "/api/library":
            return self._json(200, library())
        if path == "/api/status":
            with JOBS_LOCK:
                jobs = all_jobs()
                return self._json(200, {
                    name: {key: value for key, value in job.items() if key != "log"}
                    | {"log": job["log"][-5:]}
                    for name, job in jobs.items()
                })
        match = re.match(r"^/(.+)/([^/]+)$", path)
        if match and PATH_RE.match(match.group(1)):
            return self._static(os.path.join(DATA_DIR, match.group(1), os.path.basename(match.group(2))))
        self._json(404, {"error": "unknown route"})

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})

        if path == "/api/start":
            return self._start(payload)
        if path == "/api/stop":
            return self._stop(payload)
        if path == "/api/delete":
            return self._delete(payload)
        self._json(404, {"error": "unknown route"})

    # ------------------------------------------------------------------ actions
    def _start(self, payload):
        src = payload.get("src", "")
        job_path = payload.get("path", "")
        title = payload.get("title", "")

        if not src and payload.get("book") and payload.get("chapter"):
            book, chapter = resolve_chapter(payload["book"], payload["chapter"])
            if not chapter:
                return self._json(404, {"error": f"chapter not found: {payload['book']} / {payload['chapter']}"})
            src, job_path = chapter["src"], chapter["path"]
            if not title:
                title = (f"{book['title']} — Chapter {chapter['num']}: {chapter['name']}" if chapter["num"]
                         else f"{book['title']} — {chapter['name']}")
        if not src:
            return self._json(400, {"error": "either src, or book+chapter, is required"})
        if not os.path.isfile(src):
            return self._json(400, {"error": f"src not found: {src}"})
        if not job_path:
            job_path = "misc/" + slugify(os.path.basename(src)[:-3])
        if not PATH_RE.match(job_path):
            return self._json(400, {"error": "bad path name"})

        with JOBS_LOCK:
            busy = next((name for name, job in JOBS.items()
                         if job.get("state") in ("running", "starting")), None)
            if busy:
                return self._json(409, {"error": f"a job is already running: {busy} — stop it first"})
            job = {
                "path": job_path, "src": src, "title": title or job_path,
                "start": int(payload.get("start", 0)), "count": int(payload.get("count", 0)),
                "voice": payload.get("voice", "sky"), "state": "starting",
                "blocks_total": 0, "blocks_done": 0, "audio_seconds": 0.0, "log": [],
                "stop_requested": False, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            JOBS[job_path] = job
        start_job(job)
        return self._json(202, {"started": job_path, "title": job["title"],
                                "player": f"{PLAYER_PREFIX}?path={job_path}"})

    def _stop(self, payload):
        job_path = payload.get("path")
        job = JOBS.get(job_path)
        if not job:
            return self._json(404, {"error": "unknown job"})
        job["stop_requested"] = True
        return self._json(202, {"stopping": job_path})

    def _delete(self, payload):
        job_path = payload.get("path", "")
        if not PATH_RE.match(job_path):
            return self._json(400, {"error": "bad path name"})
        if JOBS.get(job_path, {}).get("state") == "running":
            return self._json(409, {"error": "job is running — stop it before deleting"})
        target = os.path.join(DATA_DIR, job_path)
        if not os.path.isdir(target):
            return self._json(404, {"error": "not found"})
        shutil.rmtree(target)
        JOBS.pop(job_path, None)
        parent = os.path.dirname(target)  # a book folder with nothing left in it is noise
        if parent != DATA_DIR and os.path.isdir(parent) and not os.listdir(parent):
            os.rmdir(parent)
        return self._json(200, {"deleted": job_path})


def make_server(host="0.0.0.0", port=8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)
