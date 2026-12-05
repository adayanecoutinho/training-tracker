---
description: Next technical steps for the public repository.
---

# Next steps

The order after step 3 follows [ADR 0006](adr/0006-read-only-mcp-server.md), without a coach persona ([ADR 0007](adr/0007-no-coach-prompt.md)).

1. **Unify the scripts into one CLI.** One entry point, e.g. `treino dump | import-hevy | sync-hevy | import-obsidian | sync-strava | aliases generate|apply | verify | report | load-steps | job`, sharing argument parsing, logging and exit codes. `strava_auth.py` becomes a `setup strava` subcommand.
2. **Move the code into `src/`.** A `src/treino_evolucao/` package with a `pyproject.toml`, tests under `tests/`, and the current scripts kept as thin wrappers during the transition.
3. **Database tests in CI.** Run the fictional quick start (migrations, imports twice, `verify.py`) against a Postgres service container.
4. **Read-only MCP server over an SSH tunnel.** Tools over the four views with a read-only Postgres role and descriptions that say what each view shows, its units, its source and when it was updated; methodology rules and operational restrictions as resources. No MCP prompt and no persona (ADR 0007). No public port.
5. **MCP gateway.** In its own repository; the server checks the signed caller identity and the `training:read` / `training:write` scopes. Phone access starts here.
6. **Hevy routine writes with confirmation.** Propose, store, approve in the conversation, then send.
7. **Evaluate any chat with the MCP on synthetic weeks.** Build a small set of fictional weeks (progressing, stalled, missed sessions, RPE above target, conflicting sources) with the expected review for each, and check that a chat with only the server's tools and resources cites its sources, keeps the current rules, respects operational restrictions and stays within training topics.
8. **Evolution dashboard.** First normalize dumbbell loads (total vs. per dumbbell), which today show false drops.
