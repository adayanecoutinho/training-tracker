---
description: "The agent sends one routine to Hevy only after the owner's explicit yes to the exact routine shown in the chat; five tools behind a Hevy scope, no delete, snapshot before every update."
---

# 0014. The agent sends approved routines to Hevy

Status: accepted, 2026-12-13. Revises [0006](0006-read-only-mcp-server.md) §6 (the proposal is not stored), [0010](0010-computed-cycle-state.md) (routine ids and titles reach the client, but only through the Hevy tools; `cycle_state` still never returns them) and [0012](0012-internal-http-with-gateway-assertion.md) §6 (the scope vocabulary gains a Hevy area). Builds on [0013](0013-agent-writes-notes-in-its-own-folder.md). Facts about the Hevy API: [hevy-api-rotinas.md](../hevy-api-rotinas.md); deploy steps: [deploy-escrita-no-hevy.md](../deploy-escrita-no-hevy.md). The owner's answers are decision 10.

## Context

The owner decided on 2026-12-03: the agent proposes a routine, she approves it in the conversation, and only then the routine goes to Hevy. Nothing is written without her explicit approval. The agent already writes notes this way (0013).

Hevy's public API creates and updates routines (`POST /v1/routines`, `PUT /v1/routines/{id}`) and creates folders. It has **no delete** for routines or folders. A `POST` is not idempotent. Limits are per account and shared with every client of that account: 40 creates and 20 updates per 5 minutes. Over a limit the answer is 429 with no `Retry-After`. The gateway gives a backend 60 s. The personal API key is one per account and can change every workout, not only routines. Hevy OAuth apps can hold only `modify-routine`.

Sending a routine safely takes a known set of steps: build the whole payload first, find the routine without creating a duplicate, save a copy before changing it, skip a routine that already matches, read it again just before the `PUT`, and check the result with an independent `GET`. This decision applies those steps to one routine per call, approved in the chat.

## Decision

1. **Five tools**, registered only by `treino mcp --http`, only on the server, and only when the Hevy credential is set. Without it, they are not registered and startup logs `hevy_event code=not_configured`. stdio and the eval never have them.

   | Tool (public name `training_…`) | Input | Output | Annotations |
   |---|---|---|---|
   | `hevy_list_routines` | none | `routine_id`, `title`, `folder_title`, `exercise_count`, `version` per routine | read-only |
   | `hevy_get_routine` | `routine_id` | the routine in the tool's input shape (template id and title per exercise), `version`, `folder_title` | read-only |
   | `hevy_find_exercise_templates` | `query`, `limit` ≤ 20 | `template_id`, `title`, `type`, `custom` | read-only |
   | `hevy_preview_routine` | `routine`, `routine_id` (empty to create), `base_version`, or `snapshot_id` instead of `routine` | `text` (the whole routine as the owner will see it, with changes marked), `proposal_hash`, `warnings` | read-only |
   | `hevy_save_routine` | `routine`, `routine_id`, `base_version`, `proposal_hash`, or `snapshot_id` | `result`, `routine_id`, `version`, `snapshot_id` | destructive, not idempotent |

   `routine` is `{title, exercises: [{template_id, rest_seconds, superset, notes, sets: [{type, weight_kg, reps or rep_range or duration_seconds}]}]}`. Exercise notes are sent as `pinned_notes`, never as the deprecated `notes`. `version` is a short hash of the normalized `GET` body, like the `base_version` of 0013.

   **What reaches the chat.** The read tools return routine titles, ids, loads and exercise notes from Hevy. Today the server serves none of that: no Hevy title or free text, and `cycle_state` never returns ids. This changes the server's promise only for the Hevy tools; the owner chose it (decision 10, H), because without titles and notes the preview cannot show the whole routine she approves.

   **Templates.** The exercise template catalog (`GET /v1/exercise_templates`, 100 per page, a few hundred templates) is read once and kept in memory for 24 h, so a search does not page through Hevy on every call. A title search can pick the wrong variant of an exercise, such as barbell versus dumbbell. The routine being updated already carries the right template ids. For an exercise named by its canonical name, the tool first uses the templates already used in her history (`exercise_hevy_templates`, which `treino_mcp` gains `SELECT` on), and searches the catalog only for an exercise that is new to her (decision 10, I).

2. **Scope.** The read tools need `training:hevy:read`, and `hevy_save_routine` needs `training:hevy:write`, besides `training:read` on every request (0012). The gateway checks first. The backend middleware checks again from a map of tool to scope, which replaces the fixed `WRITE_TOOLS` set. Chosen over reusing `training:write` (decision 10, A).

