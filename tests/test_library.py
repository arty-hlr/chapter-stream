"""Library parsing: slugs, display names, and chapter numbering."""

import pytest

from chapter_stream.library import nice, parse_chapter, slugify


@pytest.mark.parametrize("raw, expected", [
    ("Own-Your-Tech-Career", "own-your-tech-career"),
    ("ASOwMA_Chapter_10: Foo", "asowma-chapter-10-foo"),
    ("  --already--dashed--  ", "already-dashed"),
    ("", "x"),
])
def test_slugify(raw, expected):
    assert slugify(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("Own-Your-Tech-Career", "Own Your Tech Career"),
    ("ASOwMA_Chapter_10:_Foo", "ASOwMA Chapter 10: Foo"),
    ("", ""),
])
def test_nice(raw, expected):
    assert nice(raw) == expected


@pytest.mark.parametrize("stem, expected", [
    ("OYTC_3_Network", (3, "Network")),
    ("ASOwMA_Chapter_10:_Validating_Any_Mappings", (10, "Validating_Any_Mappings")),
    ("DtDW_11._Linux_and_Esxi_Ransomware", (11, "Linux_and_Esxi_Ransomware")),
    ("Chapter_00_malware-analysis-primer", (0, "malware-analysis-primer")),
    ("ERT_Appendix_A_Walking_Deck_Slides", (0, "ERT_Appendix_A_Walking_Deck_Slides")),
])
def test_parse_chapter(stem, expected):
    assert parse_chapter(stem) == expected
