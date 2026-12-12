"""Atheris coverage-guided fuzz harness (also detected by OpenSSF Scorecard).

Run: uv run --with atheris python fuzz/fuzz_ingest.py -atheris_runs=100000
The hypothesis tests in tests/ cover the same contract on every CI run.
"""

import contextlib
import sys
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from litcritic import ingest

_SUFFIXES = (".docx", ".odt", ".txt", ".md")


def test_one_input(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    suffix = _SUFFIXES[fdp.ConsumeIntInRange(0, len(_SUFFIXES) - 1)]
    with contextlib.suppress(ingest.IngestError):
        ingest.read(Path(f"draft{suffix}"), fdp.ConsumeBytes(4000))


if __name__ == "__main__":
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
