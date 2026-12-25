---
id: t-db8a93a5
title: "Check every path argument of the run tool against the granted folders"
label: "run tool path checks"
priority: 10
status: merged
tags: [SECURITY]
touches: [src/litcritic/mcp.py]
---

The run tool checks path arguments against the granted folders, but not in every argument form argparse accepts. Check all forms the same way (option and value in one argument included). Write the failing test first. Details are in the review thread, not here.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
uv run pytest -q tests/test_mcp.py -k test_run_checks_every_path_argument
```
