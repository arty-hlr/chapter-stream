# chapter-stream

Turn a book chapter written in markdown into audio you can start listening to **while it is
still being synthesised** — and keep listening, seek, rewind and change speed — then keep the
same URL as an ordinary recording when rendering finishes.

One container. One `ffmpeg`. No media server, no second player, no database.

```
 markdown chapter
        │  format_markdown(): code/tables/images -> "… omitted.", links keep their label
        ▼
   text blocks ──► TTS (one block at a time) ──► WAV ──► raw PCM
                                                        │
                                                        ▼
                        ┌─────────────────────────────────────────────┐
                        │ ffmpeg  -f hls -hls_playlist_type event     │
                        │         -hls_time 2  -hls_list_size 0       │
                        └─────────────────────────────────────────────┘
                                     │                    │
                            index.m3u8 (grows)      segment-*.m4s
                                     │                    │
                                     ▼                    ▼
                            hls.js player in the browser (seek, 1×/1.25×/1.5×)
```

## Why an EVENT playlist

The interesting constraint is that the listener starts at the beginning, seconds after pressing
*start*, while the end of the chapter does not exist yet.

* `-hls_playlist_type event` and `-hls_list_size 0` keep **every** segment, so the playlist starts
  at segment 0: nothing is lost from the head of the chapter.
* The player only needs to re-fetch a small playlist; new segments appear at the end.
* When synthesis finishes, ffmpeg receives `SIGINT` and appends `EXT-X-ENDLIST`. The very same
  playlist is now a complete, seekable VOD — the URL never changes and no repackaging happens.

This replaces an earlier design (RTMP ingest into MediaMTX plus a separate player container) that
dropped the first seconds of the stream, required a second container, and needed a redirect to
make seeking usable.

## Quick start

```bash
git clone https://github.com/<you>/chapter-stream
cd chapter-stream

mkdir -p media                      # rendered audio, one directory per chapter
DATA_DIR=$PWD/media \
KNOWLEDGE_DIR=/path/to/books \
TTS_URL=https://tts.example.lan/v1/audio/speech \
python -m chapter_stream
# http://localhost:8080/
```

`KNOWLEDGE_DIR` is expected to look like this, one directory per book:

```
books/
├── Own-Your-Tech-Career/
│   └── full-chapters/
│       ├── OYTC_3_Network.md
│       └── OYTC_6_Show_up_as_a_professional.md
└── Aligning-Security-Operations-with-MITRE-ATTCK/
    └── full-chapters/
        └── ASOwMA_Chapter_10:_Validating_Any_Mappings.md
```

Chapter filenames are parsed for a number and a name (`OYTC_3_Network` → chapter 3, "Network";
`ASOwMA_Chapter_10:_Foo` → chapter 10, "Foo"). Front and back matter simply has no number.

With Docker:

```bash
docker build -t chapter-stream .
docker run --rm -p 8080:8080 \
  -v "$PWD/media:/data" -v /path/to/books:/knowledge:ro \
  -e TTS_URL=https://tts.example.lan/v1/audio/speech \
  chapter-stream
```

For a Traefik-fronted deployment, `docker-compose.example.yml` is the shape used in production.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `/data` | where rendered chapters are written (one directory per `book/chapter`) |
| `KNOWLEDGE_DIR` | `/knowledge` | root of the book library (read-only in practice) |
| `TTS_URL` | `https://audio.macstudio.lan/v1/audio/speech` | OpenAI-compatible speech endpoint |
| `TTS_API_KEY` | `audio` | bearer token sent to the TTS endpoint |
| `TTS_MODEL` | `omnivoice` | model name in the request body |
| `TTS_INSECURE` | `1` | skip TLS verification of the TTS host (home CAs, self-signed certs) |
| `SEG_SECONDS` | `2` | HLS segment length; shorter segments make the first audio appear sooner |
| `PORT` | `8080` | HTTP port |
| `STATIC_DIR` | `./static` next to the package | player assets, normally left alone |

