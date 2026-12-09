# Fictional training vault

Demo and test notes for the MCP server resources (`TREINO_NOTES_DIR`) and for the MCP chat eval. Everything here is invented.

- Served: every `.md` file under this folder, in any subfolder (ADR 0011). Hidden folders (`.obsidian`, `.claude`, any `.*`) and non-Markdown files are not served.
- `rules/` holds the operational restrictions (“no overhead axial loading” and “max RPE 8”, fictional) and other methodology notes; `current-cycle.md` is the current cycle.
- `archive/`, `science/`, `logs/`, `inbox/` and `health/` stand for the other vault folders. Notes in `archive/` and `inbox/` never count as restrictions or current cycle, even when their name looks like one. A note in `logs/` can be the current cycle, never a restriction.
