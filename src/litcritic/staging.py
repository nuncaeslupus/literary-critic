"""Self-update (release phase 2): build a newer release's runtime for the launcher.

When the writer turned "Update automatically" on (``LC_AUTO_UPDATE``; off by default) and
the update check finds a newer release, ``stage`` downloads its hashed requirements and
checks their Sigstore signature: only the release workflow of this repository, run on
``main``, can have made it (``IDENTITY``). The requirements pin every package, the
project's wheel included, by hash. Then it builds ``runtime/X.Y.Z`` with the uv the app
gave this server (``UV``, release Q-5), self-tests it (``initialize`` and
``tools/list``) and only then names it ``current`` in ``runtime/state.json``.
``extension/launch.py`` runs it at the next start and rolls back if it fails to start.
Nothing changes in the running server.

The check runs in a throwaway environment with ``sigstore``, itself pinned by hash in this
package (``data/update-verifier.txt``). A release that sets ``needs_bundle`` (the manifest or
the launcher changed), a signature that is missing or wrong, the setting off, or no uv
leaves the phase-1 notice instead. Any failure leaves the runtime unnamed; it is retried
the next day.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from litcritic import __version__, kit

AUTO_ENV = "LC_AUTO_UPDATE"  # the manifest passes the writer's checkbox; unset means off
ROOT_ENV = "LC_RUNTIME_DIR"  # tests; else %LOCALAPPDATA%\literary-critic\runtime
DOWNLOAD = "https://github.com/nuncaeslupus/literary-critic/releases/download/v{v}/{name}"
RETRY_SECONDS = kit.CACHE_SECONDS  # a failed staging is retried the next day
# Longer than every step's timeout together: an older lock was left by a dead server.
LOCK_SECONDS = 3 * 3600
    3 * 3600
)  # longer than every step's timeout together; an older lock was left by a server that died mid-staging
STEP_TIMEOUT = 900  # seconds for each uv step; installing pulls pywin32 from PyPI
SELFTEST_TIMEOUT = 120
PRIME_TIMEOUT = 60.0  # seconds for the Windows TLS fetch that installs a missing root
ON = {"1", "true", "yes", "on"}  # anything else is off, an unexpanded placeholder included
IDENTITY = (
    "https://github.com/nuncaeslupus/literary-critic/.github/workflows/release.yml@refs/heads/main"
)
BUNDLE = ".sigstore.json"  # beside each release asset
ISSUER = "https://token.actions.githubusercontent.com"
VERIFIER = Path(__file__).parent / "data" / "update-verifier.txt"
VERIFY_TIMEOUT = 120


class Unverified(Exception):
    """A release file is not signed by this repository's release workflow."""


Fetch = Callable[[str], bytes]
Run = Callable[..., Any]  # subprocess.run's signature

SELFTEST = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"capabilities": {}, "clientInfo": {"name": "staging", "version": "0"}},
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
]


def runtime_root() -> Path:
    if os.environ.get(ROOT_ENV):
        return Path(os.environ[ROOT_ENV])
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "literary-critic" / "runtime"


def enabled() -> bool:
    return os.environ.get(AUTO_ENV, "").strip().lower() in ON


def find_uv() -> str | None:
    return os.environ.get("UV") or shutil.which("uv")


def python_of(runtime: Path) -> Path:
    if sys.platform == "win32":
        return runtime / "Scripts" / "python.exe"
    return runtime / "bin" / "python"


def load(root: Path) -> dict[str, Any]:
    try:
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


SAVE_TRIES = 5  # Windows, or an antivirus scan, holds state.json for a moment
SAVE_WAIT = 0.2


def save(root: Path, state: dict[str, Any]) -> None:
    """Write ``state.json`` through a temporary file of this process's own (the launcher
    of a second server may be saving too), trying again while Windows holds it."""
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"state.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    for attempt in range(SAVE_TRIES):
        try:
            tmp.replace(root / "state.json")
            return
        except PermissionError:
            if attempt + 1 == SAVE_TRIES:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(SAVE_WAIT)


def _newer(version: object, than: str = __version__) -> bool:
    mine, other = kit._parse(than), kit._parse(str(version))
    return mine is not None and other is not None and other > mine


