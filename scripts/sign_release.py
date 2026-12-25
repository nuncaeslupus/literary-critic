"""Sign a release's assets as this workflow, then check them the way the updater does.

``release.yml`` runs it before publishing, so a release always carries the
``<asset>.sigstore.json`` bundles that ``litcritic.staging`` asks for. With no files it only
builds the verifier, which proves on a pull request that it still installs.

    uv run --no-dev python scripts/sign_release.py [FILE ...]
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from litcritic import staging


def main(files: list[str]) -> int:
    uv = staging.find_uv()
    if uv is None:
        raise SystemExit("uv not found")
    with tempfile.TemporaryDirectory() as tmp:
        python = staging.make_verifier(Path(tmp) / "verifier", uv)
        tool = [str(python), "-I", "-m", "sigstore"]
        subprocess.run([*tool, "--version"], check=True)  # noqa: S603  argv list, no shell
        if not files:
            return 0
        subprocess.run([*tool, "sign", *files], check=True)  # noqa: S603  argv list, no shell
        # A tag pushed by hand signs as that tag: published, but never a self-update.
        identity = f"{staging.IDENTITY.split('@')[0]}@{os.environ['GITHUB_REF']}"
        for name in files:
            staging.verify(python, Path(name), identity=identity)
            print(f"signed {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