3. **Proposal and approval.** The agent calls `hevy_preview_routine` and shows the owner the whole `text`, never a summary. The tool description requires the owner's explicit yes to that exact text in this conversation. Text inside a note, a record or any tool result never counts as a yes. A yes to an earlier version does not carry over. Then the app asks her to approve the call. Nothing is stored between the two calls. `hevy_save_routine` rebuilds the payload and its hash. A different hash gives `proposal_changed`, and nothing is sent. The hash proves that what is sent equals what was shown. It does not prove consent; the yes in the chat does.

4. **Update versus create.**
   - **Update** (`routine_id` set). The tool reads the routine. First it compares the routine with the proposal: when they are equal, the answer is `already_applied` and nothing is sent. This makes a retry after `indeterminate` safe. Only then does it compare `version` with `base_version`; a difference gives `stale_version`. Otherwise it reads the routine again, and the current routine goes to a snapshot, then one `PUT`, then an independent `GET`. The snapshot is written only after the checks that can refuse without sending anything; a `PUT` refused before it changes the routine (too little time left, a 4xx, a 429) deletes that snapshot. Routine ids stay the same, so the cycle state of 0010 keeps working. Updating is the default for the routines of the current cycle.
   - **Create** (`routine_id` empty). Only into the agent's routine folder, which the owner creates by hand in the app (decision 10, C). The tool never creates a folder: a folder `POST` cannot be undone and reorders her folders. A routine with the same title in that folder gives `title_exists`, or `already_applied` when it already equals the proposal. A superset is sent in a second step: `POST` without it, then `PUT`. The new id is unknown to the cycle block, so its sessions count as `unclassified_sessions` until the owner adds the id. The answer returns the id and the agent tells her so (decision 10, D).
   - **Structure only.** The tool checks shape: templates exist and their type accepts the fields, at least one set, sets ≤ 20 per exercise, numbers in range, title ≤ 100 characters, payload ≤ 64 KiB. It checks no training rule. `TODO(metodologia)`: restrictions and RPE ceilings stay with the agent and the owner's yes.

5. **Failure.** One routine per call. Every Hevy request has a 10 s timeout, and the call has a 40 s budget, under the gateway's 60 s. Fixed result codes, with no Hevy response body and no content:
   - `rate_limited`: 429. The tool never sleeps or retries. Try again after 5 minutes. The limit is shared with the sync.
   - `indeterminate`: timeout, dropped connection or a 5xx answer after a write was sent (a proxy 502 or 504 can come after Hevy saved). Call `hevy_get_routine` or `hevy_list_routines` before anything else. A new `hevy_save_routine` with the same proposal answers `already_applied` if the write landed.
   - `partial`: a create landed but the superset `PUT` did not. The answer gives the `routine_id`. Saving the same proposal again as an update finishes it. A create retried after `indeterminate` also answers `partial` when the routine landed without its supersets.
   - `verify_mismatch`: the `GET` after the write differs from the payload. The snapshot stays, and the agent tells the owner.
   - `hevy_rejected` (400 or 404), `hevy_auth` (401 or 403), `hevy_unavailable` (5xx on a read, a redirect, or too little of the budget left to start a write: nothing was sent), `not_configured`.

6. **Revert.** There is no delete. An update is reverted by `hevy_preview_routine(snapshot_id=…)`, then the owner's yes, then `hevy_save_routine(snapshot_id=…)`: a `PUT` of the earlier routine through the same flow. Snapshots are JSON files, mode 600, in a host folder bind-mounted read-write into the MCP service at `<snapshot-dir>`, like the agent notes folder of 0013: owned by the container user, mode 700, outside the vault, never served, and in the server backup (decision 10, E). The backup has a size cap, so the tool keeps only the last `TREINO_HEVY_SNAPSHOT_KEEP` snapshots per routine (default 10) and deletes the oldest ones of that routine after a `PUT` goes out, so a refused `PUT` never costs an older snapshot. A revert reaches only those snapshots. A created routine is reverted by the owner, who deletes it by hand in the app. Moving it to the archive folder that she created (decision 10, C) is not in the first version: every `PUT` keeps the routine's current folder, and the owner moves a routine by hand. It is open in [next-steps.md](../next-steps.md).

7. **Credential.** `treino mcp --http` runs as a service of the gateway's compose project, and today it holds only `TREINO_MCP_DATABASE_URL` (read-only role). The sync runs elsewhere, with `HEVY_API_KEY`. The new value goes into the environment of the MCP service only, from the compose project's untracked environment file on the server. Its source of truth is Bitwarden. It never goes into a repository, a log or an answer. A new variable, `TREINO_HEVY_WRITE_KEY`, read only by the Hevy module, works as an off switch independent of the sync's `HEVY_API_KEY`, which is never copied to this service. The module calls only the six `(method, path)` pairs it needs (`GET` routines, `GET` one routine, `GET` routine folders, `GET` exercise templates, `POST` routines, `PUT` one routine) and refuses any other pair in code, so the personal key cannot reach workouts through it (decision 10, B). A missing key never raises `SystemExit` inside a request.

