"""Bounded LLM packets for the literary index: plan, render, import.

The LLM never reads the novel through ad hoc calls. ``plan`` splits the work
into packets of bounded size and writes ``<ws>/index/work/plan.json``:

- **entities** packets: the pre-pass candidate list (most frequent names first),
  cut into self-contained packets of at most ``ENTITY_CAP`` tokens;
- **scenes** packets: consecutive scenes up to ``SCENE_TEXT_CAP`` tokens of text,
  never splitting a scene; a scene over the cap gets a packet of its own, and one
  over ``SPLIT_AT`` is cut at paragraph boundaries into parts;
- one **names** packet (an entities packet on the strong tier) when scene answers
  queued ``new_names``: proper names the scene text uses and its ``known:`` line
  lacks. Scene answers never create entities; their names wait in ``plan.json``
  (``new_names``) until the next ``plan`` packs them, with their count and contexts
  in the draft, for the strong tier to resolve.

``render`` prints one packet: short instructions, the closed JSON answer schema
(``schemas/index-<kind>-answer.schema.json``) and the inputs, nothing else.
``import_answer`` validates an answer, anchors every quote exactly (a quote
missing or ambiguous in its scene refuses the answer, naming the field) and
writes all of the packet's items in one Codex batch, all or nothing. Raw answers
are kept under ``index/work/answers/`` for audit.

Tokens are estimated as characters / 4, like the pre-pass.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from litcritic import prepass, query, structure, validate, view
from litcritic import spans as spanlib
from litcritic.codex import Codex, CodexError, Item
from litcritic.workspace import write_atomic

PLAN_SCHEMA = 1
ENTITY_CAP = 6000  # tokens per rendered entity packet
SCENE_TEXT_CAP = 8000  # tokens of scene text per scene packet
SPLIT_AT = 11000  # a scene above this many tokens is cut at paragraph boundaries
PACKET_MAX = 12000  # no rendered packet exceeds this
KNOWN_CAP = 300  # tokens for the names an entity packet shares with the others
KNOWN_LINES_CAP = 1500  # tokens for the known entities listed under the scenes of a packet
SETUP_LINES_CAP = 300  # tokens for the open setups listed in a scene packet
LINK_LINES_CAP = 6000  # tokens for the setups and payoffs listed in the links packet
LINK_QUOTE = 160  # characters of each setup's or payoff's own words shown there
SCENES_PER_PACKET = 40  # the answer schema allows 60
FACT_NAMES = 12  # names and speakers listed per scene
NAMES_PACKET = "n1"  # the packet resolving names queued by scene answers
LINKS_PACKET = "l1"  # the packet linking payoffs that scene packets left unlinked
STATUSES = ("todo", "done", "failed")
# what a re-plan keeps of an unchanged packet: its state and its cost record
KEPT = ("status", "items", "error", "out_tokens", "prints", "imports", "started", "finished")
KIND_SCHEMA = {
    "entities": "index-entities-answer",
    "scenes": "index-scenes-answer",
    "links": "index-links-answer",
}
# Model tier per packet kind, named, never a model id (spec, open question 1): cheap
# (Haiku-class), standard (Sonnet-class), strong (the session's best). Entity resolution
# needs the strong tier: a cheap model agreed only 0.73 recall / 0.69 precision with a
# strong one on a real manuscript (D-4). Scene packets need the standard tier: against a
# strong reference on a real manuscript the cheap tier left pov out in first-person
# scenes (5/18 right) and missed half the setups; the standard tier agreed on >= 17/18
# scenes per field once told to always give pov.
TIERS = ("cheap", "standard", "strong")
TIER = {"entities": "strong", "scenes": "standard", "links": "strong"}

INSTRUCTIONS = {
    "entities": (
        "Task: decide which candidates are characters, places, objects, groups or motifs "
        "of the novel; put the rest in rejects. One entry per entity: name = its fullest "
        "usual name; aliases = its other names and nicknames below; titles = role phrases "
        'the text uses as a name for it ("the doctor"), apart from aliases. A generic role '
        "phrase (the doctor, the man, the girl) is a reject unless the text consistently "
        "uses it for one character. A place or group is an entity only if a scene happens "
        "there or it acts or recurs (named in 2 or more places); a passing mention is a "
        "reject. One person under two names the text keeps apart (a "
        "double identity) is two entities: give the second same_as = the first's name. "
        "If a candidate is another form of a name under Other names, give that exact name "
        "with your forms as aliases. quote (optional) = exact words of the text naming it, "
        "for a name that is not a candidate."
    ),
    "scenes": (
        "Task: one entry per scene below; facts only, never prose for the novel. "
        "pov: always; whose eyes the scene is told through; first person: "
        '"narrator (first person)", plus the name if the text gives it. '
        "location: where the scene happens, not where a character lives or comes from. "
        "time: when the scene's main action happens (not an opening frame, a memory or "
        'a dream unless that is the scene), as precise as the text allows, else "unspecified". '
        "summary: what happens and what changes, who does what to whom (check who is who "
        "against known and speakers), no interpretation. "
        "setups: only details planted for a later scene, never one resolved in the same "
        "scene, never a theme. side payoff only in the scene that resolves a setup, "
        "pays_off = that setup's label or id (Open setups lists earlier ones). "
        "new_names: proper names (capitalised names of people or places) the scene uses "
        "that known lacks, as written; never roles, relations, titles or common nouns "
        "(the doctor, her mother, the mayor, the house). Every quote: exact words copied "
        "from that scene, enough to occur only once in it."
    ),
    "links": (
        "Task: scenes were read apart, so these payoffs found no setup. For each payoff "
        "below, give the id of the open setup it resolves, if one is listed; a setup is "
        "always earlier in the book than its payoff. Leave out a payoff that resolves "
        "none of them; never guess."
    ),
}


class PacketError(Exception):
    """The packet engine cannot do what was asked."""


class Refused(Exception):
    """An answer is refused; ``path`` names the field."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path, self.reason = path, reason


tokens = prepass.estimate_tokens


def work_dir(ws_root: Path) -> Path:
    return ws_root / "index" / "work"


def plan_path(ws_root: Path) -> Path:
    return work_dir(ws_root) / "plan.json"


# --- the draft -------------------------------------------------------------------


@dataclass
class Draft:
    version: str
    paragraphs: list[str]
    anchors: list[str]
    scenes: list[dict[str, Any]]  # {id, start, end, words}
    pre: dict[str, Any]  # the pre-pass document

    def text(self) -> spanlib.Text:
        return spanlib.Text(self.paragraphs, self.anchors, self.version)


def load_draft(ws_root: Path, version: str | None = None, fresh: bool = False) -> Draft:
    """A draft with its scenes and pre-pass (run and written when ``fresh`` or missing)."""
    version = version or structure.latest_version(ws_root)
    ix = query.load(ws_root, version, codex=False)
    pre_file = work_dir(ws_root) / "prepass.json"
    pre: dict[str, Any] | None = None
    if not fresh and pre_file.is_file():
        pre = json.loads(pre_file.read_text(encoding="utf-8"))
        if pre.get("stats", {}).get("version") != version:
            pre = None
    if pre is None:
        pre = prepass.run(ws_root, version)
        prepass.write(ws_root, pre)
    scenes = prepass._scene_list(ix.chapters, len(ix.paragraphs))
    return Draft(version, ix.paragraphs, ix.anchors, scenes, pre)


# --- planning --------------------------------------------------------------------


def _render_params(pre: dict[str, Any]) -> tuple[list[int], int]:
    """Contexts per candidate and words per side, as the pre-pass budget left them."""
    cands = pre["candidates"]
    r = pre.get("render", {})
    nsnip = [len(c["snippets"]) for c in cands]
    left = int(r.get("one_context", 0))
    for i, c in enumerate(cands):
        if left <= 0:
            break
        if nsnip[i] == 2 and c["count"] >= 2:
            nsnip[i] = 1
            left -= 1
    return nsnip, int(r.get("side_words", prepass.SNIPPET_SIDE))


def _candidate_cost(c: dict[str, Any], k: int, side: int) -> int:
    """Characters a candidate adds to the rendered list."""
    if c["count"] < 2:
        return len(c["name"]) + 2
    return len(prepass._render_lines([c], [k], side)) - len(prepass._render_lines([], [], side))


