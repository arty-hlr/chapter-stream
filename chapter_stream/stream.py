"""Rendering a chapter: TTS blocks in, one growing HLS stream out.

One long-lived ffmpeg reads raw PCM on stdin and writes an ``EVENT`` playlist. That
choice is the whole design:

* the playlist starts at segment 0, so nothing is lost from the head of the chapter;
* segments are never dropped (``-hls_list_size 0``), so the listener can seek back;
* on SIGINT ffmpeg appends ``EXT-X-ENDLIST``, turning the same URL into a complete
  seekable VOD — no second packaging step, no media server.
"""

import io
import os
import signal
import subprocess
import threading
import time
import wave

from .config import DATA_DIR, PAD_HEADING, PAD_PARAGRAPH, SEG_SECONDS
from .jobs import JOBS_LOCK, save_job
from .markdown import format_markdown
from .tts import synth

SAMPLE_RATE = 24000


def ffmpeg_command(playlist: str):
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
        "-c:a", "aac", "-b:a", "64k",
        "-f", "hls", "-hls_time", SEG_SECONDS, "-hls_playlist_type", "event",
        "-hls_segment_type", "fmp4", "-hls_flags", "independent_segments",
        "-hls_fmp4_init_filename", "init.mp4", playlist,
    ]


def _run_job(job: dict) -> None:
    path = job["path"]
    outdir = os.path.join(DATA_DIR, path)
    os.makedirs(outdir, exist_ok=True)
    for filename in os.listdir(outdir):  # a job owns its directory
        if filename.endswith((".m4s", ".mp4", ".m3u8")):
            os.remove(os.path.join(outdir, filename))

    blocks = format_markdown(open(job["src"], encoding="utf-8").read())
    start, count = job.get("start", 0), job.get("count", 0)
    selected = blocks[start:start + count] if count else blocks[start:]
    job.update(blocks_total=len(selected), blocks_done=0, audio_seconds=0.0,
               state="running", error="")

    playlist = os.path.join(outdir, "index.m3u8")
    process = subprocess.Popen(ffmpeg_command(playlist), stdin=subprocess.PIPE)
    job["pid"] = process.pid
    started = time.time()
    try:
        for kind, text in selected:
            if job.get("stop_requested"):
                break
            wav = wave.open(io.BytesIO(synth(text, job.get("voice", "sky"))))
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise RuntimeError("unexpected WAV format from TTS")
            pad = PAD_HEADING if kind == "H" else PAD_PARAGRAPH
            frames = wav.readframes(wav.getnframes()) + b"\x00\x00" * int(SAMPLE_RATE * pad)
            process.stdin.write(frames)
            process.stdin.flush()
            seconds = len(frames) / 2 / SAMPLE_RATE
            with JOBS_LOCK:
                job["blocks_done"] += 1
                job["audio_seconds"] = round(job["audio_seconds"] + seconds, 1)
                job["last_text"] = text[:70]
            job["log"].append(f"[{job['blocks_done']:03d}/{job['blocks_total']}] {kind} "
                              f"{seconds:5.1f}s  ({time.time() - started:5.1f}s elapsed)")
            save_job(job)
    except Exception as exc:  # noqa: BLE001 - recorded on the job, shown in the UI
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["state"] = "failed"
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)  # finalise the playlist -> EXT-X-ENDLIST
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
        if job["state"] != "failed":
            job["state"] = "stopped" if job.get("stop_requested") else "finished"
        job["wall_seconds"] = round(time.time() - started, 1)
        job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        save_job(job)


def start_job(job: dict) -> None:
    """Render in the background; the HTTP handler returns 202 immediately."""
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