The TTS endpoint must return **WAV** (24 kHz, mono, 16-bit) for a JSON body
`{"model": …, "voice": …, "input": "text"}` — that is the OpenAI `/v1/audio/speech` contract.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | landing page: library explorer, start form, delete buttons |
| `GET` | `/player?path=<book>/<chapter>` | player for one chapter |
| `GET` | `/<book>/<chapter>/index.m3u8` | HLS playlist (plus `*.m4s`, `init.mp4`) |
| `GET` | `/api/library` | books, chapters, and whether each has been rendered |
| `GET` | `/api/status` | job states, in memory and on disk |
| `POST` | `/api/start` | `{"book": "…", "chapter": "3", "voice": "sky", "start": 0, "count": 0}` |
| `POST` | `/api/stop` | `{"path": "…"}` — stop rendering, keep what exists |
| `POST` | `/api/delete` | `{"path": "…"}` — remove a chapter's audio |

`chapter` accepts a number (`3`), a filename (`OYTC_3_Network.md`) or a job path
(`own-your-tech-career/ch03-network`). `count: 0` renders the whole chapter; a non-zero `count`
with `start` renders a slice, which is handy for trying a voice on two paragraphs.

**One job at a time, deliberately.** A second `POST /api/start` while a render is running returns
`409` naming the running job. The TTS host is shared and single-threaded in practice; two parallel
renders would starve both buffers and neither would stay ahead of playback.

## Markdown policy

Chapters usually come from PDF extraction, so the input is messy. Anything that cannot be
*listened* to is replaced by a short spoken marker instead of being read symbol by symbol:

| Markdown | Spoken |
|---|---|
| fenced code | `python code omitted.` (language kept as label), else `code omitted.` |
| 4-space/tab indented code | `code omitted.` |
| table | `table omitted.` |
| image | `image omitted.` |
| `[label](url)` | `label` — URLs are never spoken |
| bare URL | dropped |
| `` `inline code` `` | the identifier, backticks removed |
| `**bold**`, `*italic*`, `~~strike~~` | markers removed |

Fences are matched even when they start mid-paragraph (`… the code. ``` void f() { … } ``` `),
which PDF extraction produces routinely. Consecutive list items deliberately stay in one block: a
pause between bullets reads worse than a slightly long sentence.

## Player behaviour

* Waits for **20 seconds** of rendered audio (`START_BUFFER`) before playing, however many blocks
  that takes — a single block is often not enough. Until then: `waiting for enough audio · 0:12 of 0:20`.
* Then `playing` / `paused` / `waiting` · how much audio is buffered ahead.
* Speeds 1×, 1.25×, 1.5×, persisted in `localStorage`.
* If the browser blocks autoplay, the status says `ready · … — press play` and any click starts it.
* A new job has no playlist for the first seconds; the player polls the URL until it exists and
  only then calls `hls.js loadSource()`. `startLoad()` cannot recover a manifest that failed to
  load — only `loadSource()` re-fetches it.
* It is installable as a PWA: the app serves `manifest.webmanifest`, a service worker and icons
  itself. The worker caches only the shell — never `/api/*`, `.m3u8`, `.m4s`.

## State and recovery

Job state is written to `<DATA_DIR>/<book>/<chapter>/job.json` after every block, so a restart
loses at most the block in flight. On start-up the registry is rebuilt from disk and any job left
in `running` is marked `interrupted`. Directories that hold a playlist but no `job.json` are still
listed, with duration derived from `#EXTINF` and completion derived from `EXT-X-ENDLIST`.

## Layout

```
chapter_stream/
├── __main__.py    python -m chapter_stream
├── config.py      environment-driven settings
├── jobs.py        registry + job.json persistence
├── library.py     books, chapters, slugs, job paths
├── markdown.py    markdown -> spoken text
├── tts.py         one TTS request
├── stream.py      job runner: TTS blocks -> ffmpeg -> HLS
└── server.py      HTTP routes, static files, JSON API
static/            player page, landing page, hls.js, PWA files
tests/             markdown policy and library parsing
```

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check .
pytest
```

Rendering needs `ffmpeg` on `PATH`. Tests do not touch the network.

## Known limits

* Chapters are rendered one at a time (see above) and the queue is the running job.
* No authentication. It is meant for a trusted network, behind a reverse proxy.
* The player assumes `hls.js`; Safari's native HLS works but the custom controls do not apply.
* Code that a PDF extraction re-encoded as *bullet list items* is still read aloud — that is
  content, not markup, and guessing would eventually swallow prose.
