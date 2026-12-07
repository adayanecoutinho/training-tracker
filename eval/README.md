---
description: How to score a chat connected to the training MCP, offline or live.
---

# Eval

Offline scoring re-checks fixture traces and does not call a model. Live scoring asks Claude Code, or the Anthropic API, and takes reference numbers from the MCP server ([ADR 0008](../docs/adr/0008-live-eval-against-production.md)).

| File | When to open |
|---|---|
| [scenarios.yaml](scenarios.yaml) | the offline cases and their fixed fictional weeks |
| [scenarios-live.yaml](scenarios-live.yaml) | the twelve production questions, with dates and notes resolved at run time |

## Offline

```bash
pip install -e ".[mcp,eval]"
python -m eval
```

That re-scores `eval/fixtures/traces/pass_*.json`. It is what CI runs.

## Live

Do not point this at a real server from CI. Traces go outside any git checkout. The scorecard is the only file that can be committed.

```bash
export TREINO_EVAL_ALLOW_LIVE=1
export TREINO_EVAL_OUT=/path/outside/any/git/checkout
export TREINO_EVAL_MCP_CONFIG=/path/outside/any/git/checkout/mcp.json
export TREINO_EVAL_SERVER_CMD='ssh treino-mcp@host'
python -m eval --live --client claude-code --repetitions 3 --scorecard scorecard.md
```

`mcp.json` names the server `treino`, so tools are `mcp__treino__*`:

```json
{"mcpServers": {"treino": {"command": "ssh", "args": ["treino-mcp@host"]}}}
```

`TREINO_EVAL_SERVER_CMD` is the command the oracle uses for direct tool calls. The default is `treino mcp`. `--client anthropic` still needs `ANTHROPIC_API_KEY` and does not read `TREINO_EVAL_MCP_CONFIG`.

Tool, note and citation pass on at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3.