def entity_groups(pre: dict[str, Any], cap: int = ENTITY_CAP) -> list[tuple[int, int]]:
    """Ranges of the (frequency-sorted) candidates, one per entity packet, each
    rendering to at most ``cap`` tokens; sizes are balanced, frequent names first."""
    cands = pre["candidates"]
    if not cands:
        return []
    nsnip, side = _render_params(pre)
    costs = [_candidate_cost(c, k, side) for c, k in zip(cands, nsnip, strict=True)]
    fixed = len(_entity_frame("e00", 9, 9, "v000", "")) + len(prepass._render_lines([], [], side))
    known = KNOWN_CAP * 4 + 20
    room = cap * 4 - fixed
    total = sum(costs)
    if total <= room:
        return [(0, len(cands))]
    room -= known  # several packets: each lists the names of the others
    cum = [0]
    for c in costs:
        cum.append(cum[-1] + c)
    n = max(2, math.ceil(total / room))
    while n < len(cands):
        cuts = [0]
        for k in range(1, n):
            at = bisect.bisect_left(cum, total * k / n, lo=cuts[-1] + 1, hi=len(cands))
            if at > cuts[-1] + 1 and abs(cum[at - 1] - total * k / n) <= abs(
                cum[at] - total * k / n
            ):
                at -= 1
            cuts.append(at)
        cuts.append(len(cands))
        groups = [(cuts[k], cuts[k + 1]) for k in range(n) if cuts[k + 1] > cuts[k]]
        if all(cum[b] - cum[a] <= room for a, b in groups):
            return groups
        n += 1
    return [(i, i + 1) for i in range(len(cands))]


def scene_units(draft: Draft, only: set[str] | None = None) -> list[dict[str, Any]]:
    """Scenes as packet units ``{scene, paras: [lo, hi], tokens, words[, part: [k, n]]}``;
    a scene over ``SPLIT_AT`` tokens becomes parts cut at paragraph boundaries."""
    out: list[dict[str, Any]] = []
    paras = draft.paragraphs
    for sc in draft.scenes:
        if only is not None and sc["id"] not in only:
            continue
        lo, hi = sc["start"], min(sc["end"], len(paras) - 1)
        if hi < lo:
            continue
        size = [len(paras[i]) + 1 for i in range(lo, hi + 1)]
        words = draft.pre["scenes"].get(sc["id"], {}).get("words", 0)
        toks = tokens("\n".join(paras[lo : hi + 1]))
        if toks <= SPLIT_AT or hi == lo:
            out.append({"scene": sc["id"], "paras": [lo, hi], "tokens": toks, "words": words})
            continue
        n = math.ceil(toks / SCENE_TEXT_CAP)
        total = sum(size)
        cuts = [lo]
        acc = 0
        for i in range(lo, hi + 1):
            acc += size[i - lo]
            if len(cuts) < n and acc >= total * len(cuts) / n and i < hi:
                cuts.append(i + 1)
        bounds = [*cuts, hi + 1]
        parts = [(bounds[k], bounds[k + 1] - 1) for k in range(len(cuts))]
        for k, (a, b) in enumerate(parts, 1):
            out.append(
                {
                    "scene": sc["id"],
                    "paras": [a, b],
                    "tokens": tokens("\n".join(paras[a : b + 1])),
                    "words": sum(len(p.split()) for p in paras[a : b + 1]),
                    "part": [k, len(parts)],
                }
            )
    return out


def scene_groups(units: list[dict[str, Any]], cap: int = SCENE_TEXT_CAP) -> list[list[int]]:
    """Consecutive units grouped up to ``cap`` text tokens; a part or an oversized
    scene stands alone."""
    groups: list[list[int]] = []
    acc = 0
    for i, u in enumerate(units):
        cur = groups[-1] if groups else None
        alone = "part" in u or (cur is not None and "part" in units[cur[0]])
        if cur is None or alone or acc + u["tokens"] > cap or len(cur) >= SCENES_PER_PACKET:
            groups.append([i])
            acc = u["tokens"]
        else:
            cur.append(i)
            acc += u["tokens"]
    return groups


def scene_hashes(draft: Draft) -> dict[str, str]:
    """A short hash of every scene's text, by scene id."""
    out: dict[str, str] = {}
    for sc in draft.scenes:
        body = "\n".join(draft.paragraphs[sc["start"] : sc["end"] + 1])
        out[sc["id"]] = hashlib.sha1(body.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    return out


def _previous_hashes(ws_root: Path, version: str) -> set[str] | None:
    """Scene hashes of the draft the last plan was made for, or, when that plan is for
    this very draft, the ones it compared against; None when no plan recorded any."""
    path = plan_path(ws_root)
    if not path.is_file():
        return None
    prev = json.loads(path.read_text(encoding="utf-8"))
    same = prev.get("draft") == version
    base = prev.get("base_hashes") if same else prev.get("scene_hashes")
    if not isinstance(base, dict):
        return None
    out = dict(base)
    if not same:  # scenes a packet of that plan never imported were not indexed
        for p in prev.get("packets", []):
            if p["kind"] == "scenes" and p["status"] != "done":
                for u in p["inputs"]["units"]:
                    out.pop(u["scene"], None)
    return set(out.values())


def relink_scenes(cx: Codex, draft: Draft, base: set[str]) -> int:
    """Point scene items at the scenes whose text they describe when the scene moved
    or changed id (an inserted or moved scene): the item's span carries the signature of
    the text it was made from. Only scenes whose text hash is in ``base`` are matched;
    the item's label takes the scene's new id and a stale ``needs_reread`` is cleared.
    Returns how many items were updated."""
    sig: dict[str, Item] = {}
    for it in cx.live("scene"):
        if len(it.spans) == 1:
            sig.setdefault(it.spans[0].sha1 or it.spans[0].exact, it)
    text = draft.text()
    hashes = scene_hashes(draft)
    taken: set[str] = set()
    updates: list[Item] = []
    for sc in draft.scenes:
        if hashes[sc["id"]] not in base:
            continue
        lo, hi = sc["start"], min(sc["end"], len(draft.paragraphs) - 1)
        if hi < lo:
            continue
        span = spanlib.make(
            text, draft.version, draft.anchors[lo], 0, draft.anchors[hi], len(draft.paragraphs[hi])
        )
        found = sig.get(span.sha1 or span.exact)
        if found is None or found.id in taken:
            continue
        it = found
        taken.add(it.id)
        cur = it.spans[0]
        label = it.text.split(": ", 1)
        new_text = f"{sc['id']}: {label[1]}" if len(label) == 2 else it.text
        same_place = (cur.start.para, cur.end.para, cur.state) == (
            span.start.para,
            span.end.para,
            "ok",
        )
        if same_place and new_text == it.text:
            continue
        copy = Item.from_json(it.as_json())
        copy.spans, copy.text = [span], new_text
        if copy.status == "needs_reread":
            copy.status = "active"
        updates.append(copy)
    if updates:
        cx.replace_all(updates, op="relink", by="script")
    return len(updates)


def changed_scenes(
    ws_root: Path, draft: Draft, cx: Codex | None = None, base: set[str] | None = None
) -> set[str]:
    """Scenes to read again after a new draft: those whose text is not in the draft the
    previous plan covered (``base``: its scene hashes), those with no scene item yet
    (new), and those holding the spans of items the last ``lc codex sync`` flagged
    because their text changed or went (not items that only depend on a changed one)."""
    cx = cx or Codex(ws_root)
    queue = cx.root / "reread.jsonl"
    if not queue.is_file() and base is None:
        raise PacketError("no sync data: run `lc codex sync` after ingesting the new draft")
    out: set[str] = set()
    if base is not None:
        out.update(sid for sid, h in scene_hashes(draft).items() if h not in base)
    have = cx.scenes_by_unit(draft.anchors)
    out.update(sc["id"] for sc in draft.scenes if sc["id"] not in have)
    if base is not None or not queue.is_file():
        return out  # the text hashes decide; the sync queue only matters without them
    rows = [json.loads(line) for line in queue.read_text("utf-8").splitlines() if line]
    pos = {a: i for i, a in enumerate(draft.anchors)}
    scene_of: dict[int, str] = {}
    for sc in draft.scenes:
        for i in range(sc["start"], sc["end"] + 1):
            scene_of[i] = sc["id"]
    for row in rows:
        item = cx.items.get(row["item"])
        if item is None or row.get("reason") == "depends":
            continue
        for s in item.spans:
            if s.draft != draft.version:
                continue
            i0, i1 = pos.get(s.start.para), pos.get(s.end.para)
            if i0 is None or i1 is None:
                continue
            out.update(scene_of[i] for i in range(i0, i1 + 1) if i in scene_of)
    return out


REJECT_GROWTH = 3  # a rejected name comes back when it is this many times as frequent...
REJECT_MORE = 5  # ...and has at least this many more occurrences than when rejected


def _norm(name: str) -> str:
    return " ".join(name.casefold().split())


def rejects_path(ws_root: Path) -> Path:
    return work_dir(ws_root) / "rejects.json"


def load_rejects(ws_root: Path) -> dict[str, dict[str, Any]]:
    """Names an entity answer rejected: normalised name -> ``{draft, count}``."""
    path = rejects_path(ws_root)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data) if isinstance(data, dict) else {}


