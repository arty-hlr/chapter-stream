"""The knowledge library: books, chapters, and the job path each chapter maps to.

A chapter's job path is ``<book-slug>/ch<NN>-<chapter-slug>``, so the identifier
that appears in the API, in the URL and on disk is the same string.
"""

import os
import re

from .config import KNOWLEDGE_DIR
from .jobs import walk_jobs


def slugify(text: str) -> str:
    """Filesystem- and URL-safe: lowercase, runs of non-alphanumerics to one dash."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return re.sub(r"-{2,}", "-", slug) or "x"


def nice(text: str) -> str:
    """Separators to spaces, case as authored ('Own-Your-Tech-Career' keeps capitals)."""
    words = [w for w in re.split(r"[-_\s]+", text.strip()) if w]
    out = " ".join(words)
    return (out[:1].upper() + out[1:]) if out else out


def parse_chapter(stem: str):
    """Return ``(number, name)`` for a chapter filename stem.

    'OYTC_3_Network' -> (3, 'Network'); 'ASOwMA_Chapter_10:_Foo' -> (10, 'Foo');
    'DtDW_11._Linux_and_Esxi_Ransomware' -> (11, 'Linux and Esxi Ransomware').
    Front and back matter keep number 0 and their full stem as the name.
    """
    match = re.match(r"^(?:[A-Za-z0-9]+_)?0*(\d+)[._\- )]+(.+)$", stem)
    if match:
        return int(match.group(1)), match.group(2)
    match = re.search(r"chapter[ _-]*0*(\d+)", stem, re.I)
    if match:
        rest = re.sub(r"^[\s:_-]+", "", stem[match.end():])
        return int(match.group(1)), (rest or stem)
    match = re.match(r"^(?:ch(?:apter)?[ _-]?)0*(\d+)$", stem, re.I)
    if match:
        return int(match.group(1)), ""
    return 0, stem


def library() -> dict:
    """Books found under KNOWLEDGE_DIR, with their chapters and job paths."""
    books = []
    if not os.path.isdir(KNOWLEDGE_DIR):
        return {"books": books}
    rendered = set(walk_jobs())
    for book_name in sorted(os.listdir(KNOWLEDGE_DIR)):
        book_dir = os.path.join(KNOWLEDGE_DIR, book_name)
        if not os.path.isdir(book_dir) or book_name.startswith("."):
            continue
        chapter_dir = next((os.path.join(book_dir, sub) for sub in ("full-chapters", "chapters_raw")
                            if os.path.isdir(os.path.join(book_dir, sub))), None)
        if not chapter_dir:
            continue
        chapters = []
        for filename in sorted(os.listdir(chapter_dir)):
            if not filename.endswith(".md"):
                continue
            number, name = parse_chapter(filename[:-3])
            chapter_slug = f"ch{number:02d}-{slugify(name)}" if number else slugify(name)
            path = f"{slugify(book_name)}/{chapter_slug}"
            chapters.append({
                "file": filename,
                "num": number,
                "name": nice(name) if name else f"Chapter {number}",
                "path": path,
                "ready": path in rendered,
                "src": os.path.join(chapter_dir, filename),
            })
        if chapters:
            chapters.sort(key=lambda chapter: (chapter["num"], chapter["name"]))
            books.append({"slug": slugify(book_name), "title": nice(book_name),
                          "dir": book_dir, "chapters": chapters})
    return {"books": books}


def resolve_chapter(book: str, chapter: str):
    """Find a book and chapter from a slug, a filename, a job path, or just a number."""
    for entry in library()["books"]:
        if entry["slug"] != slugify(book) and slugify(entry["title"]) != slugify(book):
            continue
        for candidate in entry["chapters"]:
            if chapter in (candidate["file"], candidate["path"],
                           candidate["path"].split("/")[-1], os.path.basename(candidate["src"])):
                return entry, candidate
        match = re.match(r"^(?:ch(?:apter)?[ _-]?)?0*(\d+)$", chapter, re.I)
        if match:
            for candidate in entry["chapters"]:
                if candidate["num"] == int(match.group(1)):
                    return entry, candidate
    return None, None
