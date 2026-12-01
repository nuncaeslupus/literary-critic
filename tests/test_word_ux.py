"""Writer-facing Word behaviour: locate on the phrase, loose quotes, body paragraph
numbers, a draft held open in Word, the places card and the folder picker (Word mocked)."""

import subprocess
from pathlib import Path

import pytest
from test_setup import _novel_folder, _put

from litcritic import docx_cli, folders, ingest, mcp, query, setup, word_live

UI = Path(mcp.__file__).with_name("ui") / "places.html"


# -- #273 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("«Ya voy, dijo»", "Ya voy, dijo"),
        ("“Ya voy”", "Ya voy"),
        ("«Ya voy… dijo ella»", "Ya voy"),
        ("Ya voy... dijo ella", "Ya voy"),
        ("«…dijo ella con calma»", "dijo ella con calma"),
    ],
)
def test_loose_quotes_drop_marks_and_ellipsis(raw: str, want: str) -> None:
    assert want in docx_cli.loose_quotes(raw)


def test_loose_quotes_of_a_plain_quote_is_empty() -> None:
    assert docx_cli.loose_quotes("Ya voy") == []


def test_a_quoted_target_is_matched_loosely(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def resolve(doc: Path, quote: str, prefix: str = "", suffix: str = "") -> str:
        seen.append(quote)
        if quote != "Ya voy":
            raise docx_cli.NotOnce(0)
        return "p3#abcd:10-16"

    monkeypatch.setattr(docx_cli, "_resolve", resolve)
    at, matched = docx_cli._resolve_loose(Path("x.docx"), "«Ya voy… dijo»")
    assert (at, matched) == ("p3#abcd:10-16", "Ya voy")
    assert seen[0] == "«Ya voy… dijo»"

    def nothing(doc: Path, quote: str, prefix: str = "", suffix: str = "") -> str:
        raise docx_cli.NotOnce(0)

    monkeypatch.setattr(docx_cli, "_resolve", nothing)
    with pytest.raises(docx_cli.NotOnce):
        docx_cli._resolve_loose(Path("x.docx"), "«no está»")


def test_a_quote_lands_on_the_phrase_not_the_paragraph_start(tmp_path: Path) -> None:
    found = {
        "path": str(tmp_path / "N.docx"),
        "at": "p3#abcd",
        "range": "p3#abcd:120-130",
        "find": "una frase",
        "unique": True,
    }
    req = word_live._request("locate", found)
    assert req is not None and req["at"] == "p3#abcd:120-130"
    plain = word_live._request("locate", {k: v for k, v in found.items() if k != "range"})
    assert plain is not None and plain["at"] == "p3#abcd"
    loc = {"chapter": "1", "first_words": "a b c d", "last_words": "e f g h", "page": 2}
    shown = word_live.place({**found, "locator": loc}, "es")
    assert shown["at"] == "p3#abcd:120-130"


def _index(anchors: list[str]) -> query.Index:
    ix = object.__new__(query.Index)
    ix.anchors = anchors
    ix.paragraphs = [f"text {a}" for a in anchors]
    return ix


def test_paragraph_n_of_a_chapter_does_not_count_the_heading_or_subtitle() -> None:
    anchors = [
        "c03.s0.p1",  # title
        "c03.s0.p2",  # subtitle
        "c03.s1.p1",
        "c03.s1.p2",
        "c03.s2.p1",
    ]
    ix = _index(anchors)
    assert query.paragraph_range(ix, "c03.p1") == range(2, 3)
    assert query.paragraph_range(ix, "c03.p3") == range(4, 5)
    assert query.paragraph_range(ix, "c03.s1.p1") == range(2, 3)  # real anchors unchanged
    with pytest.raises(KeyError):
        query.paragraph_range(ix, "c03.p4")


def test_locate_description_answers_in_the_writers_language() -> None:
    tool = next(t for t in mcp.tools(_grant()) if t.name == "locate")
    assert "Done." not in tool.description
    assert "writer's own language" in tool.description


def _grant() -> folders.Grant:
    return folders.Grant([])


# -- #274 -----------------------------------------------------------------------


def test_setup_never_picks_an_older_draft_over_one_open_in_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _novel_folder(tmp_path)
    newest = _put(folder, "MyNovel_v3.docx", (folder / "MyNovel_v3.docx").read_bytes(), 30)
    real = ingest.read

    def held(path: Path, *a: object, **k: object) -> ingest.Draft:
        if path == newest:
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "read", held)
    monkeypatch.setattr(setup, "TRIES", 1)
    with pytest.raises(setup.SetupError, match=r"another program has .*MyNovel_v3\.docx") as err:
        setup.discover(folder)
    assert "open in Word" in str(err.value) and "older draft" in str(err.value)


def test_a_held_file_older_than_the_draft_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _novel_folder(tmp_path)
    oldest = min(folder.glob("*.docx"), key=lambda p: p.stat().st_mtime)
    real = ingest.read

    def held(path: Path, *a: object, **k: object) -> ingest.Draft:
        if path == oldest:
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "read", held)
    monkeypatch.setattr(setup, "TRIES", 1)
    assert setup.discover(folder).manuscript.path != oldest


def test_an_unrelated_document_open_in_word_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _novel_folder(tmp_path)
    other = _put(folder, "Invoice March.docx", (folder / "MyNovel_v3.docx").read_bytes(), 30)
    real = ingest.read

    def held(path: Path, *a: object, **k: object) -> ingest.Draft:
        if path == other:
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "read", held)
    monkeypatch.setattr(setup, "TRIES", 1)
    assert setup.discover(folder).manuscript.path != other


# -- #275 -----------------------------------------------------------------------


def test_places_card_speaks_plainly_and_hides_when_empty() -> None:
    html = UI.read_text(encoding="utf-8")
    assert "Word no está abierto" in html and "Word is not open" in html
    assert "Opening in Word…" in html and "Abriendo en Word…" in html
    assert '"✗ " + ((reply.error' not in html  # no raw code on the button
    assert "No places to show." not in html
    assert 'display = "none"' in html
    assert 'document.body.style.display = ""' in html


def test_places_passes_the_writers_language_to_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = {
        "status": "ok",
        "writer": "1. x",
        "language": "es",
        "live": {"tool": "live_places", "arguments": {"doc": "N.docx", "places": []}},
    }
    monkeypatch.setattr(mcp, "_json_run", lambda *a, **k: out)
    assert mcp.places(None, "w", ["c01"])["language"] == "es"


def test_folder_picker_starts_at_the_named_folder_in_the_writers_language(
    tmp_path: Path,
) -> None:
    seen: dict[str, str] = {}

    def fake(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        env = kw["env"]
        assert isinstance(env, dict)
        seen.update(env)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"")

    assert folders.pick_folder(fake, str(tmp_path), "es") == ""
    assert seen["LITCRITIC_PICK_START"] == str(tmp_path)
    assert seen["LITCRITIC_PICK_PROMPT"] == "Elige la carpeta que contiene tu novela"
    assert "SelectedPath" in folders.PICKER
    folders.pick_folder(fake)
    assert seen["LITCRITIC_PICK_PROMPT"].startswith("Choose")
