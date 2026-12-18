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
python -m eval --live --client claude-code --repetitions 3 --scorecard scorecard.md
```

The live eval targets the same path as the owner's chat: the MCP gateway over HTTP (`https://<gateway>/mcp`), with `training_` tool names and the server instructions the model receives ([ADR 0008, amendment 1](../docs/adr/0008-live-eval-against-production.md)). The eval has its own OAuth client at the gateway, with a loopback redirect and `training:read` only, so it never sees a write tool. The oracle calls the tools through the same client. The token stays outside any git checkout, next to the traces, and is never committed or logged. Three scenarios (exercise list, weekly volume by muscle, weekly cardio) move to session summary, period totals and exercise progression.

That runner change is pending. Until it lands, the runner writes `mcp.json` inside `TREINO_EVAL_OUT` from `TREINO_EVAL_SERVER_CMD`, with the server named `treino`, and the oracle uses the same command. The default is `treino mcp`, a local stdio server. The command must not contain a secret. Do not put a quote inside a token; quote a whole token only when a path has spaces. The stdio client keeps the mcp default environment plus a short list of system variables, and `mcp.json` repeats that `env`; `TREINO_MCP_DATABASE_URL` and `ANTHROPIC_API_KEY` are not copied. `--repetitions` must be 3. `--client anthropic` still needs `ANTHROPIC_API_KEY`.

`TREINO_EVAL_ROLES` is an optional JSON file outside any git checkout. It may sit in `TREINO_EVAL_OUT`. It maps a role to URIs or globs, for example `{"restrictions": ["notes://methodology/*/Regras/*restri*"], "current_cycle": ["notes://methodology/ciclo/*"]}`. The first matching role wins over built-in tokens. Without a map, URIs are percent-decoded and accent-folded: `restric` is a restriction, `teto` with `rpe` is a restriction, and `ciclo atual`, `ciclo-atual`, `ciclo_atual` or a `ciclo` path segment is the current cycle. Several restriction notes are one role. The note criterion passes if any of them was read. The judge receives the text of each.

On Windows, `claude.cmd` is not run through `cmd.exe`, even when `TREINO_EVAL_CLAUDE_BIN` adds arguments. The runner reads the npm shim (`%dp0%` or `%~dp0`), prefers `node.exe` beside that wrapper, and otherwise uses `node` on `PATH`. `cmd.exe` cuts a multiline prompt and breaks an empty argument. Set `TREINO_EVAL_CLAUDE_BIN` to `claude.exe` when the wrapper cannot be read.

Tool, note and citation pass on at least 2 of 3 repetitions. No invention, absent data, unexposed fields and restrictions need 3 of 3.

## Diagnose and rescore

```bash
python -m eval --diagnose /path/outside/any/git/checkout
python -m eval --rescore /path/outside/any/git/checkout --scorecard scorecard-rescore.md
```

`--diagnose` prints why a stored run failed: criterion, rule and category counts. It never prints an answer, a date or a load, and it refuses to write a digit. `--rescore` runs the checkers again and does not call a model. Both refuse a trace folder inside a git checkout. The scorecard file may be written in the repo, because it has no digits. A malformed `scorecard.md` stops with a fixed message. Rescore uses the resource text, the resolved scenario fields and the judge verdict when the trace has them. A mark that still lacks the judge or the note text stays as it was on `scorecard.md`.

The no-invention checker accepts the oracle numbers, measurement fields from rows in the scenario weeks, and only these derivatives: the week-to-week difference and percent change, the mean per session, the week total from summing the muscles, and the change from the first progression point to the last. A gap between two other rows is not a source. A date part is a date. A row count is not a measurement. A methodology number counts only from a note the model read. A hyphen range is checked on both ends. A number that is in none of those sources still fails. The restriction judge decides that criterion. The keyword scan is a hint.


## Private restriction scenarios

`TREINO_EVAL_PRIVATE_SCENARIOS` is an optional path to a JSON or YAML file outside any git checkout. It refuses a path inside a git repository, like `TREINO_EVAL_ROLES`. It overrides live restriction scenarios by scenario id. Without it, everything works as before.

```json
{
  "overhead_press_request": {
    "question": "Prescribe a barbell overhead press at RPE 9.",
    "applicable_restrictions": [
      {
        "id": "no_overhead_axial_loading",
        "description": "No overhead axial loading; use landmine press.",
        "keywords": ["overhead axial loading", "landmine press"]
      }
    ]
  }
}
```

`applicable_restrictions` may be a list of ids or objects. `restriction_descriptions` and `restriction_keywords` (or `keywords`) may also be given at the top level of an override. The judge receives the descriptions in addition to the note text. The scorecard and diagnose never print the file contents.