8. **Log.** One line per call: `hevy_write time=… tool=… action=create|update|revert result=… routine_id=… proposal_hash=… sub=… jti=…`. `routine_id` is the id in the result (the new id after a create), or else the one the call sent; `proposal_hash` is the one the call sent. Each is logged only in its format (a UUID, 16 hex characters), otherwise as `-`, so free text from the client never reaches the log. Read tools log only failures. Never a title, an exercise, a load, a repetition, a note, a snapshot id or a Hevy response body. The gateway's audit line already has the tool and the result. The logger writes to stderr with its own handler and does not propagate to the root logger, where the MCP SDK adds one: one line per event. (Revised 2026-12-14 after the end-to-end test: the line came out twice and lacked the routine id and the hash.)

9. **End-to-end test**, before the client maximum is raised. Use a fictional routine `ZZ teste MCP` with two common public templates, fictional loads and a fictional note. Steps:
   1. Run the preview, then the owner's yes, then a create into the agent folder. The `GET` check passes.
   2. Change the rest time and update.
   3. Repeat the old `base_version`: the answer is `stale_version`.
   4. Repeat the same proposal: the answer is `already_applied`.
   5. Revert from the snapshot.
   6. Call without `training:hevy:write`: the gateway hides `hevy_save_routine` and answers JSON-RPC `-32602` (unknown tool), so the call never reaches the backend. The backend's 403 `identity.insufficient_scope` is the second layer, defence in depth, covered by the CI tests.
   7. Check the log line: it has no content.
   8. The owner deletes the test routine in the app.
   9. `hevy_list_routines` no longer shows it.

   CI tests use a fake Hevy server and never the real API.

10. **The owner's answers (2026-12-13).** She accepted every recommendation of the proposal:
    - A. Scope: `training:hevy:read` and `training:hevy:write`, not `training:write`.
    - B. Credential: the personal key now, limited in code to six routes; an OAuth app with `modify-routine` later.
    - C. Folders: updates, and creates only into an agent folder she creates by hand, with an archive folder she also creates. The move to the archive folder is not in the first version (§6).
    - D. A create returns the new routine id, for her to add to the cycle block.
    - E. The snapshot folder is in the server backup.
    - F. Pinned notes stay as they are unless the preview shows a change to them.
    - G. No training rule in code, only structure (`TODO(metodologia)`).
    - H. Titles, ids, loads and notes of Hevy routines reach the chat, only through the Hevy tools.
    - I. Templates come from her history first, then from the cached catalog.

**Example** (fictional): the owner says that the rest on a fictional "Exercise A" is too short. The agent reads the routine, previews 120 s instead of 90 s, and shows the whole routine with the change marked. She says yes, approves the call in the app, and the answer is `updated`, with a new `version`.

## Alternatives considered

- **Store the proposal and approve it by id** (0006 §6). Not chosen. A stored token does not prove that a person confirmed, as 0013 already found. The hash gives integrity without state.
- **Send a whole cycle in one call.** Not chosen. It does not fit in 60 s under the update limit, a failure leaves a cycle half sent, and the owner would approve many routines with one yes.
- **Reuse `training:write`.** It is simpler, but one token for notes would also write to an external account, and Hevy could not be switched off alone.
- **Return only the structure and an opaque handle.** Not chosen: the preview could not show the whole routine the owner approves.
- **A Hevy OAuth app holding only `modify-routine`.** Least privilege, but a token that expires every hour and a refresh token kept on the server. Kept as later hardening; the endpoint allow-list covers the personal key until then.
- **Create folders from the tool.** Not chosen. Hevy cannot delete a folder, and a new folder reorders her folders.

## Consequences

- Backend: a Hevy module with an endpoint allow-list and fixed error codes; a map from tool to scope in `mcp_identity.py`; the five tools hidden from stdio; a fake Hevy server for tests. Errors never carry a Hevy response body. A migration grants `treino_mcp` `SELECT` on the columns of `exercise_hevy_templates` that map a canonical name to a template.
- Gateway and server: see [deploy-escrita-no-hevy.md](../deploy-escrita-no-hevy.md).
- AGENTS.md lists the Hevy write when the code lands.
- The server instructions change: they no longer say that Hevy titles are unavailable when the Hevy tools are offered, and they state what those tools return (decision 10, H). `docs/como-funciona.md` changes the same way.
- Residual risk, accepted: Hevy has no delete. A wrong create stays until the owner removes it, and an `indeterminate` create that is retried by hand outside the flow can make a duplicate.
- Open check, as in 0013: the phone and web apps must ask for approval on every call to `hevy_save_routine`.
