"""Environment-driven configuration.

Every value here can be set from the environment; defaults match the Docker image
(``/data`` and ``/knowledge`` are the mount points documented in the README).
"""

import os
import re
from pathlib import Path

DATA_DIR = os.environ.get("DATA_DIR", "/data")
KNOWLEDGE_DIR = os.environ.get("KNOWLEDGE_DIR", "/knowledge")

TTS_URL = os.environ.get("TTS_URL", "https://audio.macstudio.lan/v1/audio/speech")
TTS_KEY = os.environ.get("TTS_API_KEY", "audio")
TTS_MODEL = os.environ.get("TTS_MODEL", "omnivoice")
# The TTS host usually serves a private CA certificate; do not verify it by default.
TTS_INSECURE = os.environ.get("TTS_INSECURE", "1") == "1"

#: Player assets live next to the package in the repo, ``/app/static`` in the image.
STATIC_DIR = os.environ.get("STATIC_DIR") or str(Path(__file__).resolve().parent.parent / "static")

#: HLS segment length in seconds. Shorter segments mean the playlist appears sooner.
SEG_SECONDS = os.environ.get("SEG_SECONDS", "2")

#: Silence inserted after each block so the narrator breathes between paragraphs.
PAD_HEADING = 0.55
PAD_PARAGRAPH = 0.75

PORT = int(os.environ.get("PORT", "8080"))

#: A job path is ``book/chapter`` — one or two safe segments, no traversal.
PATH_RE = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+){0,2}$")
