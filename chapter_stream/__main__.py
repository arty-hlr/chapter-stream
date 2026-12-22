"""Entry point: ``python -m chapter_stream``."""

import os

from .config import DATA_DIR, PORT, TTS_URL
from .jobs import JOBS, load_jobs
from .server import make_server


def main() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    load_jobs()
    print(f"chapter-stream listening on :{PORT} (data={DATA_DIR}, tts={TTS_URL}, jobs={len(JOBS)})",
          flush=True)
    make_server(port=PORT).serve_forever()


if __name__ == "__main__":
    main()
