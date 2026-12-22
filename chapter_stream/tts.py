"""The text-to-speech call: one block in, one WAV out."""

import json
import ssl
import time
import urllib.request

from .config import TTS_INSECURE, TTS_KEY, TTS_MODEL, TTS_URL

_SSL_CONTEXT = ssl._create_unverified_context() if TTS_INSECURE else None


def synth(text: str, voice: str = "sky", retries: int = 3) -> bytes:
    """Synthesise one block and return WAV bytes.

    Retries with a linear back-off: the TTS host is shared, so a transient 5xx or a
    slow first token is normal and must not fail the whole chapter.
    """
    body = json.dumps({"model": TTS_MODEL, "voice": voice, "input": text}).encode()
    last_error = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(
                TTS_URL,
                data=body,
                headers={"Authorization": f"Bearer {TTS_KEY}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=300, context=_SSL_CONTEXT) as response:
                data = response.read()
            if data[:4] != b"RIFF":
                raise RuntimeError(data[:200].decode("utf-8", "replace"))
            return data
        except Exception as exc:  # noqa: BLE001 - retried below, re-raised at the end
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"TTS failed after {retries} attempts: {last_error}") from last_error
