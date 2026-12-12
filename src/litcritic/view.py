"""The Codex as read-only SQL: the query surface the LLM and every tool use.

``View`` builds an in-memory SQLite database (Python's standard ``sqlite3``)
from the Codex and the synced draft. Nothing is written to disk: the Codex
files stay the only storage, and the view is rebuilt on each load. The table
layout below is the contract (``SCHEMA_VERSION``); callers write SQL against it.

Computed tables (tokens, n-grams, mentions, co-presence) are built only when a
query names them. The connection refuses writes, attachments and pragmas, and
stops any query that runs longer than ``TIMEOUT`` seconds.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import tomllib
from collections.abc import Sequence
from itertools import combinations
from pathlib import Path
from typing import Any

from litcritic import query, textstats, workspace
from litcritic import spans as spanlib
from litcritic.codex import Codex
from litcritic.textstats import WORD, strip_accents

SCHEMA_VERSION = 1
TIMEOUT = 2.0
NGRAM_MAX = 4
TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*|\d+|[^\w\s]")

BASE = """
CREATE TABLE works(id TEXT, title TEXT, author TEXT, kind TEXT, series TEXT,
                   language TEXT, draft TEXT);
CREATE TABLE paragraphs(idx INTEGER PRIMARY KEY, anchor TEXT UNIQUE, part INTEGER,
                        chapter TEXT, scene TEXT, words INTEGER, text TEXT);
CREATE TABLE chapters(id TEXT PRIMARY KEY, idx INTEGER, title TEXT, words INTEGER,
                      first_idx INTEGER, last_idx INTEGER);
CREATE TABLE scenes(id TEXT PRIMARY KEY, chapter TEXT, idx INTEGER, words INTEGER,
                    first_idx INTEGER, last_idx INTEGER);
CREATE TABLE items(id TEXT PRIMARY KEY, type TEXT, status TEXT, text TEXT, by TEXT,
                   rev INTEGER, fields_json TEXT);
CREATE TABLE spans(item_id TEXT, k INTEGER, start_idx INTEGER, start_off INTEGER,
                   end_idx INTEGER, end_off INTEGER, words INTEGER, state TEXT);
CREATE TABLE links(src TEXT, rel TEXT, dst TEXT);
CREATE VIEW para_pos AS
  SELECT idx, SUM(words) OVER (ORDER BY idx) - words AS word0, words FROM paragraphs;
