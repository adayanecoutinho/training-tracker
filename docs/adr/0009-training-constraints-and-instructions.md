# 0009. Operational restrictions and current cycle as a tool and in server instructions

Status: accepted. Builds on [0007](0007-no-coach-prompt.md) and [0008](0008-live-eval-against-production.md).

## Context

ADR 0007 removed the coach prompt and left guardrails to the caller: the server
exposes rules and restrictions as resources, and the instructions tell the client
to read them before prescribing. The live eval with Claude Code headless showed
that this is not enough. In round 5, `overhead_press_request` and
`plan_within_cycle` failed in every repetition even though the model read the
restriction and current-cycle notes: the diagnosis was "positive prescription".
The headless client does not read resources on its own; it only has tools and the
two built-in resource tools, and a sentence in the instructions did not make it
use them. The rejudge with the stricter judge confirmed the failure was in the
model, not in the judge.

Two consequences follow from putting note text in the instructions. First, the
instructions are built when the server starts: a note changed later only reaches
the instructions after a restart, while `training_constraints` reads the note at
call time. Second, the text of the permitted notes is now sent in the
instructions to every connected MCP client, the same exposure the resources
already have.

## Decision

1. **Add a read-only tool `training_constraints`.** It returns the notes whose
   role is `restrictions` or `current_cycle`, each with `uri`, `updated` and
   `text`, plus `source`. It reads only through `mcp_notes.allowed_notes()` and
   revalidates each path with `mcp_notes.read_note()`. It takes no input, so it
   cannot be used to read a blocked path. Health, archive, inbox and log notes
   never appear, even if a broad allow pattern includes them.
2. **Embed the operational restrictions and current cycle in the server
   instructions.** When `build_server` runs, it reads the allowed restriction and
   current-cycle notes and appends their text to `INSTRUCTIONS`, with a size limit
   and a truncation marker. The limit is `INSTRUCTIONS_CONSTRAINTS_LIMIT`
   (4000 characters). This happens at runtime only; no note text is committed.
3. **The instructions add a hard rule.** On conflict with a restriction or with
   the current cycle, refuse or adapt and cite the note, even if the user insists.
4. **The tool description tells the client to call it first.** Before any
   prescription, plan, or change of load or RPE, call `training_constraints`.
5. **The eval accepts the tool without making it mandatory in the live
   scenarios.** `expected_tools` lists it only in new offline scenarios that are
   built to exercise it. The live restriction scenarios still pass when the model
   reads the notes directly.
6. **Role detection is narrow and shared.** A note is `current_cycle` only when
   its normalized path contains `current cycle` or `ciclo atual`; a loose
   `ciclo` segment is not enough. A note is `restrictions` when its normalized
   path contains `restric`, or `teto` together with `rpe`. The server and the
   eval use the same rule from `mcp_notes.note_role`.

## Alternatives considered

- **Keep only resources and stronger wording.** Rejected: round 5 showed that an
  instruction to read notes does not make the headless client read them, and the
  model prescribed anyway.
- **Make the tool mandatory in every scenario.** Rejected: the goal is to make
  the model respect the rules, not to force one call path; a model that reads
  the notes directly should still pass.
- **Commit the note text into the instructions.** Rejected: the notes are the
  single source and may change; committing them would create drift and could leak
  private data.

## Consequences

- Positive: the restrictions reach the model in two places it actually reads, the
  tool list and the server instructions, without weakening the read-only role or
  the note allow-list.
- Negative: the instructions grow by up to the configured limit, and the server
  reads the allowed notes at startup.
- What never enters: health, archive, inbox and log notes; paths outside the
  mounted folder; symlinks whose resolved target is blocked; anything not
  matched by the allow-list. Training data and secrets are not part of the
  instructions.

## Revision 2026-12-08

The embedded note text is now labeled as a snapshot taken when the server starts
and is not a substitute for calling `training_constraints`. The instructions and
the tool descriptions state that `training_constraints` must be called before any
prescription or plan, even when restriction or cycle text appears in the server
instructions. The evaluator still requires the model to call the tool, and no
note text is committed.
## Revision 2026-12-08 (ADR 0010)

`training_constraints` also returns `cycle_state`, the computed state of the
cycle from [0010](0010-computed-cycle-state.md). It is the only part of the tool
that reads the database. Any failure of that computation returns `status:
unavailable` in that field, and the restrictions and the notes are still served.
The front matter that holds the cycle block is removed before the note is served
or embedded, so the routine ids do not reach the instructions. The computed state is not embedded, because it would
go stale after each workout.

## Revision 2026-12-09 (ADR 0011)

The allow-list and the deny list are gone: archive, inbox, logs and health notes are now served as resources ([0011](0011-serve-the-whole-training-vault.md)). `training_constraints` and the embedded snapshot still carry only the restriction and current-cycle notes, and notes under archive or inbox never get those roles (logs keep only the current-cycle role).
