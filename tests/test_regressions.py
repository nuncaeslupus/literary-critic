"""Regression tests for defects found in code review."""

import subprocess
from pathlib import Path

import pytest

from litcritic import (
    change,
    checklist,
    cli,
    codex,
    docx_out,
    guard,
    ingest,
    query,
    rounds,
    spans,
    workspace,
)


def _git_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def test_staged_non_ascii_and_spaced_paths_are_scanned(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "r")
    (repo / "notas ñ.md").write_text("Ramón here\n++Ramón again\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    files = guard.staged_changes(repo)
    assert list(files) == ["notas ñ.md"]
    assert "++Ramón again" in files["notas ñ.md"]
    assert len(guard.check(files, ["Ramon"])) == 1  # path clean; content flagged
    files_all = guard.tracked_files(repo)
    assert "Ramón" in files_all["notas ñ.md"]


def test_added_lines_skip_only_the_header() -> None:
    diff = "--- a/x\n+++ b/x\n@@ -0,0 +1,2 @@\n+++plus\n+text\n"
    assert guard._added_lines(diff) == "++plus\ntext"


def test_explicit_missing_terms_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        guard.read_terms([], [tmp_path / "missing.txt"])


def test_workspace_outside_home_is_registered_for_guard(tmp_path: Path) -> None:
    ws = workspace.create("n", "Title", "es", tmp_path / "drive")
    assert ws.guard_terms_file in guard.default_term_files(tmp_path)


def test_tilde_base_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # where Windows looks
    monkeypatch.chdir(tmp_path)
    ws = workspace.create("n", "T", "en", Path("~/novels"))
    assert ws.root == (tmp_path / "novels" / "n").resolve()
    assert not (tmp_path / "~").exists()


def test_title_with_quotes_gives_valid_manifest(tmp_path: Path) -> None:
    ws = workspace.create("n", 'The "Big" One\\', "en", tmp_path)
    assert ws.manifest["title"] == 'The "Big" One\\'


def test_plan_rejects_bad_mode_and_disabled(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = tmp_path / "p.toml"
    prof.write_text('mode = "reader_report"\ndisabled = ["nope.x"]\n', encoding="utf-8")
    assert cli.main(["checklist", "plan", "--profile", str(prof)]) == 2
    err = capsys.readouterr().err
    assert "unknown mode" in err and "unknown disabled" in err


def test_bad_types_reported_not_crashing(tmp_path: Path) -> None:
    (tmp_path / "areas").mkdir()
    (tmp_path / "traits.toml").write_text("[trait]\nx = 1\n", encoding="utf-8")
    (tmp_path / "metrics.toml").write_text("", encoding="utf-8")
    (tmp_path / "areas" / "a.toml").write_text(
        'id = "a"\ntitle = "t"\nstage = "Scene"\norder = "ten"\npurpose = "p"\n', encoding="utf-8"
    )
    cat = checklist.load(tmp_path)
    assert any("order an integer" in e for e in cat.errors)


def test_plan_refuses_invalid_catalogue(tmp_path: Path) -> None:
    (tmp_path / "areas").mkdir()
    assert cli.main(["checklist", "plan", "--root", str(tmp_path)]) == 2


def test_docx_comments_after_an_approved_file_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved change written into the file moves the draft's snapshot and text
    together: the comments copy still works, and ingesting the file again is no new draft."""
    from test_docx_cli import _plain, _workspace

    p1 = "Era una tarde fria de otoño y nadie salía de casa."
    ws, doc = _workspace(tmp_path, _plain(p1, "La calle seguía vacía."), anchor=True)
    old = (ws / "manuscript" / "v001.docx").read_bytes()
    change.propose(ws, "fria", "fría", by="writer")
    assert change.approve(ws, "C1")[1] == 0
    assert (ws / "manuscript" / "v001.docx").read_bytes() == doc.read_bytes() != old
    assert ingest.read(ws / "manuscript" / "v001.docx").paragraphs[0].text == (
        p1.replace("fria", "fría")
    )
    ix = query.load(ws)
    where = spans.make(
        spans.Text(ix.paragraphs, ix.anchors, "v001"), "v001", ix.anchors[1], 0, ix.anchors[1], 8
    )
    fields = {
        "level": "scene",
        "severity": "medium",
        "check": "scene-craft.purpose",
        "confidence": 0.9,
        "effort": "S",
        "why": "Motivo.",
    }
    codex.Codex.init(ws, "v001").add("issue", "Punto", fields, [where])
    rounds.build(ws)
    out, _n = docx_out.build(ws)
    assert out.is_file()
    again = ingest.ingest(doc, ws)
    assert again.unchanged and again.version == "v001"

    # A work an older release left with its text ahead of its snapshot heals on ingest.
    (ws / "manuscript" / "v001.docx").write_bytes(old)
    again = ingest.ingest(doc, ws)
    assert again.unchanged and again.version == "v001"
    assert (ws / "manuscript" / "v001.docx").read_bytes() == doc.read_bytes()

    # Stopped after the snapshot: the next ingest finishes the text and meta.
    change.propose(ws, "vacía", "desierta", by="writer")
    monkeypatch.setattr(ingest, "refresh", lambda *_a: False)
    assert change.approve(ws, "C2")[1] == 0
    (ws / "manuscript" / "v001.docx").write_bytes(doc.read_bytes())
    again = ingest.ingest(doc, ws)
    assert again.version == "v001" and "desierta" in (ws / "text" / "v001.txt").read_text("utf-8")
