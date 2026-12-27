# Architecture Decision Records

Short records of the decisions behind the current design. Format: Context / Decision / Alternatives considered / Consequences.

| ADR | Decision |
|---|---|
| [0001](0001-postgres-with-views.md) | Postgres as the single store, with analytics in SQL views |
| [0002](0002-idempotent-incremental-sync.md) | Idempotent incremental sync with an event cursor |
| [0003](0003-canonical-exercise-aliases.md) | Canonical exercise names through a human-reviewed alias file |
| [0004](0004-guarded-coach-prompt.md) | The coach is a guarded prompt with read-only access |
| [0005](0005-scheduled-job-external-health-check.md) | Scheduled job monitored by an external health check |
| [0006](0006-read-only-mcp-server.md) | A read-only MCP server for training data and methodology (partly superseded by 0007; accepted) |
| [0007](0007-no-coach-prompt.md) | No prompt for a coach: the MCP serves context, not a persona (accepted) |
| [0008](0008-live-eval-against-production.md) | Live eval uses the subscription client, an MCP oracle, and a number-free scorecard (accepted; amendment 1 accepted 2026-12-21: the live eval goes through the gateway with a read-only OAuth client and `training_` tool names) |
| [0009](0009-training-constraints-and-instructions.md) | Operational restrictions and the current cycle are served as a read-only tool and embedded in server instructions (accepted) |
| [0010](0010-computed-cycle-state.md) | The next routine and the mesocycle week are computed from Hevy routine ids and a flat block in the current-cycle note (accepted) |
| [0011](0011-serve-the-whole-training-vault.md) | The MCP server serves every Markdown note of the training vault; only restrictions and RPE ceilings keep the read-before-prescribing rule (accepted) |
| [0012](0012-internal-http-with-gateway-assertion.md) | `treino mcp --http` serves stateless Streamable HTTP for the gateway only; every request needs the gateway's signed HMAC assertion (accepted) |
| [0013](0013-agent-writes-notes-in-its-own-folder.md) | The agent writes free-text notes only in its own vault folder, with origin on the server and pulled one way to the owner's machine, behind `training:write` (accepted) |
| [0014](0014-agent-sends-approved-routines-to-hevy.md) | The agent sends one routine to Hevy only after the owner's explicit yes to the exact routine shown in the chat; five tools behind `training:hevy:read` and `training:hevy:write`, no delete, a snapshot before every update (accepted) |
| [0015](0015-painel-de-evolucao.md) | The evolution dashboard is one static page rebuilt after each sync, reachable only on a tailnet with an ACL both ways; four phone-first screens (amendment 1: a consistency calendar on top; amendment 2: A + B headline from the cycle note, a weekly target per muscle from the weekly volume note and a desktop grid; amendment 3: the proposal for the next session from the living plan), a daily muscle view that keeps the weighting rule in one place, dumbbell exercises out of progression until normalized, and a read-only role of its own (accepted; amendments 1 to 3 accepted and in production 2026-12-18) |
| [0016](0016-documentation-site.md) | A documentation site with Starlight on GitHub Pages, from an explicit list of five pages; operation notes and Portuguese documents stay on GitHub only (accepted) |
| [0017](0017-limited-role-for-the-syncs.md) | The syncs and the weekly report use a limited role, `treino_sync`, instead of the admin one: listed grants only, no change to canonical names, `DELETE` only on sets; the backup stays the protection against data loss (accepted; in production since 2026-12-26) |