def running_staged() -> str | None:
    """The staged version this server runs, when the launcher started one."""
    with contextlib.suppress(OSError):
        prefix = Path(sys.prefix).resolve()
        if prefix.parent == runtime_root().resolve():
            return prefix.name
    return None


def status() -> dict[str, bool]:
    """``applied`` (once per version: this start runs a staged update) and
    ``restart_needed`` (a staged newer version waits for the app to restart)."""
    try:
        root = runtime_root()
        state = load(root)
        running = running_staged()
        applied = running is not None and state.get("announced") != running
        if applied:
            state["announced"] = running
            save(root, state)
        current = state.get("current")
        waiting = _newer(current) and current not in (state.get("bad") or [])
        return {"applied": applied, "restart_needed": waiting}
    except Exception:  # an unreadable runtime folder is no update, never an error
        return {"applied": False, "restart_needed": False}


def _get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"refusing a non-https download: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": "literary-critic"})  # noqa: S310  _get refuses any non-https URL first
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310  _get refuses any non-https URL first
        body: bytes = resp.read()
        return body


def download(url: str) -> bytes:
    """``url``'s body. The assets redirect to another host than the update check reads,
    whose root a fresh Windows may lack too: one fetch through Windows' own TLS installs
    it (its answer is not used: it cannot carry a binary body), then urllib tries again."""
    try:
        return _get(url)
    except Exception as exc:
        if not kit._cert_unverified(exc):
            raise
        kit._windows_fetch(url, PRIME_TIMEOUT)
        return _get(url)


@contextlib.contextmanager
def _lock(root: Path) -> Iterator[bool]:
    """One staging at a time: the app may start two servers at once."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "staging.lock"
    with contextlib.suppress(OSError):
        if time.time() - path.stat().st_mtime > LOCK_SECONDS:
            path.unlink()
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        yield False
        return
    try:
        yield True
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def _quiet() -> dict[str, Any]:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def selftest(python: Path, run: Run = subprocess.run) -> bool:
    """The staged server answers ``initialize`` and lists its tools."""
    lines = "".join(json.dumps(m) + "\n" for m in SELFTEST)
    env = {**os.environ, AUTO_ENV: "false"}  # the self-test never stages in turn
    try:
        done = run(
            [str(python), "-m", "litcritic", "mcp"],
            input=lines,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=SELFTEST_TIMEOUT,
            env=env,
            **_quiet(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    replies: dict[Any, Any] = {}
    for line in str(done.stdout).splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            reply = json.loads(line)
            replies[reply.get("id")] = reply
    tools = (replies.get(2) or {}).get("result", {}).get("tools")
    return bool((replies.get(1) or {}).get("result")) and bool(tools)


def make_verifier(target: Path, uv: str, run: Run = subprocess.run) -> Path:
    """An environment with ``sigstore``, wheels only and pinned by hash; its Python."""
    python = python_of(target)
    for cmd in (
        [uv, "venv", "--python", sys.executable, str(target)],
        [uv, "pip", "install", "--require-hashes", "--no-build", "--python", str(python),
         "-r", str(VERIFIER)],
    ):  # fmt: skip
        run(cmd, check=True, capture_output=True, timeout=STEP_TIMEOUT, **_quiet())
    return python


def verify(python: Path, path: Path, run: Run = subprocess.run, identity: str = IDENTITY) -> None:
    """``path`` was signed by the release workflow on ``main``, or ``Unverified``. Without
    Sigstore's current keys there is no answer: ``ConnectionError``, tried again later."""
    cmd = [str(python), "-I", "-m", "sigstore", "verify", "identity",
           "--bundle", f"{path}{BUNDLE}", "--cert-identity", identity,
           "--cert-oidc-issuer", ISSUER, str(path)]  # fmt: skip
    try:
        run(cmd, check=True, capture_output=True, timeout=VERIFY_TIMEOUT, **_quiet())
    except subprocess.TimeoutExpired as exc:
        raise ConnectionError(f"checking {path.name} took too long") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        if b"refresh TUF" in (getattr(exc, "stderr", None) or b""):
            raise ConnectionError(f"could not reach Sigstore to check {path.name}") from exc
        raise Unverified(f"{path.name}: {_why(exc)}") from exc


