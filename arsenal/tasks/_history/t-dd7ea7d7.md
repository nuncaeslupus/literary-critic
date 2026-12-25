---
id: t-dd7ea7d7
title: "Write prepass.json atomically and guard the plan against a changed pre-pass"
label: "atomic prepass write"
priority: 10
status: merged
touches: [src/litcritic/prepass.py, src/litcritic/packets.py]
---

prepass.write uses a plain write_text while plan.json is written atomically. Entity packets store index ranges into prepass.json's candidate list, so running `lc index prepass` after `lc index plan` (which may have removed rejected or covered candidates) silently shifts what a packet renders. Write atomically, and store a hash or the names so a mismatch is refused.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
uv run pytest -q tests/test_index.py tests/test_prepass.py -k test_plan_detects_a_changed_prepass
```
