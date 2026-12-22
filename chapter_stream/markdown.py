"""Markdown -> spoken text.

The library this feeds is extracted from PDFs, so markdown arrives half-broken:
fences that start mid-paragraph, tables glued to prose, code re-encoded as bullet
lists. The policy is deliberately blunt — anything that cannot be *listened* to is
replaced by a short spoken marker, never read out symbol by symbol:

===============  =========================================
markdown         spoken
===============  =========================================
fenced code      ``python code omitted.`` (language kept), else ``code omitted.``
indented code    ``code omitted.``
table            ``table omitted.``
image            ``image omitted.``
``[label](url)`` label only — URLs are never spoken
bare URL         dropped (there is no label to keep)
``inline code``  the identifier, backticks removed
bold/italic      markers removed
===============  =========================================
"""

import re

# Two passes, because fences are sloppy in PDF-extracted books. The labelled form needs
# the language alone on the fence line (```python\n...); anything else — including a fence
# that starts mid-paragraph ("... the code. ``` void f() { ... } ```") — becomes an
# unlabelled block. Both close on the same fence by backreference.
FENCE_LANG_RE = re.compile(r"(`{3,}|~{3,})[ \t]*([A-Za-z0-9_+#.-]+)[ \t]*\n(?:(?!\1).)*?\1", re.S)
FENCE_RE = re.compile(r"(`{3,}|~{3,})(?:(?!\1).)*?\1", re.S)
IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK_RE = re.compile(r"\[([^\]]+)\]\((?:[^()\s]|\([^)]*\))*(?:\s+\"[^\"]*\")?\)")
REF_LINK_RE = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
INLINE_CODE_RE = re.compile(r"`([^`]+)`")
BARE_URL_RE = re.compile(r"<?https?://[^\s<>)]+>?")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
#: A block that is nothing but a heading in caps, e.g. "CHAPTER 4 TOOLS".
HEADING_RE = re.compile(r"^[A-Z][A-Z0-9 ,\-':]{4,}$")


def clean_block(block: str) -> str:
    """Strip the remaining markup from one paragraph or heading."""
    s = re.sub(r"^\s*[-*]\s+", "", block, flags=re.M)
    s = re.sub(r"[\uf0a1\uf0b1\u2022]", "", s)
    s = re.sub(r"^#+\s*", "", s, flags=re.M)
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", s)  # THREE\_HOURS -> THREE_HOURS
    s = s.replace("\u2014", " \u2014 ").replace("\u2013", " \u2014 ")
    s = re.sub(r"\s+-\s+(?=[A-Z])", " ", s)
    s = IMAGE_RE.sub(" image omitted. ", s)
    s = LINK_RE.sub(r"\1", s)
    s = REF_LINK_RE.sub(r"\1", s)
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = INLINE_CODE_RE.sub(r"\1", s)
    s = BARE_URL_RE.sub("", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", s)
    s = re.sub(r"~~([^~]+)~~", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def is_table(block: str) -> bool:
    """True when every line is piped and one of them is a ``|---|`` separator."""
    lines = [line for line in block.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    piped = [line for line in lines if line.strip().startswith("|")]
    return len(piped) == len(lines) and any(TABLE_SEP_RE.match(line) for line in lines)


def drop_indented_code(raw: str) -> str:
    """Replace 4-space/tab indented code groups with ``code omitted.``

    A group is only treated as code when none of its lines looks like a nested list
    item, table row or quote, so indented sub-bullets survive untouched.
    """
    lines = raw.splitlines()
    out, i = [], 0
    while i < len(lines):
        starts_code = re.match(r"^(    |\t)\S", lines[i]) and (i == 0 or not lines[i - 1].strip())
        if starts_code:
            j = i
            while j < len(lines) and (re.match(r"^(    |\t)", lines[j]) or not lines[j].strip()):
                j += 1
            body = [line for line in lines[i:j] if line.strip()]
            looks_like_markup = any(re.match(r"^\s{0,8}([-*+]\s|\d+\.\s|\||>|#)", line) for line in body)
            if body and not looks_like_markup:
                out.extend(["code omitted.", ""])
                i = j
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def format_markdown(raw: str):
    """Split a chapter into ``[(kind, spoken_text)]`` with ``kind`` in {"H", "P"}."""
    raw = FENCE_LANG_RE.sub(lambda m: f"\n\n{m.group(2)} code omitted.\n\n", raw)
    raw = FENCE_RE.sub("\n\ncode omitted.\n\n", raw)
    raw = drop_indented_code(raw)
    # Headings that the PDF extraction glued onto the previous paragraph.
    raw = re.sub(r"\s*##\s+(?=\d+\.[\d.]+)", "\n\n## ", raw)
    raw = re.sub(r"\s*##\s+(?=[A-Z]{3,})", "\n\n## ", raw)

    blocks = []
    for block in re.split(r"\n\s*\n", raw):
        block = block.strip()
        if not block:
            continue
        if is_table(block):
            blocks.append(("P", "table omitted."))
            continue
        kind = "H" if (block.startswith("#") or HEADING_RE.match(block)) else "P"
        text = clean_block(block)
        text = re.sub(r"^(!\s*)?code omitted\.$", "code omitted.", text)
        if text:
            blocks.append((kind, text))
    return blocks
