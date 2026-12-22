"""The markdown policy: what gets spoken, what gets a marker, what disappears."""

from chapter_stream.markdown import format_markdown


def texts(raw):
    return [text for _kind, text in format_markdown(raw)]


def test_fenced_code_keeps_language_as_label():
    assert texts("```python\nprint('hi')\n```") == ["python code omitted."]


def test_fenced_code_without_language():
    assert texts("```\nplain\n```") == ["code omitted."]


def test_tilde_fence():
    assert texts("~~~\nrm -rf /\n~~~") == ["code omitted."]


def test_fence_starting_mid_paragraph():
    raw = "Listing 11-7 shows the traversal code. ``` void f() { x(); } ```"
    assert texts(raw) == ["Listing 11-7 shows the traversal code.", "code omitted."]


def test_indented_code_block():
    raw = "Intro paragraph.\n\n    cmd.exe /c whoami\n    echo done\n\nAfter."
    assert texts(raw) == ["Intro paragraph.", "code omitted.", "After."]


def test_indented_list_is_not_treated_as_code():
    raw = "Intro.\n\n- bullet\n    - nested bullet"
    assert texts(raw) == ["Intro.", "bullet nested bullet"]


def test_table_becomes_marker():
    raw = "| Tool | Port |\n|---|---|\n| Traefik | 443 |"
    assert texts(raw) == ["table omitted."]


def test_image_becomes_marker():
    assert texts("![Architecture](../assets/arch.png)") == ["image omitted."]


def test_link_keeps_label_and_drops_url():
    assert texts("Install it [from the vendor](https://example.com/x) first.") == \
        ["Install it from the vendor first."]


def test_bare_url_is_dropped():
    assert texts("See https://example.com/x for details.") == ["See for details."]


def test_inline_code_keeps_identifier():
    assert texts("Set the `LOG_LEVEL` flag.") == ["Set the LOG_LEVEL flag."]


def test_emphasis_markers_removed():
    assert texts("This is **bold**, *italic* and ~~gone~~.") == ["This is bold, italic and gone."]


def test_backslash_escapes_unescaped():
    assert texts(r"The constant THREE\_HOURS\_IN\_SECONDS.") == ["The constant THREE_HOURS_IN_SECONDS."]


def test_bullets_stay_in_one_block():
    raw = "- one\n- two\n- three"
    assert texts(raw) == ["one two three"]


def test_heading_kind_is_marked():
    assert format_markdown("## 3.2 Tooling")[0][0] == "H"
    assert format_markdown("Ordinary prose.")[0][0] == "P"
