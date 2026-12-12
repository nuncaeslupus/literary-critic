"""Property/fuzz tests: whatever bytes a manuscript holds, reading it succeeds or raises
the documented ``IngestError``; nothing else may escape.

Inputs are random bytes and garbled text; no manuscript content is involved.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from litcritic import ingest

_SETTINGS = settings(max_examples=200, deadline=None)
_FRAGMENTS = st.sampled_from(
    ["\r\n", "\r", "\x00", "​", "­", "﻿", "<w:p>", "PK\x03\x04", "# ", "\n\n", "\t"]
)
_TEXT = st.lists(st.one_of(st.text(max_size=60), _FRAGMENTS), max_size=20).map("".join)


@_SETTINGS
@given(
    text=_TEXT,
    suffix=st.sampled_from([".txt", ".md"]),
    enc=st.sampled_from(["utf-8", "cp1252", "utf-16"]),
)
def test_garbled_text_manuscript(text: str, suffix: str, enc: str) -> None:
    data = text.encode(enc, errors="replace")
    try:
        draft = ingest.read(Path(f"draft{suffix}"), data)
    except ingest.IngestError:
        return
    assert all("\n" not in p.text for p in draft.paragraphs)


@_SETTINGS
@given(data=st.binary(max_size=400), suffix=st.sampled_from([".docx", ".odt", ".txt", ".md"]))
def test_arbitrary_bytes_manuscript(data: bytes, suffix: str) -> None:
    with contextlib.suppress(ingest.IngestError):  # the documented refusal
        ingest.read(Path(f"draft{suffix}"), data)


@_SETTINGS
@given(text=st.text(max_size=200))
def test_clean_is_idempotent(text: str) -> None:
    once = ingest.clean(text)
    assert ingest.clean(once) == once
