"""`lc setup`: find the writer's novel in a folder and prepare the workspace.

The writer points at the folder that holds the novel (say ``MyNovel/``). Setup:

1. looks at every document there (``.docx``, ``.odt``, ``.md``, ``.txt``);
2. groups the drafts of the novel: documents whose opening text overlaps the
   longest one, so notes, letters and other books stay apart;
3. takes the newest draft as the manuscript; files named as copies or backups
   ("Copy of", "(1)", "backup", "copia") are listed but never chosen while a
   real draft exists, and ``.docx`` is preferred, as the only format edited in place;
4. creates (or reuses) the workspace ``MyNovel/literary-critic/``, ingests the
   manuscript and anchors it.

A second run with nothing changed writes nothing.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import platform
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from litcritic import dc, ingest, metrics, rounds, settings, structure, word_live, workspace

WORKSPACE_DIR = "literary-critic"
SHINGLE = 5
SAME_NOVEL = 0.3  # share of the shorter text's shingles found in the other one
SAME_TEXT = 0.98  # an export of the same draft (Word file saved as .md): shared/all runs
FULL_DRAFT = 0.5  # a draft shorter than half the longest is an excerpt, never the manuscript
FORMATS = (".docx", ".odt", ".md", ".txt")
COPY = re.compile(
    r"^(copy|copia) (of|de) |\(\d+\)$|[\s_-](copy|copia)( \d+)?$"
    r"|(^|[\s_.-])(backup|respaldo|bak|autorecovery|recovered|recuperado)([\s_.-]|$)",
    re.I,
)


class SetupError(Exception):
    """Nothing to set up (no folder, no documents)."""


@dataclass(eq=False)
class Found:
    path: Path
    modified: float
    words: int
    shingles: set[int]  # hashed five-word runs of the whole text
    sample: list[str]  # opening words, for the language
    marked_copy: bool

    def as_json(self, folder: Path, similarity: float | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"path": _rel(folder, self.path), "modified": _iso(self.modified)}
        if similarity is not None:
            out["similarity"] = round(similarity, 2)
        return out


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rel(folder: Path, path: Path) -> str:
    """Paths as every other command takes them: from the novel's folder."""
    return str(path.relative_to(folder)) if path.is_relative_to(folder) else str(path)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFC", text).lower())


def _shingles(words: list[str]) -> set[int]:
    return {hash(tuple(words[i : i + SHINGLE])) for i in range(max(0, len(words) - SHINGLE + 1))}


def similarity(a: Found, b: Found) -> float:
    if not a.shingles or not b.shingles:
        return 0.0
    return len(a.shingles & b.shingles) / min(len(a.shingles), len(b.shingles))


def _documents(folder: Path) -> list[Path]:
    out = []
    for f in sorted(folder.iterdir()):
        if not f.is_file() or f.suffix.lower() not in FORMATS:
            continue
        if f.name.startswith(("~$", ".~lock.", ".")):
            continue  # Word / LibreOffice lock files, hidden files
        out.append(f)
    return out


LOCKED = ("permission denied", "being used by another process", "errno 13", "winerror 32")
TRIES = 3  # Word may hold the file for a moment while it saves


def _locked(exc: BaseException) -> bool:
    """The file is held open by another program (Word, a sync client), not unreadable."""
    return isinstance(exc, PermissionError) or any(m in str(exc).lower() for m in LOCKED)


def _read(path: Path, problems: dict[Path, str] | None = None) -> Found | None:
    """The document's words, or None; ``problems`` gets why it could not be read."""
    for attempt in range(TRIES):
        try:
            draft = ingest.read(path)
            break
        except (ingest.IngestError, OSError, ValueError) as exc:
            if _locked(exc) and attempt + 1 < TRIES:
                time.sleep(0.5)
                continue
            if problems is not None:
                problems[path] = "locked" if _locked(exc) else str(exc)
            return None
    words = _words(" ".join(p.text for p in draft.paragraphs))
    return Found(
        path,
        path.stat().st_mtime,
        len(words),
        _shingles(words),
        words[:3000],
        bool(COPY.search(path.stem)),
    )


def _version_number(path: Path) -> int:
    nums = re.findall(r"\d+", path.stem)
    return int(nums[-1]) if nums else 0


@dataclass
class Discovery:
    manuscript: Found
    versions: list[tuple[Found, float]]
    others: list[Found]


