---
id: t-fe5e3bb0
title: "Plan log survives a torn line and concurrent writers"
label: "robust plan log"
priority: 5
status: merged
touches: [src/litcritic/plan.py, src/litcritic/change.py]
---

One half-written line in plan/log.jsonl makes every plan and change command fail with PlanError, and `lc plan check --repair` fails the same way because it loads the state first. The log has no lock, so two servers on one workspace can mint the same change id. Skip or quarantine a torn last line (repair must work), and lock the append with the id allocation.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
uv run pytest -q tests/test_plan.py tests/test_change.py -k 'test_torn_log_line_is_repairable or test_change_ids_are_unique_across_writers'
```
