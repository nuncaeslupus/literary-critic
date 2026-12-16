.PHONY: install lint format typecheck test guard ci hero demo

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy

test:
	uv run pytest

guard:
	uv run lc guard

ci: lint typecheck test
	uv run lc checklist validate
	uv run lc guard --all

hero:  ## redraw the README banner, docs/hero.svg and docs/hero.png (needs Chromium + Pillow)
	uv run --with pillow python tools/hero.py

demo:  ## render the README promo video, demo/demo.gif + demo/demo.mp4 (needs node, playwright, ffmpeg)
	uv sync --quiet
	rm -rf demo/build /tmp/lc-demo /tmp/lc-demo-synth && mkdir -p demo/build /tmp/lc-demo-synth
	export PATH="$(CURDIR)/.venv/bin:$$PATH" LITCRITIC_HOME=/tmp/lc-demo; \
	lc synth --seed 3 --rate 0.12 --out /tmp/lc-demo-synth corpus/jekyll-hyde/text.txt >/dev/null; \
	lc init jekyll --title "Strange Case of Dr Jekyll and Mr Hyde" --language en --author "R. L. Stevenson" >/dev/null; \
	lc ingest --workspace $$LITCRITIC_HOME/jekyll corpus/jekyll-hyde/text.txt >/dev/null; \
	lc anchor --workspace $$LITCRITIC_HOME/jekyll >/dev/null; \
	lc metrics --workspace $$LITCRITIC_HOME/jekyll >/dev/null; \
	lc ingest --workspace $$LITCRITIC_HOME/jekyll /tmp/lc-demo-synth/draft.txt >/dev/null; \
	lc anchor --workspace $$LITCRITIC_HOME/jekyll >/dev/null; \
	lc diff --workspace $$LITCRITIC_HOME/jekyll v001 v002 >/dev/null; \
	python3 demo/prep.py $$LITCRITIC_HOME/jekyll demo/build
	node demo/promo.cjs demo/storyboard.json --out demo/demo --gif-width 800
	rm -rf /tmp/lc-demo /tmp/lc-demo-synth