def _build(version: str, root: Path, uv: str, fetch: Fetch, run: Run) -> str:
    meta = json.loads(fetch(DOWNLOAD.format(v=version, name="release.json")))
    if meta.get("needs_bundle") is not False:  # ``reinstall`` is for updaters that check nothing
        return "reinstall"
    downloads = root / "downloads" / version
    shutil.rmtree(downloads, ignore_errors=True)
    downloads.mkdir(parents=True)
    reqs = f"requirements-{version}.txt"
    wheel = f"literary_critic-{version}-py3-none-any.whl"

    def get(name: str) -> None:
        (downloads / name).write_bytes(fetch(DOWNLOAD.format(v=version, name=name)))

    get(reqs)
    try:
        get(reqs + BUNDLE)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        raise Unverified(f"{reqs} has no signature") from exc
    verify(make_verifier(downloads / "verifier", uv, run), downloads / reqs, run)
    # An older release's files are signed too: these must be for this very version.
    if f" @ ./{wheel} " not in (downloads / reqs).read_text(encoding="utf-8"):
        raise Unverified(f"{reqs} is for another version")
    get(wheel)
    target = root / version
    shutil.rmtree(target, ignore_errors=True)
    steps = (
        [uv, "venv", "--python", sys.executable, str(target)],
        [uv, "pip", "install", "--require-hashes", "--python", str(python_of(target)),
         "-r", str(downloads / reqs)],
    )  # fmt: skip
    for cmd in steps:  # the requirements name the wheel relative to its folder
        run(cmd, cwd=downloads, check=True, capture_output=True, timeout=STEP_TIMEOUT, **_quiet())
    shutil.rmtree(downloads, ignore_errors=True)
    if not selftest(python_of(target), run):
        shutil.rmtree(target, ignore_errors=True)
        return "failed"
    state = load(root)
    old = state.get("current")
    if old != version:
        state["previous"] = old if isinstance(old, str) else None
    state["current"] = version
    (state.get("failures") or {}).pop(version, None)
    (state.get("errors") or {}).pop(version, None)
    save(root, state)
    return "staged"


def stage(
    latest: str | None,
    *,
    force: bool = False,
    fetch: Fetch = download,
    run: Run = subprocess.run,
) -> str:
    """Stage release ``latest`` for the next start. The outcome: ``staged``, ``ready``
    (staged before), ``none`` (nothing newer), ``off`` (setting off or no uv),
    ``reinstall`` (needs the ``.mcpb``), ``unverified`` (its signature is missing or
    wrong: nothing was installed), ``busy`` (another server is staging) or
    ``failed``. ``force`` ("update now") skips the daily retry limit."""
    if not latest or not _newer(latest):
        return "none"
    uv = find_uv()
    if not enabled() or not uv:
        return "off"
    root = runtime_root()
    state = load(root)
    if latest in (state.get("bad") or []):
        return "failed"
    if state.get("current") == latest and python_of(root / latest).is_file():
        return "ready"
    tried = (state.get("tried") or {}).get(latest)
    if not force and isinstance(tried, int | float) and time.time() - tried < RETRY_SECONDS:
        return "failed"
    with _lock(root) as held:
        if not held:
            return "busy"
        state.setdefault("tried", {})[latest] = time.time()
        save(root, state)
        try:
            outcome = _build(latest, root, uv, fetch, run)
        except Unverified as exc:
            _note(root, latest, str(exc))
            return "unverified"
        except Exception as exc:  # offline, a bad hash, a uv error: try again tomorrow
            shutil.rmtree(root / latest, ignore_errors=True)
            _note(root, latest, _why(exc))
            return "failed"
        finally:
            shutil.rmtree(root / "downloads" / latest, ignore_errors=True)
        if outcome == "failed":
            _note(root, latest, "the self-test failed")
        return outcome


def _note(root: Path, version: str, why: str) -> None:
    state = load(root)
    state.setdefault("errors", {})[version] = why
    save(root, state)


def _why(exc: Exception) -> str:
    """One line saying why staging failed, kept in ``state.json`` for a support check."""
    out = getattr(exc, "stderr", None) or getattr(exc, "output", None) or b""
    tail = out.decode(errors="replace") if isinstance(out, bytes) else str(out)
    return f"{type(exc).__name__}: {exc} {tail[-500:]}".strip()
