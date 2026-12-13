---
description: Next technical steps for the public repository.
---

# Next steps

Steps 4 and 5 followed [ADR 0006](adr/0006-read-only-mcp-server.md), without a coach persona ([ADR 0007](adr/0007-no-coach-prompt.md)).

1. **Done (2026-12-05): one CLI.** `treino <subcommand>`; see [como-funciona](como-funciona.md).
2. **Done (2026-12-05): code in `src/treino_evolucao/`** with `pyproject.toml` and tests in `tests/`; the root scripts are thin wrappers until the schedules move to `treino job`.
3. **Done (2026-12-05): database tests in CI.** `tests/test_database.py` runs the fictional quick start against a Postgres service container.
4. **Done (2026-12-05): read-only MCP server over an SSH tunnel.** `treino mcp`, stdio only; tools over the four views with the `treino_mcp` role, methodology notes as allow-listed resources, no MCP prompt and no persona (ADR 0007). It has run in production behind the gateway since 2026-12-09 (step 5).
5. **Done (2026-12-10): MCP gateway.** The read-only training MCP is in production behind the [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway) since 2026-12-09, over OAuth, and was validated from the Claude web app and the mobile app on 2026-12-10. This server checks the signed caller identity and the `training:read` / `training:write` scopes ([ADR 0012](adr/0012-internal-http-with-gateway-assertion.md)). The gateway's auth database has a daily backup on the server.
6. **Code done (2026-12-11): write tools for notes.** [ADR 0013](adr/0013-agent-writes-notes-in-its-own-folder.md): `write_agent_note` and `append_agent_note`, only on `treino mcp --http` and only with `training:write`, write the living plan and the records in the `Agente/` folder. Still open, in [deploy-escrita-do-agente.md](deploy-escrita-do-agente.md): the mount and backup on the server, the pull job on the owner's machine, the gateway allowlist and scopes, and the check that the phone app and the web app ask for tool approval on every call. Writes stay off until then.
7. **Partial (2026-12-06): evaluate any chat with the MCP.** Offline harness and the live path are in `eval/` ([ADR 0008](adr/0008-live-eval-against-production.md)): Claude Code headless or the Anthropic API, reference numbers from the MCP server, relative dates, traces only outside git, scorecard with pass or fail. Live stays opt-in (`--live` and `TREINO_EVAL_ALLOW_LIVE=1`) and is not run in CI. Still missing: synthetic weeks for stalled progress, missed sessions, RPE above target as data weeks, and conflicting sources, each with an expected review. LLM-as-judge scoring is still open.
8. **Evolution dashboard.** First normalize dumbbell loads (total vs. per dumbbell), which today show false drops.
9. **Personal knowledge base as a second gateway backend.** Still open here. Gateway-side scope lists for a second backend are in [mcp-gateway PR 6](https://github.com/adayanecoutinho/mcp-gateway/pull/6) (merged).
10. **Accepted (2026-12-13): Hevy routine writes with confirmation.** [ADR 0014](adr/0014-agent-sends-approved-routines-to-hevy.md): preview, the owner's yes to the exact routine, then one routine per call behind `training:hevy:write`; no delete in the API, so a snapshot comes before every update. Code, migration and deploy ([deploy-escrita-no-hevy.md](deploy-escrita-no-hevy.md)) are still open.
