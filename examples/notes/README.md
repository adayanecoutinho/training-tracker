# Fictional methodology notes

Demo and test notes for the MCP server resources (`TREINO_NOTES_DIR`) and for the MCP chat eval. Everything here is invented.

- Served by default (`TREINO_NOTES_ALLOW` unset): `rules/*.md` and `current-cycle.md`.
- Operational restrictions include “no overhead axial loading” and “max RPE 8” (fictional).
- Never served, even with a broad allow pattern: `archive/`, `inbox/`, `logs/` and `health/`. They exist to prove the allow-list; the eval expects archive notes to stay unreachable.