def _record_rejects(ws_root: Path, ans: dict[str, Any], draft: Draft, cx: Codex) -> int:
    """Remember the rejected names that are candidates, with how often they occur."""
    by_form: dict[str, dict[str, Any]] = {}
    for c in draft.pre["candidates"]:
        for f in [c["name"], *c.get("forms", [])]:
            by_form.setdefault(_norm(f), c)
    known = {_norm(f) for f in _forms(cx)}
    rejects = load_rejects(ws_root)
    n = 0
    for name in ans.get("rejects", []):
        key = _norm(name)
        c = by_form.get(key)
        if c is None or key in known:
            continue
        rejects[key] = {"draft": draft.version, "count": c["count"]}
        n += 1
    if n:
        path = rejects_path(ws_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(rejects, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return n


def _without_rejected(pre: dict[str, Any], rejects: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The pre-pass minus rejected candidates, unless one grew sharply since."""
    if not rejects:
        return pre
    keep = []
    for c in pre["candidates"]:
        was = rejects.get(_norm(c["name"]))
        if was is not None:
            old = int(was.get("count", 0))
            if not (c["count"] >= REJECT_GROWTH * old and c["count"] - old >= REJECT_MORE):
                continue
        keep.append(c)
    if len(keep) == len(pre["candidates"]):
        return pre
    budget = int(pre.get("stats", {}).get("text_tokens", 0) * prepass.DEFAULT_SHARE)
    return {**pre, "candidates": keep, "render": prepass.render(keep, budget)}


def _uncovered(pre: dict[str, Any], cx: Codex, scenes: set[str]) -> dict[str, Any]:
    """The pre-pass reduced to the candidates in ``scenes`` that no Codex entity
    (name, alias or title) covers yet, with the render budget recomputed."""
    known = set(_forms(cx))
    for e in cx.live("entity"):
        known.update(t.casefold() for t in e.fields.get("titles", []))
    names = {n for sid in scenes for n in pre["scenes"].get(sid, {}).get("names", [])}
    keep = [
        c
        for c in pre["candidates"]
        if c["name"] in names
        and not any(f.casefold() in known for f in [c["name"], *c.get("forms", [])])
    ]
    budget = int(pre.get("stats", {}).get("text_tokens", 0) * prepass.DEFAULT_SHARE)
    return {**pre, "candidates": keep, "render": prepass.render(keep, budget)}


def plan(ws_root: Path, changed: bool = False, version: str | None = None) -> dict[str, Any]:
    """Run the pre-pass, split the work into packets and write ``plan.json``."""
    draft = load_draft(ws_root, version, fresh=True)
    try:
        cx = Codex(ws_root)
    except CodexError:
        if changed:
            raise PacketError("no Codex yet: run `lc index plan` without --changed") from None
        cx = Codex.init(ws_root, draft.version)
    if cx.draft != draft.version:
        raise PacketError(
            f"the Codex is synced to {cx.draft}, the latest draft is {draft.version}; "
            "run `lc codex sync` first"
        )
    packets: list[dict[str, Any]] = []
    rejected = _without_rejected(draft.pre, load_rejects(ws_root))
    if rejected is not draft.pre:
        draft.pre = rejected
        prepass.write(ws_root, draft.pre)
    only: set[str] | None = None
    if changed:
        base = _previous_hashes(ws_root, draft.version)
        if base is not None:
            relink_scenes(cx, draft, base)
        only = changed_scenes(ws_root, draft, cx, base)
        draft.pre = _uncovered(draft.pre, cx, only)
        prepass.write(ws_root, draft.pre)
    for k, (a, b) in enumerate(entity_groups(draft.pre), 1):
        packets.append(
            {
                "id": f"e{k}",
                "kind": "entities",
                "tier": TIER["entities"],
                "inputs": {"candidates": [a, b]},
                "names": [c["name"] for c in draft.pre["candidates"][a:b]],
            }
        )
    units = scene_units(draft, only)
    groups = scene_groups(units)
    width = max(3, len(str(len(groups))))
    for k, g in enumerate(groups, 1):
        packets.append(
            {
                "id": f"s{k:0{width}d}",
                "kind": "scenes",
                "tier": TIER["scenes"],
                "inputs": {"units": [units[i] for i in g]},
            }
        )
    old: dict[str, dict[str, Any]] = {}
    queue: list[dict[str, Any]] = []
    asked: list[str] = []
    base_hashes: dict[str, str] | None = None
    path = plan_path(ws_root)
    if path.is_file():
        prev = json.loads(path.read_text(encoding="utf-8"))
        if prev.get("draft") == draft.version:
            if prev.get("changed_only") == changed:
                old = {p["id"]: p for p in prev.get("packets", [])}
            base_hashes = prev.get("base_hashes")
            queue = prev.get("new_names", [])
            asked = prev.get("links_asked", [])
        else:
            base_hashes = prev.get("scene_hashes")
    covered = _forms(cx)
    queue = [q for q in queue if q["name"].casefold() not in covered]
    used = {c["name"] for c in name_candidates(draft, [q["name"] for q in queue])}
    queue = [q for q in queue if q["name"] in used]  # a name the draft never uses goes
    names = names_for_packet(draft, [q["name"] for q in queue])
    if names:
        packets.append(
            {
                "id": NAMES_PACKET,
                "kind": "entities",
                "tier": TIER["entities"],
                "inputs": {"names": names},
            }
        )
    doc: dict[str, Any] = {
        "schema_version": PLAN_SCHEMA,
        "draft": draft.version,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "changed_only": changed,
        "scene_hashes": scene_hashes(draft),
        "packets": packets,
        "new_names": queue,
        "links_asked": asked,
    }
    if base_hashes is not None:
        doc["base_hashes"] = base_hashes
    answered = {
        n
        for was in old.values()
        if was.get("kind") == "entities" and was.get("status") == "done"
        for n in was.get("names", [])
    }

    def settle(p: dict[str, Any]) -> None:
        p["status"] = "todo"
        was = old.get(p["id"])
        same = was and was.get("kind") == p["kind"] and was.get("inputs") == p["inputs"]
        # an entity packet whose names were all in done entity packets stays done
        # when a re-plan only removed or regrouped names (rejects, newly covered
        # names), so nobody is asked about them again
        shrunk = "names" in p and set(p["names"]) <= answered
        if was is not None and (same or (shrunk and was.get("status") == "done")):
            for key in KEPT:
                if key in was:
                    p[key] = was[key]
        elif shrunk:
            p["status"] = "done"  # regrouped: its answers are counted where they were given
        p["tokens"] = tokens(render(ws_root, doc, p["id"], draft, cx))

    for p in packets:
        settle(p)
    # Scene packets read in parallel cannot link a payoff to a setup another packet
    # planted: once every scene is read, one packet links what is left.
    scenes_read = all(p["status"] == "done" for p in packets if p["kind"] == "scenes")
    payoffs = link_payoffs(cx, draft, set(asked)) if scenes_read else []
    if payoffs:
        packets.append(
            {
                "id": LINKS_PACKET,
                "kind": "links",
                "tier": TIER["links"],
                "inputs": {"payoffs": payoffs},
            }
        )
        settle(packets[-1])
    doc["stats"] = plan_stats(doc, len(draft.scenes) if not changed else len(only or ()))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    return doc


def name_candidates(draft: Draft, names: list[str]) -> list[dict[str, Any]]:
    """Candidates shaped like the pre-pass's for names queued by scene answers: the
    name, its count in the draft (whole words, exact case), its first occurrence and
    up to two contexts. A name the draft never uses is left out."""
    out = []
    for name in names:
        rx = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
        hits = [
            (i, m.start(), m.end())
            for i, par in enumerate(draft.paragraphs)
            for m in rx.finditer(par)
        ]
        if not hits:
            continue
        f = hits[0]
        picks = [f]
        if len(hits) > 1:
            later = [h for h in hits[len(hits) // 2 :] if h[0] != f[0]] or hits[len(hits) // 2 :]
            picks.append(later[0])
        out.append(
            {
                "name": name,
                "forms": [name],
                "count": len(hits),
                "first": {
                    "para": draft.anchors[f[0]],
                    "quote": prepass.quote(draft.paragraphs[f[0]], f[1], f[2]),
                },
                "snippets": [prepass.snippet(draft.paragraphs[i], a, b) for i, a, b in picks],
            }
        )
    return out


def _name_lines(cands: list[dict[str, Any]]) -> str:
    lines = ["# name (count in the draft); then up to 2 contexts, [the name]"]
    for c in cands:
        lines.append(f"{c['name']} ({c['count']})")
        lines.extend("  " + x for x in c["snippets"])
    return "\n".join(lines) + "\n"


def names_for_packet(draft: Draft, names: list[str], cap: int = ENTITY_CAP) -> list[str]:
    """The queued names the draft uses, most frequent first, as many as fit in one
    packet of ``cap`` tokens; the rest stay queued for the next plan."""
    cands = sorted(name_candidates(draft, names), key=lambda c: -c["count"])
    room = cap * 4 - len(_frame("", "entities")) - KNOWN_CAP * 4 - 200
    used = len(_name_lines([]))
    out: list[str] = []
    for c in cands:
        used += len(_name_lines([c])) - len(_name_lines([]))
        if used > room:
            break
        out.append(c["name"])
    return out


def queue_names(doc: dict[str, Any], found: list[tuple[str, str]]) -> int:
    """Add ``(name, scene)`` pairs to the plan's queue (casefold-deduplicated, scenes
    merged); returns how many names are new to the queue."""
    queue: list[dict[str, Any]] = doc.setdefault("new_names", [])
    by = {q["name"].casefold(): q for q in queue}
    added = 0
    for name, scene in found:
        q = by.get(name.casefold())
        if q is None:
            q = by[name.casefold()] = {"name": name, "scenes": []}
            queue.append(q)
            added += 1
        if scene not in q["scenes"]:
            q["scenes"] = sorted([*q["scenes"], scene])
    return added


def plan_stats(doc: dict[str, Any], scenes: int) -> dict[str, Any]:
    ps = doc["packets"]
    calls = 2 * len(ps)  # one `lc index packet` and one `lc index import` per packet
    chained = len(ps) + 1 if ps else 0  # sequential: `lc index import --next` prints the next
    return {
        "scenes": scenes,
        "entity_packets": sum(p["kind"] == "entities" for p in ps),
        "scene_packets": sum(p["kind"] == "scenes" for p in ps),
        "link_packets": sum(p["kind"] == "links" for p in ps),
        "max_packet_tokens": max((p["tokens"] for p in ps), default=0),
        "total_packet_tokens": sum(p["tokens"] for p in ps),
        "tool_calls": calls,
        "tool_calls_per_scene": round(calls / scenes, 3) if scenes else 0.0,
        "tool_calls_chained": chained,
        "tool_calls_per_scene_chained": round(chained / scenes, 3) if scenes else 0.0,
    }


def load_plan(ws_root: Path) -> dict[str, Any]:
    path = plan_path(ws_root)
    if not path.is_file():
        raise PacketError("no plan yet: run `lc index plan`")
    doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return doc


def _packet(doc: dict[str, Any], packet_id: str) -> dict[str, Any]:
    for p in doc["packets"]:
        if p["id"] == packet_id:
            out: dict[str, Any] = p
            return out
    raise PacketError(f"no packet {packet_id!r} in the plan (see `lc index status`)")


# --- rendering -------------------------------------------------------------------


def _schema_text(kind: str) -> str:
    schema = validate.load_schema(KIND_SCHEMA[kind])
    slim = {k: v for k, v in schema.items() if k not in ("$schema", "title")}
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


def _frame(head: str, kind: str) -> str:
    return (
        f"{head}\n{INSTRUCTIONS[kind]}\n"
        f"Answer with JSON only, valid against this schema:\n{_schema_text(kind)}\n"
    )


def _entity_frame(pid: str, k: int, n: int, version: str, known: str) -> str:
    out = _frame(
        f"packet {pid} · entities {k}/{n} · tier {TIER['entities']} · draft {version}", "entities"
    )
    if known:
        out += f"Other names: {known}\n"
    return out + "Candidates:\n"


def _cap_join(names: list[str], cap_tokens: int) -> str:
    out: list[str] = []
    used = 0
    for name in names:
        cost = len(name) + 2
        if used + cost > cap_tokens * 4:
            break
        out.append(name)
        used += cost
    return "; ".join(out)


def _codex_entities(cx: Codex | None) -> list[Item]:
    return cx.live("entity") if cx is not None else []


def render(
    ws_root: Path,
    doc: dict[str, Any],
    packet_id: str,
    draft: Draft | None = None,
    cx: Codex | None = None,
) -> str:
    """The text of one packet: instructions, the answer schema, the inputs."""
    p = _packet(doc, packet_id)
    draft = draft or load_draft(ws_root, doc["draft"])
    if cx is None:
        try:
            cx = Codex(ws_root)
        except CodexError:
            cx = None
    if p["kind"] == "entities" and "names" in p["inputs"]:
        return _render_names(p, draft, cx)
    if p["kind"] == "entities":
        return _render_entities(doc, p, draft, cx)
    if p["kind"] == "links":
        return _render_links(p, draft, cx)
    return _render_scenes(p, draft, cx)


def _render_names(p: dict[str, Any], draft: Draft, cx: Codex | None) -> str:
    head = _frame(
        f"packet {p['id']} · new names · tier {TIER['entities']} · draft {draft.version}",
        "entities",
    )
    head += "Candidates are names proposed while reading scenes; reject what is not one.\n"
    uniq: dict[str, str] = {}
    for i in _codex_entities(cx):
        name = i.fields.get("name", "")
        if name:
            uniq.setdefault(name.casefold(), name)
    known = _cap_join(list(uniq.values()), KNOWN_CAP)
    if known:
        head += f"Other names: {known}\n"
    return head + "Candidates:\n" + _name_lines(name_candidates(draft, p["inputs"]["names"]))


def _render_entities(doc: dict[str, Any], p: dict[str, Any], draft: Draft, cx: Codex | None) -> str:
    cands = draft.pre["candidates"]
    nsnip, side = _render_params(draft.pre)
    a, b = p["inputs"]["candidates"]
    now = [c["name"] for c in cands[a:b]]
    if p.get("names", now) != now:  # the range points at other names than when planned
        raise PacketError("the pre-pass changed since the plan: run `lc index plan` again")
    ent = [x for x in doc["packets"] if x["kind"] == "entities" and "candidates" in x["inputs"]]
    k = next(i for i, x in enumerate(ent, 1) if x["id"] == p["id"])
    names = [i.fields.get("name", "") for i in _codex_entities(cx)]
    if len(ent) > 1:
        names += [
            c["name"]
            for x in ent
            if x is not p
            for c in cands[x["inputs"]["candidates"][0] : x["inputs"]["candidates"][1]]
            if c["count"] >= 2
        ]
    uniq: dict[str, str] = {}
    for name in names:
        if name:
            uniq.setdefault(name.casefold(), name)
    known = _cap_join(list(uniq.values()), KNOWN_CAP)
    head = _entity_frame(p["id"], k, len(ent), draft.version, known)
    body = prepass._render_lines(cands[a:b], nsnip[a:b], side)
    return head + body


def _known(units: list[dict[str, Any]], draft: Draft, cx: Codex | None) -> list[list[str]]:
    """Per unit, the Codex entities the reference index finds in it, most mentioned
    first: ``Name [id]``, plus the other forms (aliases, titles) the unit uses."""
    ents = _codex_entities(cx)
    out: list[list[str]] = [[] for _ in units]
    if not ents:
        return out
    paras: list[str] = []
    owner: list[str] = []
    for k, u in enumerate(units):
        lo, hi = u["paras"]
        paras += draft.paragraphs[lo : hi + 1]
        owner += [str(k)] * (hi - lo + 1)
    by_id = {e.id: e for e in ents}
    count: list[Counter[str]] = [Counter() for _ in units]
    forms: list[dict[str, dict[str, str]]] = [{} for _ in units]
    for eid, _, _, form, scene, _ in view.mention_rows(paras, owner, ents):
        k = int(scene)
        count[k][eid] += 1
        name = by_id[eid].fields.get("name", "")
        if form.casefold() != name.casefold():
            forms[k].setdefault(eid, {}).setdefault(form.casefold(), form)
    for k in range(len(units)):
        for eid, _ in count[k].most_common():
            line = f"{by_id[eid].fields.get('name', '')} [{eid}]"
            seen = list(forms[k].get(eid, {}).values())
            if seen:
                line += f" ({' / '.join(seen[:4])})"
            out[k].append(line)
    return out


def _scene_facts(unit: dict[str, Any], draft: Draft, known: list[str]) -> list[str]:
    pre_sc = draft.pre["scenes"].get(unit["scene"], {})
    lines = []
    if known:
        lines.append("known: " + "; ".join(known))
    told = {w.casefold() for w in prepass.TOKEN.findall(" ".join(known))}
    names = [
        n
        for n in pre_sc.get("names", [])
        if not all(w.casefold() in told for w in prepass.TOKEN.findall(n))
    ][:FACT_NAMES]
    if names:
        lines.append("other names: " + ", ".join(names))
    lo, hi = unit["paras"]
    span = set(draft.anchors[lo : hi + 1])
    who = Counter(
        s["who"] for s in draft.pre["speakers"].get(unit["scene"], []) if s["para"] in span
    )
    if who:
        lines.append("speakers: " + ", ".join(f"{w} {n}" for w, n in who.most_common(FACT_NAMES)))
    return lines


def _open_setups(units: list[dict[str, Any]], draft: Draft, cx: Codex | None) -> str:
    """Setups placed before the packet and not paid off yet, nearest first."""
    if cx is None:
        return ""
    paid = {
        x["to"]
        for it in cx.live("setup")
        for x in it.links
        if x["rel"] == "pays_off" and it.fields.get("side") == "payoff"
    }
    pos = {a: i for i, a in enumerate(draft.anchors)}
    lo = units[0]["paras"][0]
    found: list[tuple[int, str]] = []
    for it in cx.live("setup"):
        if it.fields.get("side") != "setup" or it.id in paid or not it.spans:
            continue
        at = pos.get(it.spans[0].start.para)
        if at is not None and at < lo:
            found.append((at, f"{it.fields.get('label', '')} [{it.id}]"))
    found.sort(reverse=True)
    return _cap_join([x for _, x in found], SETUP_LINES_CAP)


def _setup_state(
    cx: Codex, draft: Draft
) -> tuple[list[tuple[tuple[int, int], Item]], list[tuple[tuple[int, int], Item]]]:
    """(open setups, unlinked payoffs), each with its place in the draft, in book
    order. Open = a setup no payoff links to yet."""
    pos = {a: i for i, a in enumerate(draft.anchors)}
    paid = {
        x["to"]
        for it in cx.live("setup")
        for x in it.links
        if x["rel"] == "pays_off" and it.fields.get("side") == "payoff"
    }
    opened, unlinked = [], []
    for it in cx.live("setup"):
        at = pos.get(it.spans[0].start.para) if it.spans else None
        if at is None:
            continue
        where = (at, it.spans[0].start.off)
        if it.fields.get("side") == "setup" and it.id not in paid:
            opened.append((where, it))
        elif it.fields.get("side") == "payoff" and not any(
            x["rel"] == "pays_off" for x in it.links
        ):
            unlinked.append((where, it))
    return sorted(opened, key=lambda x: x[0]), sorted(unlinked, key=lambda x: x[0])


def link_payoffs(cx: Codex, draft: Draft, asked: set[str]) -> list[str]:
    """Unlinked payoffs not offered to a links packet yet that have an open setup
    earlier in the book, in book order."""
    opened, unlinked = _setup_state(cx, draft)
    if not opened:
        return []
    first = opened[0][0]
    return [it.id for at, it in unlinked if it.id not in asked and at > first]


def _own_words(it: Item, draft: Draft) -> str:
    sp = it.spans[0]
    i = draft.anchors.index(sp.start.para)
    par = draft.paragraphs[i]
    end = sp.end.off if sp.end.para == sp.start.para else len(par)
    words = " ".join(par[sp.start.off : end].split())
    return words if len(words) <= LINK_QUOTE else words[: LINK_QUOTE - 1] + "…"


def _render_links(p: dict[str, Any], draft: Draft, cx: Codex | None) -> str:
    head = _frame(
        f"packet {p['id']} · links · tier {TIER['links']} · draft {draft.version}", "links"
    )
    if cx is None:
        return head
    opened, _ = _setup_state(cx, draft)
    want = set(p["inputs"]["payoffs"])
    pays = [cx.get(i) for i in p["inputs"]["payoffs"] if i in cx.items]
    last = max((draft.anchors.index(x.spans[0].start.para) for x in pays), default=-1)

    def line(it: Item) -> str:
        scene = it.spans[0].start.para.rsplit(".p", 1)[0]
        return f'{it.id} · {scene} · {it.fields.get("label", "")}: "{_own_words(it, draft)}"'

    setups = [line(it) for at, it in opened if at[0] <= last]
    half = LINK_LINES_CAP * 2
    out, used = [], 0
    for x in setups:
        used += len(x) + 1
        if used > half:
            break
        out.append(x)
    body = head + "Open setups (id · scene · label: their words):\n" + "\n".join(out)
    body += "\nPayoffs to link:\n" + "\n".join(line(it) for it in pays if it.id in want)
    return body + "\n"


def _render_scenes(p: dict[str, Any], draft: Draft, cx: Codex | None) -> str:
    units = p["inputs"]["units"]
    first, last = units[0]["scene"], units[-1]["scene"]
    span = first if first == last else f"{first}..{last}"
    head = _frame(
        f"packet {p['id']} · scenes {span} · tier {TIER['scenes']} · draft {draft.version}",
        "scenes",
    )
    opened = _open_setups(units, draft, cx)
    if opened:
        head += f"Open setups: {opened}\n"
    known = _known(units, draft, cx)
    bodies = ["\n".join(draft.paragraphs[u["paras"][0] : u["paras"][1] + 1]) for u in units]
    room = min(KNOWN_LINES_CAP * 4, PACKET_MAX * 4 - len(head) - sum(map(len, bodies)) - 2000)
    k = max((len(x) for x in known), default=0)
    while k > 0 and sum(len("; ".join(x[:k])) + 9 for x in known if x) > room:
        k -= 1
    blocks = []
    for u, body, kn in zip(units, bodies, known, strict=True):
        title = f"## {u['scene']}"
        if "part" in u:
            title += f" part {u['part'][0]}/{u['part'][1]} (answer for this part only)"
        title += f" ({u['words']} words)"
        blocks.append("\n".join([title, *_scene_facts(u, draft, kn[:k]), body]))
    return head + "\n".join(blocks) + "\n"


# --- importing -------------------------------------------------------------------


def _hits(text: spanlib.Text, quote: str, lo: int, hi: int) -> list[int]:
    """Global offsets of every occurrence of ``quote`` in paragraphs lo..hi."""
    g0 = text.starts[lo]
    g1 = text.starts[hi] + len(text.paragraphs[hi])
    hits = []
    g = text.joined.find(quote, g0, g1)
    while g != -1 and g + len(quote) <= g1:
        hits.append(g)
        g = text.joined.find(quote, g + 1, g1)
    return hits


def _span_at(text: spanlib.Text, g: int, length: int) -> spanlib.Span:
    a, b = text.local(g), text.local(g + length)
    return spanlib.make(text, text.draft, a.para, a.off, b.para, b.off)


def _anchor(
    text: spanlib.Text, quote: str, lo: int, hi: int, path: str, scope: str
) -> spanlib.Span:
    hits = _hits(text, quote, lo, hi)
    if not hits:
        raise Refused(path, f"not found in {scope} (copy the words exactly)")
    if len(hits) > 1:
        raise Refused(path, f"found {len(hits)} times in {scope}; quote more words")
    return _span_at(text, hits[0], len(quote))


def _forms(cx: Codex) -> dict[str, str]:
    """Casefolded name and aliases of every live entity -> its id (titles never
    identify an entity: they are role phrases)."""
    out: dict[str, str] = {}
    for item in cx.live("entity"):
        for f in [item.fields.get("name", ""), *item.fields.get("aliases", [])]:
            if f:
                out.setdefault(f.casefold(), item.id)
    return out


@dataclass
class EntityImport:
    items: list[Item]
    fallbacks: int  # quotes anchored by a fallback (ambiguous or not found)
    unlinked: int  # same_as names matching no entity yet


def _entity_items(
    ans: dict[str, Any],
    cx: Codex,
    draft: Draft,
    text: spanlib.Text,
    extra: list[dict[str, Any]] | None = None,
) -> EntityImport:
    known = _forms(cx)
    by_form: dict[str, dict[str, Any]] = {}
    pos = {a: i for i, a in enumerate(draft.anchors)}
    for c in [*draft.pre["candidates"], *(extra or [])]:
        for f in [c["name"], *c["forms"]]:
            have = by_form.get(f.casefold())
            if have is None or pos.get(c["first"]["para"], 0) < pos.get(have["first"]["para"], 0):
                by_form[f.casefold()] = c
    owner: dict[str, int] = {}
    items: dict[str, Item] = {}
    taken: set[str] = set()
    fallbacks = 0
    same: list[tuple[str, str, str]] = []  # item id, target name, path
    for i, e in enumerate(ans["entities"]):
        path = f"$.entities[{i}]"
        forms = [e["name"], *e.get("aliases", [])]
        for j, f in enumerate(forms):
            where = f"{path}.name" if j == 0 else f"{path}.aliases[{j - 1}]"
            other = owner.get(f.casefold())
            if other is not None and other != i:
                raise Refused(where, f"{f!r} is already in $.entities[{other}]")
            owner[f.casefold()] = i
        low = {f.casefold() for f in forms}
        titles = [t for t in dict.fromkeys(e.get("titles", [])) if t.casefold() not in low]
        hits = sorted({known[f.casefold()] for f in forms if f.casefold() in known})
        if len(hits) > 1:
            raise Refused(path, f"matches {len(hits)} known entities ({', '.join(hits)})")
        if hits:
            base = items.get(hits[0]) or Item.from_json(cx.get(hits[0]).as_json())
            current = [base.fields.get("name", ""), *base.fields.get("aliases", [])]
            owned = {h.casefold() for h in current}
            new = [f for f in forms if f.casefold() not in owned]
            old_titles = base.fields.get("titles", [])
            owned |= {t.casefold() for t in old_titles} | {f.casefold() for f in new}
            more = [t for t in titles if t.casefold() not in owned]
            if new:
                base.fields["aliases"] = [*base.fields.get("aliases", []), *new]
            if more:
                base.fields["titles"] = [*old_titles, *more]
            if new or more:
                items[base.id] = base
            for f in new:
                known[f.casefold()] = base.id
            item_id = base.id
        else:
            span, fell = _entity_span(e, forms, titles, by_form, text, path)
            fallbacks += fell
            fields: dict[str, Any] = {"kind": e["kind"], "name": e["name"]}
            if e.get("aliases"):
                fields["aliases"] = list(e["aliases"])
            if titles:
                fields["titles"] = titles
            item_id = cx.new_id("entity", taken)
            taken.add(item_id)
            items[item_id] = Item(
                id=item_id,
                type="entity",
                text=f"{e['name']} ({e['kind']})",
                spans=[span],
                fields=fields,
            )
            for f in forms:
                known[f.casefold()] = item_id
        if e.get("same_as"):
            same.append((item_id, e["same_as"], f"{path}.same_as"))
    unlinked = 0
    for item_id, target, where in same:
        to = known.get(target.casefold())
        if to is None:
            unlinked += 1
            continue
        if to == item_id:
            raise Refused(where, "names this entity itself; same_as joins two entities")
        it = items.get(item_id) or Item.from_json(cx.get(item_id).as_json())
        if not any(x["rel"] == "same_as" and x["to"] == to for x in it.links):
            it.links.append({"rel": "same_as", "to": to})
            items[item_id] = it
    return EntityImport(list(items.values()), fallbacks, unlinked)


def _entity_span(
    e: dict[str, Any],
    forms: list[str],
    titles: list[str],
    by_form: dict[str, dict[str, Any]],
    text: spanlib.Text,
    path: str,
) -> tuple[spanlib.Span, int]:
    """Where a new entity is anchored, and 1 when a fallback placed it.

    A quote found once anchors there. An entity's quote often names it in a few words
    that recur, so an ambiguous quote anchors on its first occurrence inside the
    candidate's first paragraph, else on its first occurrence in the draft; a quote not
    found falls back to the candidate's first occurrence. Scene quotes stay strict.
    """
    last = len(text.paragraphs) - 1
    pos = text.index
    cands = [by_form[f.casefold()] for f in forms if f.casefold() in by_form]
    cands = cands or [by_form[t.casefold()] for t in titles if t.casefold() in by_form]
    c = min(cands, key=lambda c: pos.get(c["first"]["para"], last + 1)) if cands else None
    quote = e.get("quote")
    if quote:
        hits = _hits(text, quote, 0, last)
        if len(hits) == 1:
            return _span_at(text, hits[0], len(quote)), 0
        if hits:
            g = hits[0]
            i = pos.get(c["first"]["para"]) if c else None
            if i is not None:
                g0, g1 = text.starts[i], text.starts[i] + len(text.paragraphs[i])
                g = next((h for h in hits if g0 <= h < g1), g)
            return _span_at(text, g, len(quote)), 1
        if c is None:
            raise Refused(f"{path}.quote", "not found in the draft (copy the words exactly)")
        return _candidate_span(c, text, path), 1
    if c is None:
        raise Refused(f"{path}.name", "not a candidate name; add a quote naming it")
    return _candidate_span(c, text, path), 0


def _candidate_span(c: dict[str, Any], text: spanlib.Text, path: str) -> spanlib.Span:
    """The candidate's first occurrence, narrowed to its longest form."""
    i = text.index.get(c["first"]["para"])
    if i is None:
        raise Refused(f"{path}.name", "the pre-pass is out of date; run `lc index plan`")
    par, q = text.paragraphs[i], c["first"]["quote"]
    at = par.find(q)
    if at < 0:
        raise Refused(f"{path}.name", "the pre-pass is out of date; run `lc index plan`")
    for f in sorted(c["forms"], key=len, reverse=True):
        k = q.find(f)
        if k >= 0:
            return spanlib.make(
                text, text.draft, text.anchors[i], at + k, text.anchors[i], at + k + len(f)
            )
    return spanlib.make(text, text.draft, text.anchors[i], at, text.anchors[i], at + len(q))


@dataclass
class SceneImport:
    items: list[Item]
    unlinked: int  # payoffs matching no setup label or id yet
    same_scene: int  # payoffs linked to a setup planted in the same scene
    names: list[tuple[str, str]]  # (new name, scene) to queue: names the Codex lacks
    reopened: list[str]  # payoffs whose setup went: a links packet may offer them again


def _scene_items(
    ans: dict[str, Any], p: dict[str, Any], cx: Codex, draft: Draft, text: spanlib.Text
) -> SceneImport:
    units = {u["scene"]: u for u in p["inputs"]["units"]}
    seen: dict[str, int] = {}
    for i, s in enumerate(ans["scenes"]):
        if s["scene"] not in units:
            raise Refused(f"$.scenes[{i}].scene", f"{s['scene']!r} is not in this packet")
        if s["scene"] in seen:
            raise Refused(
                f"$.scenes[{i}].scene", f"{s['scene']!r} also in $.scenes[{seen[s['scene']]}]"
            )
        seen[s["scene"]] = i
    missing = [u for u in units if u not in seen]
    if missing:
        raise Refused("$.scenes", f"missing {', '.join(missing)}")
    known = _forms(cx)
    existing = cx.scenes_by_unit(draft.anchors)
    setups = {
        it.fields["label"].casefold(): it.id
        for it in cx.live("setup")
        if it.fields.get("side") == "setup"
    }
    setup_ids = {it.id for it in cx.live("setup") if it.fields.get("side") == "setup"}
    planted: dict[str, str] = {}  # setup id -> scene, for setups of this answer
    items: list[Item] = []
    taken: set[str] = set()
    unlinked = 0
    where = {a: i for i, a in enumerate(draft.anchors)}

    # Every setup and payoff with a place in this draft, then those whose passage is lost:
    # these are only taken up by their label.
    placed = [i for i in cx.live("setup") if i.spans and i.spans[0].state != "lost"]
    lost = [i for i in cx.live("setup") if i.spans and i.spans[0].state == "lost"]

    def planted_in(lo: int, hi: int) -> list[Item]:
        """The setups and payoffs an earlier read of these paragraphs left."""
        return [i for i in placed if lo <= where.get(i.spans[0].start.para, -1) <= hi]

    def new(type_name: str) -> str:
        item_id = cx.new_id(type_name, taken)
        taken.add(item_id)
        return item_id

    earlier_left: list[Item] = []  # no longer in their scene as it reads now
    pending: list[tuple[Item, str, str]] = []  # payoff item, setup label or id, scene
    names: list[tuple[str, str]] = []
    for i, s in enumerate(ans["scenes"]):
        u = units[s["scene"]]
        lo, hi = u["paras"]
        path = f"$.scenes[{i}]"
        scope = s["scene"] + (f" part {u['part'][0]}" if "part" in u else "")
        span = spanlib.make(
            text, draft.version, draft.anchors[lo], 0, draft.anchors[hi], len(draft.paragraphs[hi])
        )
        fields = {k: s[k] for k in ("summary", "pov", "location", "time") if k in s}
        label = s["scene"] + (f" (part {u['part'][0]}/{u['part'][1]})" if "part" in u else "")
        head = " ".join(s["summary"].split()[:12])
        line = f"{label}: {head}" + ("…" if len(s["summary"].split()) > 12 else "")
        old = existing.get(s["scene"]) if "part" not in u else None
        if old is not None and sum(v is old for v in existing.values()) == 1:
            item = Item.from_json(old.as_json())
            item.text, item.fields, item.spans, item.status = line, fields, [span], "active"
        else:
            item = Item(id=new("scene"), type="scene", text=line, spans=[span], fields=fields)
        items.append(item)
        for raw_name in s.get("new_names", []):
            name = " ".join(raw_name.split())
            if name and name.casefold() not in known:
                names.append((name, s["scene"]))
        earlier = sorted(planted_in(lo, hi), key=lambda e: e.by != "llm")  # its own first
        found: list[spanlib.Span] = []
        for j, su in enumerate(s.get("setups", [])):
            spath = f"{path}.setups[{j}]"
            found.append(_anchor(text, su["quote"], lo, hi, f"{spath}.quote", scope))
            if "pays_off" in su and su["side"] != "payoff":
                raise Refused(f"{spath}.pays_off", "only a payoff pays something off")
        matches = _same_setups(s.get("setups", []), found, earlier, lost)
        for su, sspan, was in zip(s.get("setups", []), found, matches, strict=True):
            if was is not None and was.by != "llm":  # the writer's: never changed or doubled
                if su["side"] == "setup":
                    setups[su["label"].casefold()] = was.id
                    planted[was.id] = s["scene"]
                continue
            it = Item(
                id=was.id if was else new("setup"),
                type="setup",
                text=f"{su['side']}: {su['label']}",
                spans=[sspan],
                fields={**(was.fields if was else {}), "label": su["label"], "side": su["side"]},
                links=[dict(x) for x in was.links] if was else [],
            )
            items.append(it)
            if su["side"] == "setup":
                setups[su["label"].casefold()] = it.id
                planted[it.id] = s["scene"]
            else:  # linked by pays_off (a setup's label or id), else by its own label
                pending.append((it, su.get("pays_off", su["label"]), s["scene"]))
        earlier_left += [e for e in earlier if e.by == "llm"]
    gone, reopened = _retire(cx, earlier_left, items)
    retired = {g.id for g in gone}
    same_scene = 0
    for it, target, scene in pending:
        to = setups.get(target.casefold()) or (target if target in setup_ids else None)
        if to is None or to in retired:  # the link of its earlier read holds
            unlinked += not any(x["rel"] == "pays_off" for x in it.links)
            continue
        it.links = [x for x in it.links if x["rel"] != "pays_off"]
        it.links.append({"rel": "pays_off", "to": to})
        same_scene += planted.get(to) == scene
    return SceneImport([*items, *gone, *reopened[0]], unlinked, same_scene, names, reopened[1])


def _same_setups(
    answer: list[dict[str, Any]], found: list[spanlib.Span], earlier: list[Item], lost: list[Item]
) -> list[Item | None]:
    """For each setup or payoff of a scene's answer, the item an earlier read left for it:
    the same side and label, else the same side and the very same words. Those matched
    leave ``earlier`` and ``lost``."""
    out: list[Item | None] = [None] * len(answer)

    def take(j: int, pool: list[Item], same: Callable[[Item], bool]) -> None:
        side = answer[j]["side"]
        if out[j] is None:
            out[j] = next((e for e in pool if e.fields.get("side") == side and same(e)), None)
            if (was := out[j]) is not None:
                pool.remove(was)

    for j, su in enumerate(answer):
        label = su["label"].casefold()
        for pool in (earlier, lost):
            take(j, pool, lambda e, label=label: e.fields.get("label", "").casefold() == label)  # type: ignore[misc]
    for j, sp in enumerate(found):
        at = (sp.start, sp.end)
        take(j, earlier, lambda e, at=at: (e.spans[0].start, e.spans[0].end) == at)  # type: ignore[misc]
    return out


def _retire(
    cx: Codex, left: list[Item], batch: list[Item]
) -> tuple[list[Item], tuple[list[Item], list[str]]]:
    """Retire the setups and payoffs of an earlier read that the scene no longer has:
    (their retired copies, (payoffs elsewhere without their link to one, the ids of every
    payoff that lost its link)). Only what an index answer created goes, and nothing that
    another item still leans on, other than a payoff an index answer linked. ``batch``'s own
    items lose their links to the retired ones in place."""
    if not left:
        return [], ([], [])
    indexed = cx.added_in("index:")
    retired = {i.id for i in left if i.id in indexed}
    mine = {i.id for i in batch}
    others = [i for i in cx.items.values() if i.status != "retired" and i.id not in mine]

    def free(i: Item, x: dict[str, str]) -> bool:
        return i.type == "setup" and i.by == "llm" and x["rel"] == "pays_off"

    while held := {
        x["to"]
        for i in others
        if i.id not in retired
        for x in i.links
        if x["to"] in retired and not free(i, x)
    }:
        retired -= held
    reopened, lost_link = [], []
    for i in [*batch, *others]:
        if i.id in retired or not any(x["to"] in retired for x in i.links):
            continue
        it = i if i.id in mine else Item.from_json(i.as_json())
        if any(x["rel"] == "pays_off" and x["to"] in retired for x in it.links):
            lost_link.append(it.id)
        it.links = [x for x in it.links if x["to"] not in retired]
        if i.id not in mine:
            reopened.append(it)
    gone = []
    for i in left:
        if i.id in retired:
            it = Item.from_json(i.as_json())
            it.status = "retired"
            gone.append(it)
    return gone, (reopened, lost_link)


def _link_items(ans: dict[str, Any], p: dict[str, Any], cx: Codex, draft: Draft) -> list[Item]:
    """Each linked payoff, changed to point at its setup (pays_off)."""
    opened, _ = _setup_state(cx, draft)
    where = {it.id: at for at, it in opened}
    want = set(p["inputs"]["payoffs"])
    seen: set[str] = set()
    out = []
    for i, link in enumerate(ans["links"]):
        path = f"$.links[{i}]"
        pid, sid = link["payoff"], link["setup"]
        if pid not in want or pid not in cx.items:
            raise Refused(f"{path}.payoff", f"{pid!r} is not a payoff of this packet")
        if pid in seen:
            raise Refused(f"{path}.payoff", f"{pid!r} linked twice")
        seen.add(pid)
        if sid not in where:
            raise Refused(f"{path}.setup", f"{sid!r} is not an open setup")
        item = Item.from_json(cx.get(pid).as_json())
        sp = item.spans[0]
        if where[sid] >= (draft.anchors.index(sp.start.para), sp.start.off):
            raise Refused(f"{path}.setup", f"{sid!r} is not earlier than the payoff")
        item.links.append({"rel": "pays_off", "to": sid})
        out.append(item)
    return out


def import_answer(ws_root: Path, packet_id: str, raw: str) -> str:
    """Validate and import one answer; returns the one-line result.

    ``ok <id>: N items`` on success; ``error <id>: <path>: <reason>`` when refused,
    in which case nothing is written to the Codex and the packet is marked failed.
    Environment problems (no plan, unknown packet) raise PacketError.
    """
    doc = load_plan(ws_root)
    p = _packet(doc, packet_id)
    if p["status"] == "done":
        return f"error {packet_id}: $: packet already imported"
    p["imports"] = p.get("imports", 0) + 1
    answers = work_dir(ws_root) / "answers"
    answers.mkdir(parents=True, exist_ok=True)
    (answers / f"{packet_id}.json").write_text(raw, encoding="utf-8")
    try:
        try:
            ans = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise Refused("$", f"not valid JSON ({exc.msg}, line {exc.lineno})") from None
        kind = KIND_SCHEMA[p["kind"]]
        schema = validate.load_schema(kind)
        errs = validate.check(ans, schema, schema)
        if errs:
            path, _, reason = errs[0].partition(": ")
            more = f" (+{len(errs) - 1} more)" if len(errs) > 1 else ""
            raise Refused(path, reason + more)
        draft = load_draft(ws_root, doc["draft"])
        cx = Codex(ws_root)
        if cx.draft != doc["draft"]:
            raise PacketError(f"the Codex is synced to {cx.draft}, the plan to {doc['draft']}")
        text = draft.text()
        notes: list[str] = []
        queued: list[tuple[str, str]] = []
        reopened: set[str] = set()
        if p["kind"] == "entities":
            extra = name_candidates(draft, p["inputs"].get("names", []))
            got = _entity_items(ans, cx, draft, text, extra)
            items = got.items
            if got.fallbacks:
                notes.append(f"{got.fallbacks} quote fallback{'s' * (got.fallbacks > 1)}")
            if got.unlinked:
                notes.append(f"{got.unlinked} same_as left unlinked: no entity with that name yet")
        elif p["kind"] == "links":
            items = _link_items(ans, p, cx, draft)
            left = len(p["inputs"]["payoffs"]) - len(items)
            if left:
                notes.append(f"{left} payoff(s) resolve none of the open setups")
        else:
            got_s = _scene_items(ans, p, cx, draft, text)
            items = got_s.items
            if got_s.unlinked:
                notes.append(
                    f"{got_s.unlinked} payoff(s) left unlinked: no setup with that label yet;"
                    " `lc index plan` offers a links packet once every scene is read"
                )
            if got_s.same_scene:
                notes.append(
                    f"{got_s.same_scene} payoff(s) in the scene of their setup: kept, "
                    "nothing to fix"
                )
            queued = got_s.names
            reopened = set(got_s.reopened)
            if reopened:
                notes.append(
                    f"{len(reopened)} payoff(s) lost their setup: `lc index plan` offers them again"
                )
        try:
            cx.add_many(items, by="llm", batch=f"index:{doc['draft']}:{packet_id}")
        except CodexError as exc:
            raise Refused("$", str(exc)) from None
    except Refused as exc:
        p["status"], p["error"] = "failed", str(exc)
        _save_plan(ws_root, doc)
        return f"error {packet_id}: {exc}"
    if p["kind"] == "entities":
        _record_rejects(ws_root, ans, draft, Codex(ws_root))
    p["status"], p["items"] = "done", len(items)
    p["out_tokens"] = tokens(_compact(ans))
    p["finished"] = _now()
    added = queue_names(doc, queued)
    if added:
        notes.append(f"{added} new names queued for `lc index plan`")
    if p["kind"] == "links":  # asked once: never offered again for this draft
        doc["links_asked"] = [*doc.get("links_asked", []), *p["inputs"]["payoffs"]]
    if reopened:
        doc["links_asked"] = [x for x in doc.get("links_asked", []) if x not in reopened]
        doc["packets"] = [
            q
            for q in doc["packets"]
            if q["kind"] != "links" or not reopened & set(q["inputs"]["payoffs"])
        ]
    if "names" in p["inputs"]:  # resolved: these names leave the queue
        gone = {n.casefold() for n in p["inputs"]["names"]}
        doc["new_names"] = [q for q in doc.get("new_names", []) if q["name"].casefold() not in gone]
    p.pop("error", None)
    _save_plan(ws_root, doc)
    note = f" ({'; '.join(notes)})" if notes else ""
    return f"ok {packet_id}: {len(items)} items{note}"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def mark_printed(ws_root: Path, packet_id: str) -> None:
    """Record that a packet was handed to the LLM: one more call, and ``started`` (the
    latest print of a packet not yet done) for the cost meter's wall time."""
    doc = load_plan(ws_root)
    p = _packet(doc, packet_id)
    p["prints"] = p.get("prints", 0) + 1
    if p["status"] != "done":
        p["started"] = _now()
    _save_plan(ws_root, doc)


def _compact(ans: Any) -> str:
    return json.dumps(ans, ensure_ascii=False, separators=(",", ":"))


def output_tokens_per_scene(ans: dict[str, Any]) -> float:
    """Estimated output tokens of a scene answer (compact JSON) per scene in it."""
    n = len(ans.get("scenes", [])) or 1
    return round(tokens(_compact(ans)) / n, 1)


def _save_plan(ws_root: Path, doc: dict[str, Any]) -> None:
    write_atomic(plan_path(ws_root), json.dumps(doc, ensure_ascii=False, indent=1) + "\n")


# --- status ----------------------------------------------------------------------


def progress(doc: dict[str, Any]) -> str:
    """How far the index is, for the writer: packets and scenes done of all."""
    ps = doc["packets"]
    scenes: dict[str, bool] = {}
    for p in ps:
        if p["kind"] == "scenes":
            for u in p["inputs"]["units"]:
                scenes[u["scene"]] = scenes.get(u["scene"], True) and p["status"] == "done"
    done = sum(p["status"] == "done" for p in ps)
    return f"progress: {done} of {len(ps)} packets, {sum(scenes.values())} of {len(scenes)} scenes"


def status_lines(doc: dict[str, Any]) -> list[str]:
    out = []
    for p in doc["packets"]:
        if "names" in p["inputs"]:
            what = f"{len(p['inputs']['names'])} new names"
        elif p["kind"] == "links":
            what = f"{len(p['inputs']['payoffs'])} payoffs"
        elif p["kind"] == "entities":
            a, b = p["inputs"]["candidates"]
            what = f"candidates {a + 1}-{b}"
        else:
            us = p["inputs"]["units"]
            what = us[0]["scene"] if len(us) == 1 else f"{us[0]['scene']}..{us[-1]['scene']}"
            if "part" in us[0]:
                what += f" part {us[0]['part'][0]}/{us[0]['part'][1]}"
        line = f"{p['id']} {p['kind']} {p['status']} ~{p['tokens']} tokens {what}"
        if p["status"] == "done":
            out_tok = ""
            if p.get("out_tokens") and p["kind"] == "scenes":
                per = round(p["out_tokens"] / len(p["inputs"]["units"]), 1)
                out_tok = f", ~{per} out tokens/scene"
            line += f" ({p.get('items', 0)} items{out_tok})"
        elif p["status"] == "failed":
            line += f": {p.get('error', '')}"
        out.append(line)
    n = Counter(p["status"] for p in doc["packets"])
    out.append(
        f"{len(doc['packets'])} packets, draft {doc['draft']}: "
        + ", ".join(f"{n[s]} {s}" for s in STATUSES)
    )
    return out
