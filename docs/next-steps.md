---
description: Next technical steps for the public repository.
---

# Next steps

## Foundation (done)

Steps 4 and 5 followed [ADR 0006](adr/0006-read-only-mcp-server.md), without a coach persona ([ADR 0007](adr/0007-no-coach-prompt.md)).

1. **Done (2026-12-05): one CLI.** `treino <subcommand>`; see [como-funciona](como-funciona.md).
2. **Done (2026-12-05): code in `src/treino_evolucao/`** with `pyproject.toml` and tests in `tests/`; the root scripts are thin wrappers until the schedules move to `treino job`.
3. **Done (2026-12-05): database tests in CI.** `tests/test_database.py` runs the fictional quick start against a Postgres service container.
4. **Done (2026-12-05): read-only MCP server.** `treino mcp`, stdio only at first; tools over the four views with the `treino_mcp` role, methodology notes as allow-listed resources, no MCP prompt and no persona (ADR 0007). It has run in production behind the gateway since 2026-12-09 (step 5); the first SSH path is no longer deployed.
5. **Done (2026-12-10): MCP gateway.** The read-only training MCP is in production behind the [mcp-gateway](https://github.com/adayanecoutinho/mcp-gateway) since 2026-12-09, over OAuth, and was validated from the Claude web app and the mobile app on 2026-12-10. This server checks the signed caller identity and the `training:read` / `training:write` scopes ([ADR 0012](adr/0012-internal-http-with-gateway-assertion.md)). The gateway's auth database has a daily backup on the server.

## After the MVP, in order

1. **Done: write tools for notes.** [ADR 0013](adr/0013-agent-writes-notes-in-its-own-folder.md): `write_agent_note` and `append_agent_note`, only on `treino mcp --http` and only with `training:write`, write the living plan and the records in the `Agente/` folder. The deploy steps are in [deploy-escrita-do-agente.md](deploy-escrita-do-agente.md).
2. **Done: personal knowledge base as a second gateway backend.** The gateway serves it next to this server; gateway-side scope lists for a second backend came in [mcp-gateway PR 6](https://github.com/adayanecoutinho/mcp-gateway/pull/6).
3. **Done (2026-12-14): Hevy routine writes with confirmation.** [ADR 0014](adr/0014-agent-sends-approved-routines-to-hevy.md): preview, the owner's yes to the exact routine, then one routine per call behind `training:hevy:write`; no delete in the API, so a snapshot comes before every update. Deployed ([deploy-escrita-no-hevy.md](deploy-escrita-no-hevy.md)), and the end-to-end test of decision 9 ran on 2026-12-14; its findings (a doubled log line, no routine id or hash in the line, an orphan snapshot) were fixed the same day. Still open: moving a created routine to the owner's archive folder (ADR 0014 §6, decision C); until then every update keeps the routine's folder and the owner moves a routine by hand.
4. **Done (2026-12-18): evolution dashboard.** [ADR 0015](adr/0015-painel-de-evolucao.md) and its amendments 1 to 3: a static page on a tailnet, rebuilt after each sync. The views, the `treino_painel` role, the `period_totals` MCP tool, `treino painel` and `treino job painel` are in, and the page is deployed ([deploy-painel.md](deploy-painel.md)); the redesigned evolution screen was published on 2026-12-17 and 2026-12-18. The progression screen starts with machine and barbell exercises; dumbbell exercises return after their loads are normalized (total vs. per dumbbell), which today show false drops.
5. **Coach eval (LLM-as-judge), last because it keeps evolving.** The offline harness and the live path are in `eval/` ([ADR 0008](adr/0008-live-eval-against-production.md)): Claude Code headless or the Anthropic API, reference numbers from the MCP server, relative dates, traces only outside git, scorecard with pass or fail. Amendment 1 of ADR 0008 (accepted, in the runner) moves the live path to the gateway, the same path as the owner's chat: a read-only OAuth client (`python -m eval login`), `training_` tool names, the oracle through the same client, and the three scenarios that used tools only the old server had moved to session summary, period totals and exercise progression. Live stays opt-in (`--live` and `TREINO_EVAL_ALLOW_LIVE=1`) and is not run in CI. Still missing: synthetic weeks for stalled progress, missed sessions, RPE above target as data weeks, and conflicting sources, each with an expected review, and LLM-as-judge scoring beyond the restriction judge.
