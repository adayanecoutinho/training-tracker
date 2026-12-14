---
description: "Deploy note for ADR 0014: what the gateway and the MCP service on the server need before the agent can send approved routines to Hevy."
---

# Deploy: the agent sends approved routines to Hevy (ADR 0014)

Handoff to Infra and to the gateway repository. The code is in `mcp_hevy.py` (see [como-funciona.md](como-funciona.md)); nothing below is automated here. Placeholders in `<angle brackets>` stand for real values, which never go into a repository.

**Writes to Hevy stay off until the end-to-end test of ADR 0014 passes.** Until then, the client maximum does not include the Hevy scopes.

## MCP service on the server

`treino mcp --http` runs as a service of the gateway's compose project, on the gateway's internal network and the database network. Today its environment has only `TREINO_MCP_DATABASE_URL` (the read-only `treino_mcp` role).

1. **Credential.** Add `TREINO_HEVY_WRITE_KEY` to the environment of the MCP service only, from the compose project's environment file on the server: outside git, mode 600. Its source of truth is the password manager. Never copy the sync's `HEVY_API_KEY` to this service, and never put either value in a repository, a log or a message.
2. **Snapshot folder on the host.** Create `<snapshot-host-dir>` on the host, outside the vault and outside the agent notes folder, owned by the container user (uid 10001), mode 700. Bind-mount it read-write at `<snapshot-dir>` in the MCP service and set `TREINO_HEVY_SNAPSHOT_DIR=<snapshot-dir>`: a bind mount, not a named volume, the same pattern as the agent notes folder ([deploy-escrita-do-agente.md](deploy-escrita-do-agente.md)). The server writes only snapshot files inside it, mode 600, and never creates the folder; without the variable or the mount, or with a link in its place, every `hevy_save_routine` answers `not_configured`.
3. **Agent routine folder in Hevy.** The owner creates the agent folder by hand in the app (the archive folder of decision C is not used yet: the move is still open in next-steps). Creates go only into the folder whose title is `TREINO_HEVY_FOLDER` (default `Agente`); with no folder of that title, or with two, a create answers `folder_missing`. The tool never creates a folder.
4. **Backup and retention.** Add `<snapshot-host-dir>` to the server backup, next to the agent notes folder. The backup has a size cap, so the tool keeps the last `TREINO_HEVY_SNAPSHOT_KEEP` snapshots per routine (default 10) and deletes the oldest ones of that routine after a `PUT` goes out; a snapshot written for a `PUT` that was refused before it changed anything is deleted at once. Set the variable only to change that number. A revert reaches only the snapshots kept.
5. **Migration.** Apply `20261213120000_exercise_hevy_template_view.sql`. It creates the view `v_exercise_hevy_template` (canonical name and Hevy template, from `exercise_hevy_templates` and `exercises.hevy_template_id`) and grants `treino_mcp` `SELECT` on those two columns only. The role still has no access to any table. Without the migration, `hevy_find_exercise_templates` falls back to the Hevy catalog.
6. **Image.** Deploy an image built from the commit that has `mcp_hevy.py`. At startup without `TREINO_HEVY_WRITE_KEY`, the log has `hevy_event code=not_configured` and the five tools are not registered.
7. **Order.** Start the MCP service with the credential before the gateway lists the Hevy tools. Then restart the gateway. A gateway that lists a tool its backend does not offer refuses to start.
8. **No timer.** Writes happen on demand only.

## Gateway (other repository)

1. **Scopes.** Declare `training:hevy:read` and `training:hevy:write` in `[backends.training].scopes`. The default `training:read` stays. A write scope needs its read scope, and only the `:write` suffix counts as write, so a name such as `training:hevy_write` would not work.
2. **Tools.** Add `hevy_list_routines`, `hevy_get_routine`, `hevy_find_exercise_templates`, `hevy_preview_routine` and `hevy_save_routine` to `[backends.training].tools`, after step 7 above.
3. **`tool_scopes`.** Map the four read tools to `training:hevy:read` and `hevy_save_routine` to `training:hevy:write`. They must not inherit the read default (gateway ADR 007).
4. **Allowlist.** Add the five public names, `training_hevy_*`, to the `claude` client.
5. **`set-scopes`.** Raise the client maximum with both Hevy scopes only after the end-to-end test. The connector then asks for consent again.
6. **No "always allow".** No Hevy tool goes on an auto-approve list.
7. **Timeout.** Keep 60 s. The tool finishes within its own 40 s budget.

## Check after deploy

- With `training:read` only, `tools/list` shows no Hevy tool. With `training:hevy:read`, it shows the four read tools, and with `training:hevy:write` also `hevy_save_routine`.
- A save without `training:hevy:write` gets JSON-RPC `-32602` (unknown tool) from the gateway, which hides the tool, and never reaches the backend. The backend's 403 `identity.insufficient_scope` is the second layer, defence in depth.
- The end-to-end test of ADR 0014 decision 9 passes with a fictional routine, and the owner then deletes that routine in the app.
- After more saves of one routine than `TREINO_HEVY_SNAPSHOT_KEEP`, the folder holds exactly that many snapshots of it.
- Each save writes exactly one line `hevy_write time=… tool=… action=… result=… routine_id=… proposal_hash=… sub=… jti=…`, not two. It has no title, exercise, load, repetition, note, snapshot id or response body.
