---
id: t-f79efddc
title: "Decide: enforce app-only tools in the server"
label: "server-side app-only tools"
priority: 10
status: merged
requires: [human:gate]
tags: [RETHINK]
touches: [src/litcritic/mcp.py]
---

Rethink idea, needs Ivan's decision. Tools meant for the app's own UI are hidden from the model only by the host. Decide whether the server should also tell the two callers apart where it can.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
uv run pytest -q tests/test_mcp.py -k test_app_only_tools_refuse_model_calls
```