CREATE INDEX spans_item ON spans(item_id);
CREATE INDEX spans_start ON spans(start_idx);
CREATE INDEX links_src ON links(src);
CREATE INDEX links_dst ON links(dst);
"""

# Computed tables: (columns, index column, what it is). Built only when a query names them.
COMPUTED: dict[str, tuple[tuple[str, ...], str, str]] = {
    "tokens": (
        ("para_idx", "pos", "form", "norm", "is_word"),
        "norm",
        "every word, number and punctuation mark; pos counts all tokens in the paragraph;"
        " norm = lower case, no accents",
    ),
    "ngrams": (
        ("n", "norm", "para_idx", "pos"),
        "norm",
        f"word sequences of 2..{NGRAM_MAX} inside a paragraph (norm forms);"
        " pos is the tokens.pos of the first word",
    ),
    "mentions": (
        ("entity_id", "para_idx", "off", "form", "scene", "via"),
        "entity_id",
        "where each entity's name, alias or title appears (off = character offset in the"
        " paragraph; via = name, alias or title; whole words, longest match first; a title"
        " counts only in a scene where the entity is also named)",
    ),
    "copresence": (
        ("a", "b", "scene", "chapter"),
        "a",
        "pairs of entities mentioned in the same scene (a < b)",
    ),
    "speech": (
        ("para_idx", "words"),
        "para_idx",
        "words of speech found in each paragraph's text (dashes, '--', quotes or"
        " guillemets; the same detection as lc metrics); no row for a paragraph without"
        " speech",
    ),
    "changes": (
        (
            "at",
            "draft",
            "item",
            "type",
            "op",
            "by",
            "status",
            "text",
            "fields_json",
            "before_status",
            "before_text",
            "before_fields_json",
        ),
        "item",
        "the Codex change log: op is add, update or sync (a retirement is an update to"
        " status 'retired'); before_* are NULL for an add",
    ),
}
STRING = re.compile(r"'(?:[^']|'')*'")
TABLE_REF = re.compile(r"\b(?:from|join)\s+\"?(\w+)", re.I)


class ViewError(Exception):
    """A query cannot run."""


def norm(word: str) -> str:
    return strip_accents(word).casefold()


def _phrase_sql(text: Any) -> str | None:
    """SQL ``phrase(x)``: the words of x in norm form, as ngrams.norm stores them."""
    return None if text is None else " ".join(norm(w) for w in WORD.findall(str(text)))


def _norm_sql(text: Any) -> str | None:
    """SQL ``norm(x)``: lower case, no accents, single spaces (as tokens.norm)."""
    return None if text is None else " ".join(norm(str(text)).split())


FIRST_WORD = re.compile(r"\w+")
VIA_RANK = {"name": 0, "alias": 1, "title": 2}


def _form_rx(form: str, fold: bool) -> re.Pattern[str]:
    body = r"\s+".join(map(re.escape, form.split()))
    return re.compile(body + r"(?!\w)", re.I if fold else 0)


def mention_rows(
    paragraphs: Sequence[str], scenes: Sequence[str], entities: Sequence[Any]
) -> list[tuple[str, int, int, str, str, str]]:
    """The reference index: ``(entity_id, para_idx, off, form, scene, via)`` rows.

    Every entity's name, aliases and titles (``fields``) are matched as whole words;
    names and aliases ignore case unless the entity sets ``exact_case``, titles always
    ignore case (a title opens sentences). Forms of all entities are pooled and the
    longest match wins at each position, so ``Henry Jekyll`` is one mention, never
    also ``Jekyll`` or ``Henry``; a form two entities share is a mention of each.
    A title ("the doctor") counts only inside a scene where the same entity is also
    mentioned by name or alias, so a generic role phrase does not hit every doctor.
    """
    # first word (casefolded) -> [(length, pattern, entity id, via)], longest first
    table: dict[str, list[tuple[int, re.Pattern[str], str, str]]] = {}
    for ent in entities:
        f = ent.fields
        exact = bool(f.get("exact_case"))
        seen: set[str] = set()
        forms = [(f.get("name", ""), "name")]
        forms += [(a, "alias") for a in f.get("aliases", [])]
        forms += [(t, "title") for t in f.get("titles", [])]
        for form, via in forms:
            form = " ".join(form.split())
            first = FIRST_WORD.search(form)
            key = form.casefold()
            if not first or key in seen:
                continue
            seen.add(key)
            fold = via == "title" or not exact
            entry = (len(form), _form_rx(form, fold), ent.id, via)
            table.setdefault(first.group().casefold(), []).append(entry)
    for entries in table.values():
        entries.sort(key=lambda x: (-x[0], VIA_RANK[x[3]]))
    rows: list[tuple[str, int, int, str, str, str]] = []
    titles: list[tuple[str, int, int, str, str, str]] = []
    named: set[tuple[str, str]] = set()  # (scene, entity) mentioned by name or alias
    for i, p in enumerate(paragraphs):
        scene = scenes[i]
        end = 0
        for w in FIRST_WORD.finditer(p):
            at = w.start()
            if at < end or (at and (p[at - 1].isalnum() or p[at - 1] == "_")):
                continue
            options = table.get(w.group().casefold())
            if not options:
                continue
            best = -1
            for _, rx, eid, via in options:
                m = rx.match(p, at)
                if m is None or m.end() < best:
                    continue
                best = m.end()
                row = (eid, i, at, m.group(), scene, via)
                (titles if via == "title" else rows).append(row)
                if via != "title":
                    named.add((scene, eid))
            if best > 0:
                end = best
    rows += [r for r in titles if (r[4], r[0]) in named]
    rows.sort(key=lambda r: (r[1], r[2], r[0]))
    return rows


class View:
    def __init__(self, work_root: Path, cx: Codex | None = None) -> None:
        self.root = work_root
        self.cx = cx or Codex(work_root)
        ix = query.load(work_root, self.cx.draft, codex=False)
        self.text = spanlib.Text(ix.paragraphs, ix.anchors, self.cx.draft)
        self.structure = json.loads(
            (work_root / "index" / self.cx.draft / "structure.json").read_text(encoding="utf-8")
        )
        # No statement cache: a write prepared while building must never be reused later.
        self.conn = sqlite3.connect(":memory:", cached_statements=0)
        self.built: set[str] = set()
        self._writable = True
        self.conn.set_authorizer(self._authorize)
        self.conn.create_function("norm", 1, _norm_sql, deterministic=True)
        self.conn.create_function("phrase", 1, _phrase_sql, deterministic=True)
        self.conn.executescript(BASE)
        self._fill_base()
        self._views()
        self._seal()

    # -- guards ----------------------------------------------------------------

    def _seal(self) -> None:
        """Back to read-only; setting the authorizer again expires prepared statements."""
        self._writable = False
        self.conn.set_authorizer(self._authorize)

    def _authorize(self, action: int, *args: Any) -> int:
        if self._writable:
            return sqlite3.SQLITE_OK
        allowed = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION)
        if action in allowed:
            return sqlite3.SQLITE_OK
        recursive = getattr(sqlite3, "SQLITE_RECURSIVE", 33)
        return sqlite3.SQLITE_OK if action == recursive else sqlite3.SQLITE_DENY

    # -- building --------------------------------------------------------------

    def _fill_base(self) -> None:
        c, meta = self.conn, self._work_meta()
        c.execute(
            "INSERT INTO works VALUES (?,?,?,?,?,?,?)",
            (
                meta.get("id") or meta.get("slug") or self.root.name,
                meta.get("title", ""),
                meta.get("author", ""),
                meta.get("kind", "novel"),
                meta.get("series", ""),
                meta.get("language", ""),
                self.cx.draft,
            ),
        )
        anchors = self.text.anchors
        rows = []
        for i, (a, p) in enumerate(zip(anchors, self.text.paragraphs, strict=True)):
            part = re.match(r"p(\d+)\.", a)
            rows.append(
                (
                    i,
                    a,
                    int(part.group(1)) if part else 0,
                    query.chapter_key(a),
                    a.rsplit(".p", 1)[0],
                    len(WORD.findall(p)),
                    p,
                )
            )
        c.executemany("INSERT INTO paragraphs VALUES (?,?,?,?,?,?,?)", rows)
        for k, ch in enumerate(self.structure["chapters"]):
            cid = query.chapter_key(ch["id"])
            c.execute(
                "INSERT INTO chapters VALUES (?,?,?,?,?,?)",
                (cid, k, ch["title"], ch["words"], ch["start"], ch["end"]),
            )
            for n, sc in enumerate(ch["scenes"]):
                c.execute(
                    "INSERT INTO scenes VALUES (?,?,?,?,?,?)",
                    (sc["id"], cid, n, sc["words"], sc["start"], sc["end"]),
                )
        items, span_rows, link_rows = [], [], []
        for it in self.cx.items.values():
            items.append(
                (
                    it.id,
                    it.type,
                    it.status,
                    it.text,
                    it.by,
                    it.rev,
                    json.dumps(it.fields, ensure_ascii=False),
                )
            )
            for k, s in enumerate(it.spans):
                span_rows.append((it.id, k, *self._span_row(s)))
            link_rows += [(it.id, x["rel"], x["to"]) for x in it.links]
        c.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?)", items)
        c.executemany("INSERT INTO spans VALUES (?,?,?,?,?,?,?,?)", span_rows)
        c.executemany("INSERT INTO links VALUES (?,?,?)", link_rows)

    def _work_meta(self) -> dict[str, Any]:
        f = self.root / workspace.MANIFEST
        return tomllib.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}

    def _span_row(self, s: spanlib.Span) -> tuple[Any, ...]:
        t = self.text
        i0, i1 = t.index.get(s.start.para), t.index.get(s.end.para)
        if s.draft != t.draft or i0 is None or i1 is None:
            return (None, None, None, None, 0, s.state)
        g0, g1 = t.starts[i0] + s.start.off, t.starts[i1] + s.end.off
        return (i0, s.start.off, i1, s.end.off, len(WORD.findall(t.joined[g0:g1])), s.state)

    def _views(self) -> None:
        for name, t in self.cx.types.items():
            cols = ", ".join(f"json_extract(i.fields_json, '$.{c}') AS \"{c}\"" for c in t.columns)
            self.conn.execute(
                f'CREATE VIEW "v_{name}" AS SELECT i.id, i.status, i.text,'  # noqa: S608  name and columns are NAME-regex validated type identifiers (load_types)
                f" {cols + ',' if cols else ''}"
                " (SELECT start_idx FROM spans s WHERE s.item_id = i.id AND s.k = 0) AS para_idx,"
                " (SELECT COALESCE(SUM(words), 0) FROM spans s WHERE s.item_id = i.id) AS words"
                f" FROM items i WHERE i.type = '{name}'"
            )

    def _need(self, sql: str) -> None:
        named = {m.lower() for m in TABLE_REF.findall(STRING.sub("''", sql))}
        for name in COMPUTED:
            if name in named and name not in self.built:
                self._build(name)

    def _build(self, name: str) -> None:
        if name == "ngrams" and "tokens" not in self.built:
            self._build("tokens")
        if name == "copresence" and "mentions" not in self.built:
            self._build("mentions")
        cols, key, _ = COMPUTED[name]
        self._writable = True
        try:
            self.conn.execute(f"CREATE TABLE {name}({', '.join(cols)})")
            try:
                getattr(self, f"_build_{name}")()
                self.conn.execute(f"CREATE INDEX {name}_{key} ON {name}({key})")
            except BaseException:
                self.conn.execute(f"DROP TABLE {name}")
                raise
            self.built.add(name)
        finally:
            self._seal()

    def _build_changes(self) -> None:
        def cell(x: Any) -> Any:
            ok = x is None or isinstance(x, (str, int, float))
            return x if ok else json.dumps(x, ensure_ascii=False)

        rows = []
        log = self.cx.root / "changes.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
        for line in lines:
            try:
                e = json.loads(line)
                after, before = e.get("after") or {}, e.get("before") or {}
                row = (
                    e["at"],
                    e.get("draft"),
                    e["item"],
                    after.get("type"),
                    e["op"],
                    e.get("by"),
                    after.get("status"),
                    after.get("text"),
                    after.get("fields", {}),
                    before.get("status"),
                    before.get("text"),
                    before.get("fields"),
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # a damaged log line is skipped; `lc codex check` reports the Codex
            rows.append(tuple(cell(x) for x in row))
        self.conn.executemany(f"INSERT INTO changes VALUES ({','.join('?' * 12)})", rows)  # noqa: S608  only "?" placeholders are interpolated

    def _build_tokens(self) -> None:
        rows = []
        for i, p in enumerate(self.text.paragraphs):
            for pos, m in enumerate(TOKEN.finditer(p)):
                w = m.group()
                rows.append((i, pos, w, norm(w), 1 if WORD.fullmatch(w) else 0))
        self.conn.executemany("INSERT INTO tokens VALUES (?,?,?,?,?)", rows)

    def _build_speech(self) -> None:
        rows = []
        for i, p in enumerate(self.text.paragraphs):
            n = sum(len(textstats.words(sp)) for sp in textstats.dialogue_spans(p))
            if n:
                rows.append((i, n))
        self.conn.executemany("INSERT INTO speech VALUES (?,?)", rows)

    def _build_ngrams(self) -> None:
        rows = []
        cur = self.conn.execute(
            "SELECT para_idx, pos, norm FROM tokens WHERE is_word = 1 ORDER BY para_idx, pos"
        )
        by_para: dict[int, list[tuple[int, str]]] = {}
        for i, pos, w in cur:
            by_para.setdefault(i, []).append((pos, w))
        for i, words in by_para.items():
            for n in range(2, NGRAM_MAX + 1):
                for k in range(len(words) - n + 1):
                    gram = " ".join(w for _, w in words[k : k + n])
                    rows.append((n, gram, i, words[k][0]))
        self.conn.executemany("INSERT INTO ngrams VALUES (?,?,?,?)", rows)

    def _build_mentions(self) -> None:
        ents = [e for e in self.cx.of_type("entity") if e.status != "retired"]
        scenes = [a.rsplit(".p", 1)[0] for a in self.text.anchors]
        rows = mention_rows(self.text.paragraphs, scenes, ents)
        self.conn.executemany("INSERT INTO mentions VALUES (?,?,?,?,?,?)", rows)

    def _build_copresence(self) -> None:
        by_scene: dict[tuple[str, str], set[str]] = {}
        cur = self.conn.execute(
            "SELECT DISTINCT m.entity_id, p.scene, p.chapter FROM mentions m"
            " JOIN paragraphs p ON p.idx = m.para_idx"
        )
        for ent, scene, chapter in cur:
            by_scene.setdefault((scene, chapter), set()).add(ent)
        rows = [
            (a, b, scene, chapter)
            for (scene, chapter), ents in by_scene.items()
            for a, b in combinations(sorted(ents), 2)
        ]
        self.conn.executemany("INSERT INTO copresence VALUES (?,?,?,?)", rows)

    # -- querying --------------------------------------------------------------

    def run(
        self,
        sql: str,
        params: dict[str, Any] | Sequence[Any] = (),
        max_rows: int | None = None,
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Columns and rows of one read-only query (at most ``max_rows`` + 1 rows when set)."""
        self._need(sql)
        deadline = time.monotonic() + TIMEOUT
        self.conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        try:
            cur = self.conn.execute(sql, params)
            rows = cur.fetchall() if max_rows is None else cur.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as exc:
            if time.monotonic() > deadline:
                raise ViewError(f"query stopped after {TIMEOUT:g} s; narrow it") from exc
            raise ViewError(str(exc)) from exc
        finally:
            self.conn.set_progress_handler(None, 0)
        cols = [d[0] for d in cur.description or []]
        return cols, rows

    def schema(self) -> str:
        """The documented tables and views, for the LLM writing a query."""
        lines = [f"codex_schema = {SCHEMA_VERSION}  (read-only SQLite; json_extract available)"]
        self._writable = True  # PRAGMA table_info is refused to queries
        try:
            lines += self._describe()
        finally:
            self._seal()
        for name, (cols, _, doc) in COMPUTED.items():
            lines.append(f"{name}({', '.join(cols)})  -- computed: {doc}")
        return "\n".join(lines)

    def _describe(self) -> list[str]:
        lines = []
        for (name,) in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            " AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ):
            if name in COMPUTED:
                continue
            cols = [r[1] for r in self.conn.execute(f'PRAGMA table_info("{name}")')]
            lines.append(f"{name}({', '.join(cols)})")
        return lines


def max_rows(budget: int) -> int:
    """How many rows a budget can show at most (one token per row, at least)."""
    return max(1, budget - query.FOOTER_RESERVE)


def cell(v: Any) -> Any:
    return v.hex() if isinstance(v, bytes) else v


def table(cols: list[str], rows: Sequence[tuple[Any, ...]], budget: int, more: bool) -> str:
    """Rows as ``a | b | c`` lines, cut to the token budget with a footer.

    ``more`` says the query had rows beyond those passed in.
    """
    out = query.Out(budget)
    out.add(" | ".join(cols))
    shown = 0
    for r in rows:
        line = " | ".join("" if v is None else str(cell(v)) for v in r)
        if not out.add(line):
            if shown == 0:
                out.add_cut(line)
                shown = 1
            break
        shown += 1
    if shown < len(rows) or more:
        return out.finish("… more rows; add LIMIT, narrow the query or raise --budget")
    return out.finish()
