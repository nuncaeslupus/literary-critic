---
id: t-dacc94be
title: "setup tool reports ingest and workspace errors by their own code"
label: "setup error codes"
priority: 10
status: merged
touches: [src/litcritic/mcp.py]
---

The MCP setup tool reports ingest and workspace failures as "internal", so the model cannot tell the writer what to do. Map them to their own error codes and messages.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
uv run pytest -q tests/test_mcp.py tests/test_setup.py -k test_setup_reports_ingest_errors_with_their_code
```