def _groups(found: list[Found]) -> list[list[Found]]:
    """Documents linked by shared text, directly or through another draft."""
    parent = list(range(len(found)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(found):
        for j in range(i + 1, len(found)):
            if similarity(a, found[j]) >= SAME_NOVEL:
                parent[root(j)] = root(i)
    groups: dict[int, list[Found]] = {}
    for i, f in enumerate(found):
        groups.setdefault(root(i), []).append(f)
    return list(groups.values())


def discover(folder: Path) -> Discovery:
    """The latest draft, its other versions (newest first) and unrelated documents.

    The novel is the group of related documents with the most text in all. Its
    manuscript is the newest full draft (not an excerpt, not a copy or backup
    while a real draft exists); a newer export with the same text as a ``.docx``
    leaves the ``.docx`` as the manuscript, since only it is edited in place.
    """
    problems: dict[Path, str] = {}
    found = [f for f in (_read(p, problems) for p in _documents(folder)) if f and f.words]
    if not found:
        locked = [p.name for p, why in problems.items() if why == "locked"]
        if locked:
            raise SetupError(_held(", ".join(locked)))
        raise SetupError(f"no document with text in {folder} (.docx, .odt, .md or .txt)")
    novel = max(_groups(found), key=lambda g: (sum(f.words for f in g), len(g)))
    longest = max(f.words for f in novel)
    full = [f for f in novel if f.words >= FULL_DRAFT * longest]
    real = [f for f in full if not f.marked_copy] or full

    def newest(fs: list[Found]) -> Found:
        return max(fs, key=lambda f: (f.modified, _version_number(f.path)))

    manuscript = newest(real)
    # A draft held open (Word) that is at least as new as the one picked may be the current
    # one: never take an older draft over it without saying so.
    held = [
        p
        for p, why in problems.items()
        if why == "locked" and _newer(p, manuscript) and _draft_name(p, novel)
    ]
    if held:
        raise SetupError(_held(", ".join(p.name for p in held)))
    docx = [f for f in real if f.path.suffix.lower() == ".docx"]
    if manuscript.path.suffix.lower() != ".docx" and docx:
        last_docx = newest(docx)
        a, b = manuscript.shingles, last_docx.shingles
        if len(a & b) >= SAME_TEXT * len(a | b):
            manuscript = last_docx
    versions = sorted(
        ((f, similarity(f, manuscript)) for f in novel if f is not manuscript),
        key=lambda v: -v[0].modified,
    )
    in_novel = {id(f) for f in novel}
    return Discovery(manuscript, versions, [f for f in found if id(f) not in in_novel])


def _name_key(path: Path) -> str:
    """The file name without version marks, copy words, digits or separators."""
    stem = re.sub(
        r"\b(v|ver|version|draft|borrador|final|copy|copia|backup)\b", " ", path.stem.lower()
    )
    return re.sub(r"[\W\d_]+", "", stem)


def _draft_name(path: Path, novel: list[Found]) -> bool:
    """A locked file named like one of the novel's drafts (its text cannot be read)."""
    key = _name_key(path)
    return any(difflib.SequenceMatcher(None, key, _name_key(f.path)).ratio() >= 0.6 for f in novel)


def _newer(path: Path, found: Found) -> bool:
    """The file at ``path`` was saved at or after ``found`` (or its date cannot be read)."""
    try:
        return path.stat().st_mtime >= found.modified
    except OSError:
        return True


def detect_language(words: list[str]) -> str:
    """The lexicon language whose stopwords are most frequent in these words."""
    scores = {}
    for lex in sorted(metrics.DATA.glob("lexicon_*.toml")):
        lang = lex.stem.removeprefix("lexicon_")
        stop = set(metrics.lexicon(lang).get("stopwords", []))
        scores[lang] = sum(w in stop for w in words)
    return max(scores, key=lambda k: scores[k]) if scores else "en"


def _slug(name: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-") or "novel"


def _title(path: Path) -> str:
    marker = r"[\s_-]*(v|version|versión|draft|borrador|rev)[\s_.-]*\d+$"
    stem = re.sub(marker, "", COPY.sub("", path.stem), flags=re.I)
    return " ".join(re.sub(r"[_]+", " ", stem).split()) or path.stem


def _word_lock(manuscript: Path) -> bool:
    """Word has the manuscript open (doc-control reads its lock file; .docx only)."""
    try:
        return bool(dc.run("doc.info", {"doc": str(manuscript)}).get("word_lock"))
    except dc.DocError:
        return False


def environment(folder: Path, manuscript: Path) -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "os": sys.platform,
        "folder_writable": os.access(folder, os.W_OK),
        "word_lock": _word_lock(manuscript),
    }


CHOICE = Path("state") / "manuscript.json"


def _held(names: str) -> str:
    return (
        f"another program has {names} open and is not letting it be read (usually Word "
        "while it saves, or the sync client), and it may be the current draft: tell the "
        "writer it is open in Word, ask them to save and close it, then call setup again; "
        "never work on an older draft instead without saying so"
    )


def _choose(found: Discovery, path: Path) -> Discovery:
    """The same discovery with the writer's file as the manuscript."""
    if path.name.startswith("~$"):
        real = path.with_name(path.name[2:])
        raise SetupError(
            f"{path.name} is Word's lock file, not a document: the manuscript is the file "
            f"beside it whose name ends the same way (like {real.name})"
        )
    group = [found.manuscript, *(f for f, _ in found.versions)]
    pool = [*group, *found.others]
    problems: dict[Path, str] = {}
    chosen = next((f for f in pool if f.path.resolve() == path.resolve()), None) or _read(
        path, problems
    )
    if problems.get(path) == "locked":
        raise SetupError(_held(path.name))
    if chosen is None or not chosen.words:
        why = f" ({problems[path]})" if path in problems else ""
        raise SetupError(f"{path} has no text this tool can read{why}")
    rest = [f for f in group if f is not chosen]
    versions = sorted(((f, similarity(f, chosen)) for f in rest), key=lambda v: -v[0].modified)
    return Discovery(chosen, versions, [f for f in found.others if f is not chosen])


def _recorded_choice(root: Path, found: Discovery) -> Path | None:
    """The file the writer chose before, unless a draft was saved after that choice."""
    try:
        data = json.loads((root / CHOICE).read_text(encoding="utf-8"))
        path, at = ingest.recorded_path(root, data["manuscript"]), float(data["chosen_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not path.is_file() or found.manuscript.modified > at:
        return None
    return path


def setup(
    folder: Path,
    prose: str = "",
    ack: bool = False,
    manuscript: Path | None = None,
    edit_in_place: str = "",
    state_root: Path | None = None,
    approach: str = "",
) -> dict[str, Any]:
    """Run discovery, create or reuse the workspace, ingest and anchor.

    ``manuscript`` overrides the file discovery picked, and is remembered until
    a draft is saved after it. ``prose`` ("on"/"off") changes the prose-suggestion
    setting (on needs ``ack``); ``edit_in_place`` ("yes"/"no") records whether
    approved changes may go into the writer's file. ``state_root`` puts the working folder
    elsewhere than beside the novel (where Controlled folder access protects the novel).
    """
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise SetupError(f"{folder} is not a folder")
    settings.check(prose, ack)
    root = state_root if state_root is not None else folder / WORKSPACE_DIR
    if approach and approach not in settings.APPROACHES:
        raise settings.SettingsError(f"the approach is one of {', '.join(settings.APPROACHES)}")
    if (
        manuscript is None
        and (prose or edit_in_place or approach)
        and (root / workspace.MANIFEST).is_file()
    ):
        return _record(
            folder, workspace.resolve(str(root)).root, prose, ack, edit_in_place, approach
        )
    found = discover(folder)
    if manuscript is not None:
        path = manuscript.expanduser()
        path = path if path.is_absolute() else folder / path
        if not path.is_file():
            raise SetupError(f"{path} does not exist")
        found = _choose(found, path)
    elif (chosen := _recorded_choice(root, found)) is not None:
        found = _choose(found, chosen)
    doc = found.manuscript.path
    if (root / workspace.MANIFEST).is_file():
        ws = workspace.resolve(str(root))
    else:
        ws = workspace.create(
            _slug(folder.name),
            _title(doc),
            detect_language(found.manuscript.sample),
            base=root.parent,
            folder=root.name,
        )
    if manuscript is not None:
        (ws.root / CHOICE).parent.mkdir(parents=True, exist_ok=True)
        choice = {"manuscript": ingest.stored_path(ws.root, doc), "chosen_at": time.time()}
        (ws.root / CHOICE).write_text(json.dumps(choice) + "\n", encoding="utf-8")
    result = ingest.ingest(doc, ws.root)
    structure_file = ws.root / "index" / result.version / "structure.json"
    if not result.unchanged or not structure_file.is_file():
        structure.build(ws.root, result.version)
    current = _settings(ws.root, prose, ack, edit_in_place, approach)
    out: dict[str, Any] = {
        "status": "ready",
        "workspace": _rel(folder, ws.root),
        "workspace_path": str(ws.root),  # what --workspace takes in every later command
        "manuscript": found.manuscript.as_json(folder),
        "version": result.version,
        "versions": [f.as_json(folder, sim) for f, sim in found.versions],
        "others": [_rel(folder, f.path) for f in found.others],
        "environment": environment(folder, doc),
        "language": str(ws.manifest.get("language", "")),
        "settings": current,
    }
    if current["prose_suggestions"] is False:
        # shown with the "who writes?" question, before the writer chooses
        out["ai_notice"] = settings.notice(out["language"] or "en")
    return out


def _settings(
    root: Path, prose: str, ack: bool, edit_in_place: str, approach: str = ""
) -> dict[str, Any]:
    """Record the writer's choices; the ones in force now."""
    if prose:
        settings.set_prose_suggestions(root, prose, ack, _language(root))
    if edit_in_place:
        settings.set_edit_in_place(root, edit_in_place == "yes", _language(root))
    if approach:
        settings.set_approach(root, approach, _language(root))
    try:
        now = settings.load(root)
        return {k: now[k] for k in ("prose_suggestions", "edit_in_place", "approach")}
    except settings.SettingsError as exc:  # a hand-edited profile: setup still works
        return {
            "prose_suggestions": False,
            "edit_in_place": None,
            "approach": None,
            "profile_error": str(exc),
        }


def _record(
    folder: Path, root: Path, prose: str, ack: bool, edit: str, approach: str = ""
) -> dict[str, Any]:
    """An answer to a setup question on a work already set up: the manuscript is not
    read again (that takes a minute on a long novel)."""
    return {
        "status": "saved",
        "workspace": _rel(folder, root),
        "workspace_path": str(root),
        "settings": _settings(root, prose, ack, edit, approach),
    }


def open_in_word() -> dict[str, Any]:
    """The documents open in Word that setup could work on, so the writer need not find
    the file: each with its folder (what ``--folder`` takes) and whether that folder
    was set up before. Empty when Word cannot be reached."""
    docs = [d for d in word_live.open_documents() if d.suffix.lower() in FORMATS]
    return {
        "status": "open_in_word",
        "documents": [
            {
                "path": str(d),
                "name": d.name,
                "folder": str(d.parent),
                "set_up": (d.parent / WORKSPACE_DIR / workspace.MANIFEST).is_file(),
            }
            for d in docs
        ],
    }


def _language(ws_root: Path) -> str:
    """The work's language (profile, then manifest), English when unknown."""
    try:
        return rounds.language(ws_root)
    except (OSError, ValueError):
        return "en"


def _cmd(args: argparse.Namespace) -> int:
    if args.from_word:
        print(json.dumps(open_in_word(), ensure_ascii=False, indent=1))
        return 0
    if args.folder is None:
        print(json.dumps({"status": "error", "message": "--folder or --from-word"}))
        return 2
    try:
        out = setup(
            args.folder,
            args.prose_suggestions or "",
            args.ack_ai_notice,
            args.manuscript,
            args.edit_in_place or "",
            approach=args.approach or "",
        )
    except settings.NoticeRequired as exc:
        lang = args.language or _language(args.folder.expanduser() / WORKSPACE_DIR)
        refused = {"status": "refused", "reason": "ai_notice", "message": str(exc)}
        print(json.dumps({**refused, "notice": settings.notice(lang)}, ensure_ascii=False))
        return 1
    except (
        SetupError,
        settings.SettingsError,
        workspace.WorkspaceError,
        ingest.IngestError,
        OSError,
        ValueError,
    ) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def register(sub: Any) -> None:
    p = sub.add_parser("setup", help="find the novel in a folder and prepare its workspace")
    p.add_argument("--folder", type=Path, default=None, help="the folder holding the novel")
    p.add_argument(
        "--from-word",
        action="store_true",
        help="list the documents open in Word, to set up from one of them",
    )
    p.add_argument("--manuscript", type=Path, default=None, help="the writer's choice of file")
    p.add_argument(
        "--edit-in-place",
        choices=("yes", "no"),
        default=None,
        help="approved changes may be written into the file (a backup is kept each time)",
    )
    p.add_argument(
        "--approach",
        choices=tuple(settings.APPROACHES),
        default=None,
        help="how to go through the novel: aspects, report, or both (the report first)",
    )
    p.add_argument(
        "--prose-suggestions",
        choices=tuple(settings.LEVELS),
        default=None,
        help="who writes: off (the writer), minor (small fixes), on (suggested wording)",
    )
    p.add_argument("--ack-ai-notice", action="store_true", help="the writer read the AI notice")
    p.add_argument("--language", default=None, help="language of the notice (default: the work's)")
    p.set_defaults(func=_cmd)
