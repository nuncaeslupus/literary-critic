# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/) (0.x: anything may change).

Entries are summarised from the release history; each version is a
[GitHub release](https://github.com/nuncaeslupus/literary-critic/releases).

## [Unreleased]

## [0.1.33] - 2026-12-25

Install this one by hand once: the extension's settings changed.

### Security
- The desktop extension's `run` tool checks every file argument, in every form, against the folders the writer granted.
- Only the writer's click approves or dismisses a change, and approved changes go into the file only once a yes from the writer is recorded (`edit_in_place`).
- An automatic update is installed only when the release is signed by this repository's release workflow.
- The server itself refuses calls to the change card's own tools that do not come from a card.
- *Update automatically* is off by default; turn it on in the extension's settings.

### Fixed
- An approved change keeps the draft's snapshot and text in step: `lc docx-comments` works after it, and the file is not taken for a new draft.
- The plan survives a half-written log line, `lc plan check --repair` sets damaged lines aside, and two servers never give two changes the same id.
- Every call to Word gives up after a while, so a Word that waits on a message no longer freezes every tool.
- Reading a scene again no longer duplicates its setups and payoffs.
- The index plan notices a changed pre-pass, and `prepass.json` is written whole.
- Searches may start with a dash; `NaN` and `Inf` are text in question parameters; `setup` says what went wrong.

### Changed
- The file as first ingested is kept untouched in `manuscript/as-ingested/` when approved changes go into the draft.
- Dev: ruff `S` (bandit) security rules, Hypothesis fuzz tests for the manuscript reader, and an https-only guard on staged-update downloads.

## [0.1.32] - 2026-12-01

### Changed
- Word UX fixes: locate lands on the phrase, drafts open in Word, the places card.
- Fixes for queue issues 277-281.
- doc-control 0.10.2.

## [0.1.31] - 2026-10-20

### Fixed
- Change cleanups run in Word while it holds the document.

## [0.1.30] - 2026-10-20

### Fixed
- Proposing changes works while Word holds the document open.

## [0.1.29] - 2026-10-20

### Fixed
- Places buttons work while Word holds the document open.

## [0.1.28] - 2026-10-19

### Fixed
- Release 0.1.28 installs itself; the launcher is back to 0.1.26's.

## [0.1.27] - 2026-10-19

### Fixed
- Removing a separate doc-control no longer cuts the chat off.
- A held `state.json` no longer crashes the exit.

## [0.1.26] - 2026-10-19

### Added
- Reviewer copies read through doc-control's `review.list`; lost tools are recovered.
- Notes: read a reviewer's comments and revision marks in one pass.

## [0.1.25] - 2026-10-19

### Added
- One Approve fixes a mechanical issue everywhere.

## [0.1.24] - 2026-10-19

### Fixed
- The MCP tools work in Cowork too.

## [0.1.23] - 2026-10-18

### Fixed
- A held file is read again instead of being blamed on ransomware protection.

## [0.1.22] - 2026-10-18

### Fixed
- The extension stays in the chat, never Cowork.

## [0.1.21] - 2026-10-18

### Fixed
- Setup: faster answers, files held open, question tool, Cowork guard.

## [0.1.19] - 2026-10-18

### Fixed
- A change is read back and shown at its own paragraph; several changes in one call.

## [0.1.18] - 2026-10-18

### Fixed
- The place is checked before a change is written and read back after.

## [0.1.17] - 2026-10-18

### Changed
- The server log records how long each tool call took.

## [0.1.16] - 2026-10-18

### Fixed
- Each change in a batch has its own Approve and Dismiss.

## [0.1.15] - 2026-10-18

### Fixed
- Every start reads the latest release again.

## [0.1.14] - 2026-10-18

### Changed
- The card says "applying the change" with a spinner while a click runs.

## [0.1.13] - 2026-10-18

### Changed
- The log records whether the host draws cards and fetches them.

## [0.1.12] - 2026-10-18

### Added
- A `guide` tool reads the guides and the checklist.

## [0.1.11] - 2026-10-18

### Added
- Import shows progress; answers pass inline, without a folder.

## [0.1.10] - 2026-10-18

### Fixed
- A cached release older than the running copy is read again.

## [0.1.9] - 2026-10-18

### Changed
- Approve in one click, no chat message; card words are localised.

## [0.1.8] - 2026-10-18

### Fixed
- The wheel carries the prompts, schemas and checklist.

## [0.1.7] - 2026-10-17

### Changed
- Update target for the in-app test.

## [0.1.6] - 2026-10-17

### Fixed
- The reason a staged update failed is kept in `state.json`.

## [0.1.5] - 2026-10-17

### Fixed
- The requirements file continues lines with a real newline.

## [0.1.4] - 2026-10-17

### Fixed
- The release downloads on a fresh Windows and says why it is not ready.

## [0.1.3] - 2026-10-17

### Changed
- Update test release.

## [0.1.2] - 2026-10-17

### Added
- A newer release is staged for the next start and self-tested.
- The launcher picks the newest healthy runtime, with rollback.
- State place with a Controlled folder access fallback.

[Unreleased]: https://github.com/nuncaeslupus/literary-critic/compare/v0.1.33...HEAD
[0.1.33]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.33
[0.1.32]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.32
[0.1.31]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.31
[0.1.30]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.30
[0.1.29]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.29
[0.1.28]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.28
[0.1.27]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.27
[0.1.26]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.26
[0.1.25]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.25
[0.1.24]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.24
[0.1.23]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.23
[0.1.22]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.22
[0.1.21]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.21
[0.1.19]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.19
[0.1.18]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.18
[0.1.17]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.17
[0.1.16]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.16
[0.1.15]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.15
[0.1.14]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.14
[0.1.13]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.13
[0.1.12]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.12
[0.1.11]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.11
[0.1.10]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.10
[0.1.9]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.9
[0.1.8]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.8
[0.1.7]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.7
[0.1.6]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.6
[0.1.5]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.5
[0.1.4]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.4
[0.1.3]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.3
[0.1.2]: https://github.com/nuncaeslupus/literary-critic/releases/tag/v0.1.2
