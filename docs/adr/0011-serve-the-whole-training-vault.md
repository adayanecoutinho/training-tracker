---
description: The MCP server serves every Markdown note of the training vault, not an allow-list; only restrictions and RPE ceilings keep the "read before prescribing" rule.
---

# 0011. Serve the whole training vault

Status: accepted. Revises [0006](0006-read-only-mcp-server.md), [0009](0009-training-constraints-and-instructions.md) and [0010](0010-computed-cycle-state.md).

## Context

The owner already plans and adjusts her training in a chat that reads the whole training vault: methodology and routines, the scientific background, the archive of past cycles and consultations, logs, behavior, cardio and the inboxes. The MCP server served only an allow-list (`TREINO_NOTES_ALLOW`) plus a deny list for archive, inbox, logs and health terms, and its instructions told the client that those notes were unavailable and that only numbers written in a note could be used. The MVP is to reproduce today's use, not to add rules: the agent should be flexible with plan, exercises and volume, and the training restrictions still hold.

## Decision

1. **Every `.md` file under `TREINO_NOTES_DIR` is a resource.** Excluded: any path part that starts with a dot (`.obsidian`, `.claude`, `.git`, `.trash`), non-Markdown files, symlinks whose resolved path leaves the root or lands in a hidden folder, and files over 1 MiB. Symlinked folders are not walked. `read_raw` re-checks the resolved path. `TREINO_NOTES_ALLOW` and the deny list are removed; the variable is ignored if set.
2. **Roles stay narrow.** `note_role` is unchanged, except that notes under an archive or inbox folder never get a role, and notes under a logs folder can only be the current cycle (revision below). An old copy of the restrictions or of the current cycle cannot become a rule in force or compete with the current-cycle block.
3. **Routine ids are hidden in every served note**, not only the current one, so an archived cycle cannot leak them. Each id becomes `[hidden id]` and the rest of the text is served ([0010](0010-computed-cycle-state.md), revision of 2026-12-30). Until then, the whole front matter with the cycle block was removed.
4. **The cycle note comes from the same root.** It is found by name ("ciclo atual" or "current cycle") anywhere outside archive, inbox and logs. A separate mount at `ciclo/` keeps working, but must be removed once the root is the whole vault, or two current-cycle notes with a block give `invalid_block`.
5. **Descriptions follow the folder, without a rule tone.** Methodology and routines: what the person follows. Scientific background: for reference. Archive: past cycles and earlier consultations. Logs: records and lessons. Inbox: drafts. Only restrictions and RPE ceilings say "read before prescribing; not negotiable".
6. **Instructions.** Everything in the vault is available. The agent may use the scientific background to support a decision and be flexible with plan, exercises and volume. Restrictions and RPE ceilings are not negotiable. Hevy titles and session notes stay unavailable. The embedded snapshot still holds only restrictions and the current cycle, within `INSTRUCTIONS_CONSTRAINTS_LIMIT`.
7. **Eval.** The archived-cycle scenarios now expect the archived note to be read. The eval role rule uses the server's folder rule, so `98-Arquivo` is archive.

## Alternatives considered

- **Widen `TREINO_NOTES_ALLOW` in deploy only.** Rejected: the deny list would still block the archive, logs and inboxes, and the instructions would still say they are unavailable.
- **A setting naming the cycle note path.** Rejected for now: the name rule already finds it, and one more variable is one more thing to keep in sync.

## Consequences

- Positive: the chat sees what the owner already shows it today; nothing new to configure besides the mount.
- Risk: health data is now served. The server stays private, on the VPS, reached only by the owner over SSH, with no public port. Note content and names never go to logs, PRs or the public repository; startup prints counts only.
  - Note, 2026-12-23: the access path in this item is superseded by [0012](0012-internal-http-with-gateway-assertion.md). The chat now reaches the server through the MCP gateway, over HTTP on an internal port. The MCP server still has no public port.
- Risk: a note outside the archive whose name contains `restric`, `teto` with `rpe`, or `ciclo atual` gets that role. The startup line prints how many notes have each role, so a surprise is visible.
- Risk: the VPS copy may keep notes deleted at the origin if the sync does not delete. Those would now be served.
- ADR 0009's "what never enters" list and ADR 0006's "rules, restrictions and current cycle" scope are replaced by this ADR. The `notes://methodology/` URI prefix is kept so clients and the eval role map do not break.

## Revision 2026-12-09: the current-cycle note in a logs folder

In the vault, the current-cycle note lives in a logs folder. With logs treated like the archive, the server found no current-cycle note and `cycle_state` returned `not_configured`. Notes under a logs folder now keep the current-cycle role and never get the restrictions role. The folder that decides is still the first one that matches, so a copy under an archive folder, even inside a logs subfolder, has no role. Two current-cycle notes with a block outside archive and inbox still return `invalid_block`.
