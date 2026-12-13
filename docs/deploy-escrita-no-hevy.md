---
description: "Deploy note for ADR 0014: what the gateway and the MCP service on the server need before the agent can send approved routines to Hevy."
---

# Deploy: the agent sends approved routines to Hevy (ADR 0014)

Handoff to Infra and to the gateway repository. The code comes in a later step; nothing below is automated here. Placeholders in `<angle brackets>` stand for real values, which never go into a repository.

**Writes to Hevy stay off until the end-to-end test of ADR 0014 passes.** Until then, the client maximum does not include the Hevy scopes.

## MCP service on the server

`treino mcp --http` runs as a service of the gateway's compose project, on the gateway's internal network and the database network. Today its environment has only `TREINO_MCP_DATABASE_URL` (the read-only `treino_mcp` role).

1. **Credential.** Add `TREINO_HEVY_WRITE_KEY` to the environment of the MCP service only, from the compose project's environment file on the server: outside git, mode 600. Its source of truth is the password manager. Never copy the sync's `HEVY_API_KEY` to this service, and never put either value in a repository, a log or a message.
2. **Snapshot volume.** Add a named volume for the snapshots, mounted at `<snapshot-dir>` in the container, writable only by the container user, folder mode 700. Add the volume to the server backup.
3. **Outbound HTTPS.** The service must reach `api.hevyapp.com`. If every network it joins is `internal`, give it a way out without publishing a port.
4. **Migration.** Apply the migration that grants `treino_mcp` `SELECT` on the template-mapping columns of `exercise_hevy_templates`.
5. **Order.** Start the MCP service with the credential before the gateway lists the Hevy tools. Then restart the gateway. A gateway that lists a tool its backend does not offer refuses to start.
6. **No timer.** Writes happen on demand only.

## Gateway (other repository)

1. **Scopes.** Declare `training:hevy:read` and `training:hevy:write` in `[backends.training].scopes`. The default `training:read` stays. A write scope needs its read scope, and only the `:write` suffix counts as write, so a name such as `training:hevy_write` would not work.
2. **Tools.** Add `hevy_list_routines`, `hevy_get_routine`, `hevy_find_exercise_templates`, `hevy_preview_routine` and `hevy_save_routine` to `[backends.training].tools`, after step 5 above.
3. **`tool_scopes`.** Map the four read tools to `training:hevy:read` and `hevy_save_routine` to `training:hevy:write`. They must not inherit the read default (gateway ADR 007).
4. **Allowlist.** Add the five public names, `training_hevy_*`, to the `claude` client.
5. **`set-scopes`.** Raise the client maximum with both Hevy scopes only after the end-to-end test. The connector then asks for consent again.
6. **No "always allow".** No Hevy tool goes on an auto-approve list.
7. **Timeout.** Keep 60 s. The tool finishes within its own 40 s budget.

## Check after deploy

- With `training:read` only, `tools/list` shows no Hevy tool. With `training:hevy:read`, it shows the four read tools, and with `training:hevy:write` also `hevy_save_routine`.
- A save without `training:hevy:write` answers 403 `identity.insufficient_scope`.
- The end-to-end test of ADR 0014 decision 9 passes with a fictional routine, and the owner then deletes that routine in the app.
- The log line of each save has no title, exercise, load, note, routine id or response body.
