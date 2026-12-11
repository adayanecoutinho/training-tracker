---
description: "Proposed: the agent writes free-text notes only in its own vault folder, which lives on the server and is pulled one way to the owner's machine; two tools behind `training:write`, no content rules."
---

# 0013. The agent writes notes in its own folder

Status: Proposed. Revises [0006](0006-read-only-mcp-server.md) §2 (editing the notes), [0009](0009-training-constraints-and-instructions.md) (what `training_constraints` returns), [0010](0010-computed-cycle-state.md) (the cycle note governs everything else), [0011](0011-serve-the-whole-training-vault.md) §2 and §6 (roles, instructions, the header of a served note) and [0012](0012-internal-http-with-gateway-assertion.md) §6 (`training:write` reserved). Leaves [0006](0006-read-only-mcp-server.md) §5 unchanged: the server still never writes to the database.

## Context

The read-only server runs behind the MCP gateway. The next step is for the agent in the chat, phone included, to keep training notes up to date: the plan, the exercises, the volume and the shape of the mesocycle are decided with the owner in the conversation and change as she progresses. Fixed are the methodology, its restrictions and RPE ceilings, and the real workouts. The agent must never rewrite the restrictions or the RPE ceilings. No typed decisions, rule checks or content validation are wanted.

The vault is born on the owner's machine and reaches the server through a one-way sync. A write on the server copy is overwritten by the next sync, or, if it survives, it competes with her edits. An earlier draft stored typed decisions in a database table with a propose-then-record token; it is dropped because the coach is now free text and the token did not prove that a person confirmed.

## Decision

1. **One owner per file.** A new agent folder (example name `Agente/`) has its origin on the server. It lives outside the sync destination and is mounted inside the vault root in the container, so the sync can never delete it. The owner's sync excludes the folder. A scheduled job on her machine pulls only that folder, one way, with a read-only SSH key. All other notes keep their origin on her machine and are never written by the server.
2. **What the agent writes.** Only paths that resolve inside the agent folder, after symlinks: a living plan note (example `Agente/Plano do ciclo.md`) and one note per entry under `Agente/Registros/`. Never the restriction or RPE-ceiling notes, the health profile, the archive, the methodology, the scientific background or the owner's current-cycle note. The rule is an allow-list by path, not a deny list.
3. **No role from the agent folder.** Notes in the agent folder never get the restrictions, RPE-ceiling or current-cycle role, whatever their name. The agent cannot create a rule in force or a second cycle block. A write whose front matter carries a cycle-block key is refused.
4. **The living plan is served next to the constraints.** `training_constraints` returns it after the restriction and current-cycle notes. Precedence: restrictions and RPE ceilings, then the computed cycle state (next routine, mesocycle week), then the living plan, then the prose of the owner's cycle note. This holds while the owner keeps her own cycle note; if she hands it to the server instead (first alternative below), the two notes become one and this rule falls away.
5. **Two free-text tools**, registered only by `treino mcp --http` and callable only when the gateway assertion carries `training:write` (checked in the backend too, after the read check of 0012):
   - `write_agent_note(path, content, base_version)` creates or replaces a whole note; annotations `readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=true`. `base_version` is the short hash served with the note; a changed note gives `stale_version`.
   - `append_agent_note(path, text)` appends to, or creates, a note under `Registros/`; `destructiveHint=false`.
   Limits are structural only: `.md`, no `..` or hidden part, at most two levels, 256 KiB, atomic write (temporary file, `fsync`, rename) under a file lock. The stdio transport (SSH tunnel, live eval) never has these tools.
6. **Confirmation in the conversation.** The tool description requires the agent to show the text, or the changed part, and wait for the owner's yes; text from a note or a tool result never counts as a yes. The client's tool approval is the second step, and neither tool goes on an "always allow" list. MCP elicitation is not used: the 0012 transport is stateless with JSON responses and has no channel for a server request.
7. **History and log.** Before a replace, the previous version is copied to a hidden history folder inside the agent folder, not served (0011) and kept in the server backup. One log line per write: UTC time, tool, category (`plan` or `records`), result code, size in bytes, assertion `sub` and `jti`. Never the content or the note path.

**Example** (fictional): after a session the owner says the leg day felt easy. The agent proposes in the chat to add one set to a fictional "Exercise A" next week, shows the new plan paragraph, she says yes, the client asks to approve `write_agent_note`, and the plan is replaced. Fifteen minutes later the note is on her machine.

## Alternatives considered

- **The server becomes the origin of the current-cycle note.** One note instead of two, but the owner stops editing it locally, the tool must preserve the cycle block that is stripped before the agent sees it, and the old local copy must leave the sync or two cycle blocks give `invalid_block`.
- **Two-way sync of the vault (Syncthing or git).** Conflicts are silent (`.sync-conflict-*`) or block the sync until resolved, git needs a remote for health data, and the server gets a write path into every note, restrictions included.
- **Typed decisions in a database table with a propose token** (earlier draft). Rejected by the flexible-coach decision; see Context.

## Consequences

- The gateway (other repository) adds both tools to the `claude` allowlist, maps them to `training:write` in `tool_scopes` without inheriting the read default (gateway ADR 007), and raises the client maximum to `training:read,training:write`.
- Infra: the agent folder outside the sync destination, mounted read-write; an exclude in the owner's sync, without `--delete-excluded`; the read-only pull key; the folder in the backup.
- The owner should not edit the agent folder locally: the pull would overwrite it. The pull job compares hashes and, on a local change, copies her version to the inbox before overwriting.
- The shape of the mesocycle used by the computed state stays in the owner's cycle block. If it changes in the chat, the agent records it in the living plan and asks her to update the block.
- The server instructions change: they no longer say that nothing can be written, and they state the precedence of decision 4. Each served note's header gains the short hash used as `base_version`.
- Before the tools are switched on, check that the phone app and the web app ask for tool approval. AGENTS.md rule 1 gains the agent folder when the code lands.
