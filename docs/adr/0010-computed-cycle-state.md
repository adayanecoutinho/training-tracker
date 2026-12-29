---
description: The MCP server computes the next routine and the mesocycle week from Hevy routine ids and a flat block in the current-cycle note.
---

# 0010. Computed cycle state from routine ids and a block in the cycle note

Status: accepted. Revises [0006](0006-read-only-mcp-server.md), [0008](0008-live-eval-against-production.md) and [0009](0009-training-constraints-and-instructions.md).

## Context

The current-cycle note says in prose which routine is next and which week of the mesocycle is running. The prose goes stale after every workout, and the model read it as fact. Hevy already stores `routine_id` on each workout, but no view exposed it.

## Decision

1. **View `v_session_routine`** (migration `20261208120000`): local São Paulo `date`, `seq` (order within the day), `source` and the opaque `routine_id`. The `treino_mcp` role gets `SELECT` on those four columns only. No title, description or time.
2. **Rules as data, in a flat front matter block of the current-cycle note**, read with the stdlib. Only the keys below are parsed. Other properties are ignored. A list is `[A, B]` or `- A` lines under the key. Each cycle key starts the line, unquoted, as `key_name: value`. A line that looks like a cycle key in any other form (indented, quoted, with a hyphen such as `rotina-A`, as a list item) makes the block invalid. A routine can have more than one Hevy routine (alternative versions of the same routine, such as a minimal one): `rotina_A: [id1, id2]` or `- id` lines, and a workout done with any of them counts as that letter. The same id under two letters makes the block invalid.

| Key | Meaning |
|---|---|
| `ciclo_inicio` | first day of the mesocycle (YYYY-MM-DD); weeks are counted from its Monday |
| `ciclo_semanas` | planned weeks; beyond it the state says `beyond_planned_weeks` |
| `fila_alternada` | routines that alternate across weeks and never reset |
| `extras_na_semana` | routines done in order once the week counts; they do not carry to the next week |
| `semana_conta_com` | routines a Monday–Sunday week needs to count |
| `rotina_<letter>` | Hevy routine id for each letter in the two lists, or a list of ids |

3. **The computation.** A routine of `fila_alternada` advances the queue only when it is the due one. A repetition out of turn and the extras do not move it. Before the first one in the cycle, the due one is the first of the list. A week counts when it has every routine of `semana_conta_com`. `mesocycle_week` is 1 plus the counted weeks before the current one. In the current week, once it counts, the next extra is the first of `extras_na_semana` not done yet in the week, by label, not by the count of workouts: A, B, C gives D, and A, B, A also gives D. Otherwise, it is the due one. With every extra done, it is the due one and `current_week.complete` is true. A workout without a mapped id is counted in `unclassified_sessions`. "Today" is the São Paulo date.
4. **Exposure.** A read-only tool `cycle_state`, and the same object inside `training_constraints`. Any failure of the computation, of the database or not, returns `status: unavailable` there, and the restrictions and the notes are still served. A missing block returns `not_configured`. An invalid one returns `invalid_block` with the key name, never the value.
5. **The block never leaves.** When the front matter of the current-cycle note has anything that looks like a cycle key, valid or not, `read_note` removes the whole front matter before serving the note in the tool, the resource and the instructions. It fails closed: a malformed key is never served. The state returns letters only.
6. **Precedence.** For the next routine and the mesocycle week, the state wins. The prose wins for everything else: phase, intent, swaps. Phase, RPE range and deload stay in the prose (`TODO(metodologia)`).

Fictional example:

```markdown
---
description: Current cycle (fictional).
ciclo_inicio: 2026-11-02
ciclo_semanas: 6
fila_alternada: [A, B]
extras_na_semana: [D, C]
semana_conta_com: [A, B]
rotina_A: rot-ficticia-a
rotina_B: rot-ficticia-b
rotina_C: rot-ficticia-c
rotina_D: rot-ficticia-d
---
```

## Alternatives considered

- **Classify by workout title.** Rejected: the role would read free text. Every current-cycle workout has a `routine_id`.
- **The `mesocycles` tables or a config file.** Rejected: the methodology stays in the note (0006), and the rules would have two sources.
- **A JSON block or full YAML.** Rejected: Obsidian does not show JSON as properties, and YAML needs PyYAML.
- **Serve the block with the note.** Rejected: the routine ids would reach every client and take up the instructions budget.

## Consequences

- Positive: the next routine and the week follow the data, and a change of rule is an edit to the note.
- Negative: the note needs the block, written by hand, and the queue starts from `ciclo_inicio` only.
- Open: with every routine of the week done, the next is the due one. This is to be confirmed by the methodology. The write path is step 2.

## Revision 2026-12-09 (ADR 0011)

The cycle block is stripped from every served note, not only the current-cycle one, because archived cycles are now served. A current-cycle copy under archive or inbox is not a current-cycle note and does not count as a second block ([0011](0011-serve-the-whole-training-vault.md)).

## Revision 2026-12-29 (ADR 0009)

- `cycle_state` finds and reads the current-cycle note at each call, like `training_constraints`. A new, edited or renamed note counts on the next call, without a restart.
- When the state has no block to use and a current-cycle note, or a folder that may hold one, could not be read, the status is `unavailable`, not `not_configured`: a note that failed to load is not a note without a block.
- When one current-cycle note has a valid block and another could not be read, `cycle_state` alone answers `ok` with the block it has, and does not say that a note is missing. `training_constraints` lists that note in `unavailable`.
- A current-cycle note with only front matter and headings is listed in `unavailable` of `training_constraints` as `empty`, because it has no prose to follow. Its block is still used ([0009](0009-training-constraints-and-instructions.md)).
