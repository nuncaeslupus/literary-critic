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

# reelspec renders demo/board.yaml; override REELSPEC with a local checkout path to test.
REELSPEC ?= git+https://github.com/nuncaeslupus/reelspec@a74a63cf7fcfdcc63500828bf3b5fa7a0bd7b33a
demo:  ## render the README promo video, demo/demo.gif + demo/demo.mp4 from demo/board.yaml (needs uv, Chromium, ffmpeg)
	uvx --from "$(REELSPEC)" reelspec render demo/board.yaml --format gif,mp4 -o demo/demo
