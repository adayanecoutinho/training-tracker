# 0006. A read-only MCP server for training data and methodology

Status: accepted, partly superseded by [0007](0007-no-coach-prompt.md): decision 4 (serving a coach prompt over MCP) and the "one coach prompt" consequence no longer apply; that part was replaced by context-only tools and resources. Supersedes part of [0004](0004-guarded-coach-prompt.md).

## Context

Questions such as "what did I do in the last 30 days?" or "how did exercise X progress?" need the SQL views, but today they only reach an assistant through the weekly report. The coach prompt is pasted by hand into an external bot, so the copy in the repository and the copy in use drift apart. The methodology notes live in a Markdown folder synced from another machine. Writing routines back to Hevy and reaching the data from a phone are wanted later, without exposing a public port or doing OAuth twice.

## Decision

1. **One MCP server in this repository, read-only.** Its tools query `v_session_summary`, `v_weekly_volume_by_muscle`, `v_exercise_progression` and `v_weekly_cardio` with a Postgres role that has only `SELECT` on those views.
2. **Methodology as MCP resources.** Rules, operational restrictions and the current cycle are read from a Markdown notes folder mounted into the server. They stay out of the database and out of the code. Editing is left to a future ADR: the notes arrive by sync from another machine, so a write on the server would be overwritten.
3. **Health data stays out of the general rules (proposed).** The coach receives only operational restrictions (what to avoid or adapt), never a diagnosis. A health profile, if one exists, is a separate tool, off by default and enabled only with explicit consent.
4. **[Superseded by 0007]** **The coach prompt is an MCP prompt.** It stays in the repository and the server exposes it, so there is one source. The external bot and its weekly routine are discontinued. What 0004 fixed still holds: the prompt is versioned, it cites a note for every rule and a report or view for every number, it does not diagnose, and it never changes a rule on its own.
5. **Sync and report jobs are unchanged** (0002, 0005). The server never writes to the database.
6. **Hevy routine writes come later.** The coach proposes, the proposal is stored, the owner approves it in the conversation, and only then the routine is sent. This needs the `training:write` scope.
7. **Ready for an MCP gateway.** No public port: internal network or an SSH tunnel at first. The caller identity arrives signed by the gateway; the server checks the signature and the scopes (`training:read`, `training:write`) and does not trust a caller for being on the internal network. The format belongs to the gateway ADR. No content, search term or token is logged. Phone access waits for the gateway, so OAuth is done once.
8. **Order.** Read-only server over a tunnel, then the gateway, then Hevy writes with confirmation, then an evolution dashboard. The dashboard first needs dumbbell loads normalized: the history mixes total and per-dumbbell weight, which shows false drops.

## Alternatives considered

- **Tools inside the Personal Brain server.** Rejected: its source of truth is a repository of files, while training data changes every day in a database.
- **Methodology in the Personal Brain.** Rejected to keep everything about training behind one server.
- **Keep the coach in the external bot.** Rejected: the pasted prompt drifts from the versioned one.

## Consequences

- Positive: questions are answered from the same views as the report (0001); the read-only role limits the damage of a bug; the gateway gets a real second backend. (Serving one coach prompt was dropped by [0007](0007-no-coach-prompt.md).)
- Negative: one more service to run and monitor; methodology edits still happen outside the server; the read-only server gives no write path, so inbox deliveries stop until a later ADR adds one.
- Risk, gateway as a single point of entry: mitigated by each backend checking signature and scopes itself.
- Risk, notes and server diverge: a failed sync serves stale rules; the server should expose when the notes were last updated.
- Risk, health scope: a health tool enabled by mistake would leak sensitive data to the coach; it stays off by default and separate from the methodology resources.

## Revision 2026-12-08 (ADR 0010)

Decision 1 now covers a fifth view, `v_session_routine`, with the opaque Hevy
`routine_id`. It is still not free text. The role reads the id only to compute
the cycle state, and the tools return the routine letter, never the id
([0010](0010-computed-cycle-state.md)).

## Revision 2026-12-09 (ADR 0011)

The mounted folder is now the whole training vault, not only rules, restrictions and the current cycle. Every Markdown note outside hidden folders is a resource ([0011](0011-serve-the-whole-training-vault.md)).

## Revision 2026-12-26 (rows kept when a result is cut)

This applies to the four tools that read one view for a period: `session_summary`,
`weekly_volume_by_muscle`, `exercise_progression` and `weekly_cardio`. When the
row limit cuts the result, the most recent rows of the period are kept and the
older ones are dropped. Before, the oldest rows were kept.

- Rows still come in ascending order, and `truncated` still says that there was a cut.
- The oldest date returned may be incomplete, because the cut counts rows, not days
  or weeks. The tool descriptions say so.
- Reason: the chat evaluates the current training. A cut that drops the last weeks
  leads it to judge progress without them.

The response fields, the default limits, the views and the database role do not change.
