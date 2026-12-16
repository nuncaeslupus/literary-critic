#!/usr/bin/env python3
"""Turn a real lc workspace (made by `make demo`) into the HTML pages the promo shows.

Every number, anchor, page and quoted word below is read from lc's own output
(structure, metrics, locate, diff) or from the checklist; nothing is typed in.
Usage: prep.py <workspace folder> <outdir>   (lc comes from PATH)
"""

import html
import json
import subprocess
import sys
import tomllib
from pathlib import Path

ws, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
home = Path(ws)
repo = Path(__file__).resolve().parent.parent

INK, PAPER, RED, BLUE, DIM = "#2b2118", "#fbf6ea", "#8c2f1b", "#1f4e6b", "#7a6a55"
FONT = "'Libre Baskerville','Liberation Serif','Times New Roman',serif"
e = html.escape


def page(body, pad=26):
    return (
        f'<div style="box-sizing:border-box;width:100%;height:100%;padding:{pad}px;background:{PAPER};'
        f'color:{INK};font-family:{FONT}">{body}</div>'
    )


def lc(*a):
    return subprocess.run(["lc", *a], capture_output=True, text=True, check=True).stdout


def locate(anchor, version="v001"):
    return json.loads(lc("locate", "--workspace", ws, "--version", version, "--json", anchor))


structure = json.loads((home / "index/v001/structure.json").read_text())
metrics = json.loads((home / "metrics/v001.json").read_text())["metrics"]
chapters = [c for c in structure["chapters"] if c["title"]]

# 1. The index: every chapter as a card, bar = its share of the book.
mx = max(c["words"] for c in chapters)
rows = ""
for i, c in enumerate(chapters, 1):
    w = round(100 * c["words"] / mx)
    rows += (
        f'<div style="display:flex;align-items:center;gap:14px;margin:3px 0"><div style="width:30px;font-size:22px;'
        f'color:{RED};font-weight:700;text-align:right">{i}</div><div style="flex:1"><div style="font-size:17px;'
        f'font-variant:small-caps;letter-spacing:.5px">{e(c["title"].title())}</div>'
        f'<div style="height:9px;margin-top:3px;width:{w}%;background:{BLUE};border-radius:2px"></div></div>'
        f'<div style="font-size:17px;color:{DIM};width:70px;text-align:right">{c["words"]:,}</div></div>'
    )
(out / "toc.html").write_text(
    page(
        f'<div style="font-size:26px;font-style:italic;margin-bottom:6px">Contents</div>'
        f'<div style="height:2px;background:{INK};margin-bottom:10px"></div>{rows}'
        f'<div style="font-size:17px;color:{DIM};margin-top:12px;text-align:center">{len(chapters)} chapters, every paragraph anchored</div>'
    )
)

# 2. Metrics chart: words per chapter against the book's own average.
wpc = metrics["words_per_chapter"]
avg = wpc["book"]
bars = ""
H = 300
top = max(c["words"] for c in chapters)
for i, c in enumerate(chapters, 1):
    h = round(H * c["words"] / top)
    hot = c["words"] > 2 * avg
    col = RED if hot else BLUE
    lab = (
        f'<div style="font-size:15px;color:{RED};font-weight:700;margin-bottom:3px">{c["words"]:,}</div>'
        if hot
        else ""
    )
    bars += (
        f'<div style="flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end">{lab}'
        f'<div style="width:78%;height:{h}px;background:{col};border-radius:3px 3px 0 0"></div>'
        f'<div style="font-size:18px;margin-top:5px">{i}</div></div>'
    )
ly = round(H * avg / top)
(out / "chart.html").write_text(
    page(
        f'<div style="font-size:24px;font-style:italic">Words per chapter</div>'
        f'<div style="position:relative;height:{H + 60}px;margin-top:40px"><div style="position:absolute;left:0;right:0;'
        f'bottom:{ly + 28}px;border-top:2px dashed {INK}"></div><div style="position:absolute;left:0;top:-30px;font-size:17px;color:{DIM}">'
        f"dashed line: the book’s average, {avg:,.0f}</div>"
        f'<div style="display:flex;align-items:flex-end;height:100%">{bars}</div></div>'
    )
)

# 3. Findings: real checklist checks, each pointing at a place a script measured.
checks = {}
for f in sorted((repo / "checklist/areas").glob("*.toml")):
    a = tomllib.loads(f.read_text())
    for c in a.get("check", []):
        for m in c.get("metrics", []):
            checks.setdefault((c["id"], m), (a["title"], c["title"], c["question"]))
