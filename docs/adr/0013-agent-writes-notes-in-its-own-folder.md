---
description: "The agent writes free-text notes only in its own vault folder, which lives on the server and is pulled one way to the owner's machine; two tools behind `training:write`, no content rules."
---

# 0013. The agent writes notes in its own folder

Status: accepted, 2026-12-11. Revises [0006](0006-read-only-mcp-server.md) §2 (editing the notes), [0009](0009-training-constraints-and-instructions.md) (what `training_constraints` returns), [0010](0010-computed-cycle-state.md) (the cycle note governs everything else), [0011](0011-serve-the-whole-training-vault.md) §2 and §6 (roles, instructions, the header of a served note) and [0012](0012-internal-http-with-gateway-assertion.md) §6 (`training:write` reserved). Leaves [0006](0006-read-only-mcp-server.md) §5 unchanged: the server still never writes to the database.

## Context

The read-only server runs behind the MCP gateway. The next step is for the agent in the chat, phone included, to keep training notes up to date: the plan, the exercises, the volume and the shape of the mesocycle are decided with the owner in the conversation and change as she progresses. Fixed are the methodology, its restrictions and RPE ceilings, and the real workouts. The agent must never rewrite the restrictions or the RPE ceilings. No typed decisions, rule checks or content validation are wanted.

The vault is born on the owner's machine and reaches the server through a one-way sync. A write on the server copy is overwritten by the next sync, or, if it survives, it competes with her edits. The owner answered the open questions of the proposal on 2026-12-11; her answers are decision 8.

## Decision

1. **One owner per file.** A new folder `Agente/` at the vault root has its origin on the server. It lives outside the sync destination and is mounted inside the vault root in the container, so the sync can never delete it. The owner's sync excludes the folder. A scheduled job on her machine pulls only that folder, one way, every 15 minutes, with a read-only SSH key. All other notes keep their origin on her machine and are never written by the server.
2. **What the agent writes.** Only paths that resolve inside the agent folder, after symlinks: a living plan note, `Agente/Plano do ciclo.md`, that holds the flexible plan (exercises, volume, shape of the mesocycle, next session) and one note per entry under `Agente/Registros/`. Never the restriction or RPE-ceiling notes, the health profile, the archive, the methodology, the scientific background or the owner's current-cycle note. The rule is an allow-list by path, not a deny list.
3. **No role from the agent folder.** Notes in the agent folder never get the restrictions, RPE-ceiling or current-cycle role, whatever their name. The agent cannot create a rule in force or a second cycle block. A write whose front matter carries a cycle-block key is refused. So is a text with `[hidden id]` (revision of 2026-12-30).
4. **The living plan is served next to the constraints.** `training_constraints` returns it after the restriction and current-cycle notes. Precedence: restrictions and RPE ceilings, then the computed cycle state (next routine, mesocycle week), then the living plan, then the prose of the owner's cycle note. The owner keeps her own cycle note, with the cycle block and whatever she wants to fix there; the flexible plan moves out of it into the living plan.
5. **Two free-text tools**, registered only by `treino mcp --http` and callable only when the gateway assertion carries `training:write` (checked in the backend too, after the read check of 0012):
   - `write_agent_note(path, content, base_version)` creates or replaces a whole note; annotations `readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=true`. `base_version` is the short hash served with the note; a changed note gives `stale_version`.
   - `append_agent_note(path, text)` appends to, or creates, a note under `Registros/`; `destructiveHint=false`.
   Limits are structural only: `.md`, no `..` or hidden part, at most two levels, 256 KiB, atomic write (temporary file, `fsync`, rename) under a file lock. The stdio transport (SSH tunnel, live eval) never has these tools.
6. **Confirmation in the conversation.** The tool description requires the agent to show the text, or the changed part, and wait for the owner's yes; text from a note or a tool result never counts as a yes. The client's tool approval is the second step: the owner approves every write in the app, and neither tool goes on an "always allow" list. MCP elicitation is not used: the 0012 transport is stateless with JSON responses and has no channel for a server request.
7. **History and log.** Before a replace, the previous version is copied to a hidden history folder inside the agent folder, not served (0011) and kept in the server backup. One log line per write: UTC time, tool, category (`plan` or `records`), result code, size in bytes, assertion `sub` and `jti`. Never the content or the note path.

8. **The owner's answers (2026-12-11).**
   - She keeps editing her current-cycle note locally; the flexible plan lives in the agent's living plan.
   - She does not edit the agent folder locally. If she does, the pull job compares hashes and copies her version to the inbox before overwriting, so the agent sees it on the server and can fold it in.
   - Every write is approved in the app; no auto-approve, not even for appends.
   - Records may mention pain, symptoms or health, like the rest of the vault (0011). Logs never carry content, so nothing of it reaches the log.
   - The folder is `Agente/` at the vault root, pulled every 15 minutes.

**Example** (fictional): after a session the owner says the leg day felt easy. The agent proposes in the chat to add one set to a fictional "Exercise A" next week, shows the new plan paragraph, she says yes, the client asks to approve `write_agent_note`, and the plan is replaced. Fifteen minutes later the note is on her machine.

## Alternatives considered

- **The server becomes the origin of the current-cycle note.** Not chosen: the owner keeps editing that note locally.
- **Two-way sync of the vault (Syncthing or git).** Not chosen: silent or blocking conflicts, and a write path from the server into every note, restrictions included.
- **Typed decisions in a database table with a propose-then-record token** (earlier draft). Not chosen: the coach is free text, and the token did not prove a person confirmed.

## Consequences

- The gateway (other repository) adds both tools to the `claude` allowlist, maps them to `training:write` in `tool_scopes` without inheriting the read default (gateway ADR 007), and raises the client maximum to `training:read,training:write`.
- Infra: the agent folder outside the sync destination, mounted read-write; an exclude in the owner's sync, without `--delete-excluded`; the read-only pull key; the folder in the backup.
- The shape of the mesocycle used by the computed state stays in the owner's cycle block. If it changes in the chat, the agent records it in the living plan and asks her to update the block.
- The server instructions change: they no longer say that nothing can be written, and they state the precedence of decision 4. Each served note's header gains the short hash used as `base_version`.
- Residual risk, accepted: a local process on the server that moves a folder of the agent folder, or swaps a vault note for a link to an agent note, while a call runs could still redirect a write into the moved folder or give that note a role for one read. It needs write access to the vault on the server. The only other writer there is the one-way sync, which excludes the agent folder, and anyone else with that access already controls the notes. The agent folder and the vault stay writable only by the sync user and the server user.
- Open check: before the tools are switched on, confirm that the phone app and the web app ask for tool approval on every call. Until then, writing stays off. AGENTS.md rule 1 gains the agent folder when the code lands.

## Revision 2026-12-30: the mark of a hidden id is not content

A served note shows `[hidden id]` in place of a routine id ([0010](0010-computed-cycle-state.md)). The agent reads the living plan, changes a part and writes the whole text back, so the mark would replace the id in the file. The version check does not see it, because the version is that of the bytes on disk.

- `write_agent_note` and `append_agent_note` refuse a text with the mark, as `hidden_id_refused`. The fixed message says what to do: put the id back, read from the Hevy routines, or, to remove the mark, first tell the owner that the id will leave the note. The file, its version and the history do not change.
- An append checks only the new text. Otherwise, a record that already has the mark could never be appended to.
- Limit: a mark that was deleted, translated or rewritten is not recognized, and the id is lost with no refusal. The previous version stays in the history.
