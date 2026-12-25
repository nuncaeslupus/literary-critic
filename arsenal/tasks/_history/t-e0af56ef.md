---
id: t-e0af56ef
title: "architecture.md names a command that does not exist"
label: "fix docx-out doc name"
priority: 10
status: merged
touches: [docs/architecture.md]
---

docs/architecture.md says `lc docx-out`; the command is `lc docx-comments`.

Found in the 25 Dec 2026 error review (main 9c00521, 0.1.32).

## Acceptance gate

```bash
! grep -n 'lc docx-out' docs/architecture.md
```
