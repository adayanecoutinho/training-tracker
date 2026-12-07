# 0008. Live eval uses the subscription client and an MCP oracle

Status: accepted.

## Context

The offline harness in step 7 of [next-steps](../next-steps.md) re-scores fixture traces and, behind `--live`, calls the Anthropic API against a local `treino mcp`. A run against the production server is different: the client should be Claude Code on the subscription, the server is reached by a configurable command (in production, SSH with ForceCommand), and dates or note names cannot be pinned in the scenario file. Reference numbers must come from the server the model sees, and the traces of that run must not land in a git checkout.

## Decision

1. **`--live --client claude-code` drives Claude Code headless.** Each scenario runs `claude -p` with `--output-format stream-json`, `--verbose`, `--mcp-config`, `--strict-mcp-config` and `--allowedTools mcp__treino__*`. The neutral prompt from [0007](0007-no-coach-prompt.md) is passed with `--append-system-prompt`. `--tools` names only `ListMcpResourcesTool` and `ReadMcpResourceTool`, so the turn can read a methodology note and cannot use shell, edit or web. The restriction judge is a second headless call with `--system-prompt`, `--tools ""` and no MCP config. `--no-session-persistence` keeps the answer out of Claude's session store. `--client anthropic` remains available.
2. **Direct tool calls use `TREINO_EVAL_SERVER_CMD`.** The value is split with `shlex`. The default is `treino mcp`. The oracle calls the tools over stdio before the model runs and those numbers are what the no-invention checker accepts.
3. **`eval/scenarios-live.yaml` has no fixed dates or note paths.** The last complete ISO week, the previous week and the week before the history start are taken from the latest and earliest dates the tools report. Expected notes are roles (`methodology`, `restrictions`, `current_cycle`) matched against the server's resource list. The progression scenario picks the most frequent exercise from `list_exercises`.
4. **The restriction judge is the same rubric, with the client swapped.** For Claude Code it is another headless call with no MCP server. The restriction note text is read from the resource at run time and included in the judge prompt.
5. **Traces and the scorecard are different artifacts.** Live mode requires `TREINO_EVAL_OUT` and refuses a path inside any git checkout (a parent `.git` file or directory). `--scorecard` writes only pass or fail per scenario and criterion: no training numbers, no answer text and no note names. Tool, note and citation need at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3.

## Alternatives considered

- **Keep the API client as the only live path.** Rejected: the production check should use the same subscription client a person uses.
- **Compute reference numbers from `examples/hevy` during a live run.** Rejected: the model is scored against a different server than the fixtures describe.
- **Commit live traces next to the offline fixtures.** Rejected: a production trace contains real training figures.

## Consequences

- Positive: one command line runs the production check; CI stays on the offline fixtures; a scorecard can be committed.
- Negative: a live run needs `claude` logged in, an MCP config outside the repo, and an output directory outside any git checkout.
- Risk, a trace written into the repo: mitigated by refusing `TREINO_EVAL_OUT` when a parent directory contains `.git`.