picks = [
    (
        "style-and-syntax.paragraphing",
        "long_paragraph_rate",
        "c04.s1.p1",
        lambda it: f"a {it['words']}-word paragraph",
    ),
    (
        "dialogue.dialogue-length",
        "long_speech_count",
        "c01.s1.p8",
        lambda it: f"a speech of {it['words']} words",
    ),
    (
        "lexicon-and-sound.echoes-crutch-words",
        "repeated_ngram_rate",
        "c02.s1.p36",
        lambda it: f'"{it["ngram"]}" returns {it["count"]} times',
    ),
    (
        "manuscript-closure.orthotypography",
        "typo_signals",
        "c06.s1.p1",
        lambda it: f'a doubled word: "{it["text"]}"',
    ),
]
cards = []
for check_id, metric, anchor, say in picks:
    it = next(i for i in metrics[metric]["items"] if i["anchor"] == anchor)
    loc = locate(anchor)
    area, title, _ = checks[(check_id, metric)]
    cards.append(
        page(
            f'<div style="font-size:17px;letter-spacing:2px;text-transform:uppercase;color:{RED}">{e(area)}</div>'
            f'<div style="font-size:31px;font-weight:700;margin:6px 0 10px">{e(title)}</div>'
            f'<div style="font-size:25px;line-height:1.3;color:{BLUE};font-style:italic">{e(say(it))}</div>'
            f'<div style="font-size:19px;line-height:1.35;margin-top:12px;color:{DIM}">Chapter {loc["chapter"].split(" ")[0]}, p. ≈{loc["page"]}<br>'
            f"“{e(loc['first_words'])}…” … “{e(loc['last_words'])}”</div>",
            20,
        )
    )
for i, c in enumerate(cards):
    (out / f"finding{i + 1}.html").write_text(c)

# 4. The chat answer: the locate card for the longest wall of text in the middle.
loc = locate("c04.s1.p1")
words = next(
    i["words"] for i in metrics["long_paragraph_rate"]["items"] if i["anchor"] == "c04.s1.p1"
)
mean = metrics["paragraph_length_mean"]["book"]
(out / "answer.html").write_text(
    page(
        f'<div style="font-size:15px;letter-spacing:2px;text-transform:uppercase;color:{RED}">Chapter {e(loc["chapter"])}</div>'
        f'<div style="font-size:23px;margin:6px 0">page ≈{loc["page"]}, one block of <b>{words}</b> words</div>'
        f'<div style="font-size:19px;line-height:1.35;color:{BLUE};font-style:italic">starts “{e(loc["first_words"])}…”<br>'
        f"ends “…{e(loc['last_words'])}”</div>"
        f'<div style="font-size:15px;color:{DIM};margin-top:8px">the book’s paragraphs average {mean:.0f} words</div>',
        22,
    )
)
(out / "answer.txt").write_text(f"{words} {mean:.0f}\n")

# 5. Draft 1 against draft 2: one cell per paragraph, coloured by what happened to it.
al = json.loads((home / "index/v002/alignment.json").read_text())
cnt = al["counts"]
colour = {
    "unchanged": "#d9ccb0",
    "modified": "#c9a227",
    "moved": BLUE,
    "split": "#5a7d3a",
    "merged": "#7b4a8c",
    "deleted": RED,
}
cells = "".join(
    f'<i title="{p["status"]}" style="display:inline-block;width:20px;height:20px;margin:2px;border-radius:3px;'
    f'background:{colour.get(p["status"], "#999")}"></i>'
    for p in al["old"]
)
legend = "".join(
    f'<span style="margin-right:16px;white-space:nowrap"><i style="display:inline-block;width:15px;height:15px;'
    f'border-radius:3px;background:{colour[k]};margin-right:6px;vertical-align:-1px"></i>{k} {cnt[k]}</span>'
    for k in colour
    if cnt.get(k)
)
(out / "diff.html").write_text(
    page(
        f'<div style="font-size:24px;font-style:italic;margin-bottom:8px">Draft 1, paragraph by paragraph</div>'
        f'<div style="line-height:0;font-size:0">{cells}</div>'
        f'<div style="font-size:17px;margin-top:12px;line-height:1.7">{legend}<span style="white-space:nowrap">inserted {cnt["inserted"]}</span></div>'
    )
)
print("prepared", len(list(out.glob("*.html"))), "pages")

# 6. Text panels: the manuscript's opening, what the metrics said, what the diff said.
text = (home / "text/v001.txt").read_text().split("\n")
start = next(i for i, p in enumerate(text) if p.startswith("STORY OF THE DOOR"))
first = text[start + 1]
cut = first.index(". ", 330) + 1  # end of a sentence, so the excerpt reads whole
(out / "manuscript.txt").write_text(f"{text[start]}\n\n{first[:cut]} …\n")
pick = [
    ("words_per_chapter", "words per chapter, average"),
    ("dialogue_ratio", "dialogue share of the text"),
    ("sentence_length_mean", "sentence length, words"),
    ("mtld", "vocabulary richness (MTLD)"),
    ("adverb_density", "adverbs per 1,000 words"),
]
lines = ["$ lc metrics --workspace jekyll", lc("metrics", "--workspace", ws).splitlines()[0]]
lines += [f"{metrics[k]['book']:>8,.2f}  {label}" for k, label in pick]
(out / "measured.txt").write_text("\n".join(lines) + "\n")
d = lc("diff", "--workspace", ws, "v001", "v002").splitlines()[0].replace("v001 -> v002: ", "")
(out / "diff.txt").write_text(
    "$ lc diff --workspace jekyll v001 v002\n" + "\n".join(x.strip() for x in d.split(", ")) + "\n"
)
