"""Job state: the in-memory registry plus its on-disk mirror.

State is written to ``<DATA_DIR>/<book>/<chapter>/job.json`` after every block, so
a container restart loses at most the block that was in flight. Directories that
hold a playlist but no ``job.json`` are still listed (they may predate the file, or
have been produced by an older version).
"""

import json
import os
import re
import threading

from .config import DATA_DIR

#: path -> job dict. Guarded by JOBS_LOCK for anything read during a request.
JOBS = {}
JOBS_LOCK = threading.Lock()


def job_file(path: str) -> str:
    return os.path.join(DATA_DIR, path, "job.json")


def save_job(job: dict) -> None:
    """Persist state next to the audio so a restart does not lose the list."""
    try:
        out = {k: v for k, v in job.items() if k not in ("pid", "stop_requested")}
        out["log"] = job.get("log", [])[-20:]
        target = job_file(job["path"])
        tmp = target + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(out, fh)
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 - persistence must never kill a render
        print(f"warn: could not persist job {job.get('path')}: {exc}", flush=True)


def load_jobs() -> None:
    """Rebuild the registry from disk at start-up."""
    if not os.path.isdir(DATA_DIR):
        return
    for root, _dirs, files in os.walk(DATA_DIR):
        if "job.json" not in files:
            continue
        name = os.path.relpath(root, DATA_DIR).replace(os.sep, "/")
        try:
            with open(os.path.join(root, "job.json")) as fh:
                job = json.load(fh)
        except Exception:  # noqa: BLE001 - a corrupt file must not stop the server
            continue
        job.setdefault("log", [])
        job["path"] = name
        if job.get("state") == "running":  # the process that owned it is gone
            job["state"] = "interrupted"
            save_job(job)
        JOBS[name] = job


def walk_jobs():
    """Yield every ``book/chapter`` directory under DATA_DIR that holds a playlist."""
    if not os.path.isdir(DATA_DIR):
        return
    for root, _dirs, files in os.walk(DATA_DIR):
        if "index.m3u8" in files:
            yield os.path.relpath(root, DATA_DIR).replace(os.sep, "/")


def disk_job(name: str):
    """Describe a rendered directory that has no job.json."""
    playlist = os.path.join(DATA_DIR, name, "index.m3u8")
    if not os.path.isfile(playlist):
        return None
    try:
        with open(playlist, errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    seconds = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", text))
    pretty = name.replace("/", " · ").replace("-", " ")
    return {
        "path": name,
        "title": pretty,
        "state": "finished" if "#EXT-X-ENDLIST" in text else "partial",
        "blocks_done": 0,
        "blocks_total": 0,
        "audio_seconds": round(seconds, 1),
        "started_at": "",
        "log": [],
    }


def all_jobs() -> dict:
    """Registry plus anything merely present on disk."""
    out = dict(JOBS)
    for name in walk_jobs():
        if name not in out:
            described = disk_job(name)
            if described:
                out[name] = described
    return out
