---
description: "Deploy note for ADR 0013: what the server, the owner's machine and the gateway need before the agent's write tools go live."
---

# Deploy: the agent writes in its own folder (ADR 0013)

Handoff to Infra and to the gateway repository. The code is in this repository; nothing below is automated here. Placeholders in `<angle brackets>` stand for real values, which never go into a repository.

**Writes stay off until the open check passes:** the Claude phone app and the web app must ask for tool approval on every call to `write_agent_note` and `append_agent_note`. Until then, keep the client scope at `training:read` (last section).

## Server (the container that runs `treino mcp --http`)

0. **Linux, one server process.** Write mode needs `O_NOFOLLOW`, `dir_fd` operations and `flock`, and assumes one server process (one uvicorn worker, as `treino mcp --http` runs). On any other platform the write tools are not registered and the start logs `agent_note_event code=agent_notes_unsupported_platform`. Windows is not supported for writes; it is refused instead of hardened.

1. **Agent folder outside the sync destination.** Create `<agent-dir>` on the host, outside the folder the vault sync writes to, owned by the container user.
2. **Bind mount, read-write, inside the vault root.** Mount `<agent-dir>` at `<vault-root>/Agente` in the container. It must be a bind mount, not a symlink: the note walk does not follow linked folders, and the write tools refuse a linked agent folder (`not_configured`). If the folder name is not `Agente`, set `TREINO_AGENT_DIR=<name>` (one folder name at the vault root, never starting with a dot).
3. **Nothing else becomes writable.** The vault mount stays read-only; only the agent folder is read-write. On the host, the vault and the agent folder are writable only by the sync user and the server (container) user: the write path assumes no other local process moves folders or swaps notes for links while a call runs (residual risk in ADR 0013).
4. **The server never creates the folder.** Without the mount, every write answers `not_configured`. The server creates only `Registros/` and the hidden `.historico/` (previous versions and the lock file) inside it.
5. **Backup.** Add `<agent-dir>` to the server backup, `.historico/` included. The history is not served and exists only there and on the owner's machine.
6. **Logs.** One line per write on stderr: `agent_note_write time=… tool=… category=plan|records result=… bytes=… sub=… jti=…`, plus `agent_note_event code=…` for `catalog_refresh_failed`, `dir_sync_failed` and the unsupported platform. No content and no note path. Keep the container log rotation as it is.
7. **No append receipt.** A retried `append_agent_note` after an indeterminate error (timeout, dropped connection) may add the text twice; the owner can fix the record by hand.

## Owner's machine

1. **Sync exclude.** The vault sync to the server excludes `Agente/`. Use `--exclude` only, never `--delete-excluded`, or the sync deletes the agent folder on the server.
2. **Read-only pull key.** A dedicated SSH key, restricted in `authorized_keys` on the server to a read-only `rsync --server --sender` of `<agent-dir>`, with no shell, port forwarding or pty.
3. **Pull job, every 15 minutes, one way.** Copy the server's `<agent-dir>` into the local `Agente/` folder. Skip `.historico/` if the owner prefers; the server backup keeps it.
4. **Local edits.** The owner does not edit `Agente/` locally. If a local file changed since the last pull (compare a hash saved by the job), copy that local version to the vault inbox before overwriting it, so the agent sees it on the server and can fold it in.

The pull job lives on the owner's machine, not in this repository (ADR 0013 decision 1).

## Gateway (other repository)

1. **Allowlist.** Add the two public names, `training_write_agent_note` and `training_append_agent_note` (backend prefix plus the tool name), to the `claude` client allowlist.
2. **`tool_scopes`.** Map both tools to `training:write`, without inheriting the `training:read` default (gateway ADR 007). The backend also needs `training:read` on every request, so the assertion for a write carries both.
3. **`set-scopes`.** Raise the client maximum to `training:read,training:write`, and only after the open check above passes.
4. **No "always allow".** Neither tool goes on an auto-approve list; the owner approves each write in the app.

## Check after deploy

- `tools/list` with only `training:read` shows the seven read tools; with both scopes it also shows the two write tools.
- A write without `training:write` answers 403 `identity.insufficient_scope`.
- The assertion of a write call carries both `training:read` and `training:write`; with only `training:write` the backend answers 403 to every write.
- A test write of a fictional record lands in `<agent-dir>/Registros/`, appears on the owner's machine within 15 minutes, and the log line has no content or path.
