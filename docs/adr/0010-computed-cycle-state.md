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
5. **The block never leaves.** When the front matter of the current-cycle note has anything that looks like a cycle key, valid or not, `read_note` removes the whole front matter before serving the note in the tool, the resource and the instructions. It fails closed: a malformed key is never served. A cut or malformed block follows the revision "a cut or malformed block never leaves". The state returns letters only.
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

## Revision 2026-12-29: a cut or malformed block never leaves

**Problem.** Decision 5 did not hold for every block. With a front matter that never closes, the server dropped the lines that looked like keys, and some routine ids stayed: after a blank line, in a comment, in a list broken into lines, after a comment between two items. An indented `---` inside a value ended the block early, so the ids below it were served and the state said `not_configured`. Text that was not part of the block could also disappear with it, and nothing said so.

**Decision.**

1. **One rule for the front matter**, in every place that reads it: serving a note, the cycle state, the dashboard targets and the check of what the agent writes. A line ends only at LF, with a CR before it or not. The first line of the file opens the front matter, after a BOM if there is one, and the next line of the same shape closes it: `---` at the start of the line, with only spaces or tabs after it. An indented `---`, a `---` followed by a no-break space, and a `---` after U+2028, U+0085 or a form feed do not close it.
2. **A line is suspicious** when it has, anywhere and in any case, a name of the block with its underscore: `rotina_`, `fila_alternada`, `extras_na_semana`, `semana_conta_com`, `ciclo_inicio` or `ciclo_semanas`. A backslash is ignored, so `rotina\_A` counts. It is also suspicious when, without the symbols at its start, it looks like a cycle key by the loose rule of decision 5, such as `rotina-A:` or `Rotina semanal:`. The server does not try to list the ways to malform a block.
3. **In a restriction note**, the loose rule counts only without spaces in the name, such as `rotina-A:`. "Rotina A: no stiff-leg deadlift" is a rule, so it is served.
4. **A closed front matter with a suspicious line** leaves whole, and the body is served. Nothing is said only when the block is valid and the header is simple: blank lines, comments, properties at the start of the line, indented lines, `- ` items, and a `]` or `}` alone, which closes a list of several lines. A property has a `:` followed by a space, a tab or the end of the line, and does not start with a symbol of Markdown text or of a flow value, such as `>`, `*`, `[` or `|`; it can start with an emoji. An indented `---`, or any other loose line, may be text of the note, so the mark appears even when the block is valid and the state is computed.
5. **A front matter that never closes and has a suspicious line**, also in a comment, is served only up to that line. The rest of the file is left out, because the server does not guess where the block would end. The state is `invalid_block`. The same holds when the first line has only dashes, of any kind and number, besides spaces and invisible characters, but is not the right opening: an indented `---`, `----`, `--`, `—`. With no suspicious line, such a note does not change. In what the agent writes, a first line like `----` only serves to refuse a cycle key.
6. **What is left out is always said.** A fixed mark takes the place of the text in the tool, the resource and the instructions. For a restriction or current-cycle note, `training_constraints` also lists it in `unavailable` and starts with the `warning` ([0009](0009-training-constraints-and-instructions.md)): `incomplete` when the front matter never closes, `malformed` when it closes, and `withheld` when no other text is left. A `withheld` note was not read. If no other restriction was read, the call is an error.
7. **The error text never repeats a key that may hold an id.** It says `rotina` instead. A label of up to 8 letters or digits, the size of a routine label, does appear.

A note with no suspicious line, or with a valid block in a simple header, keeps the same text and the same state.

**Accepted effect.** Any note with a name of the block in a property, such as `tags: [rotina_treino]`, loses its front matter, with the mark. The body stays. In a current-cycle note, `Rotina semanal: light` already removed the front matter in silence; now it is said. This is the safe side.

**Alternatives considered.** Recognize each malformed shape: the list has no end, and each new shape would be a new leak. Leave out the whole note when its block is cut: it would hide text that is above the first key and is safe.

**Limits.**

- In a cut note, all the text after the first suspicious line is left out, also the prose of the body.
- Cycle keys in the body, after the front matter closed, are served as they are. This includes a second block, and a front matter that does not start on the first line, or starts after a line that has more than dashes. Removing them would reach whole notes, such as one that explains the format.
- The first visible part of the first line is text, not an opening, when it has any character that is not a dash, a space or a format character (Unicode category Cf), even one that does not show on the screen, such as U+0000, U+FE0F or U+3164. The same holds for a sign that only looks like a dash, such as U+2212. A cycle block after such a line is served as it is.
- When the suspicious lines of a closed and simple front matter are all comments (`# rotina_A: id`), the note is served whole, with the id, as before. The state is `not_configured`.
- An id with no key name near it is not recognized. The same holds for a name without the underscore that is not a key at the start of the line, such as `rotina-A id` or `note: x rotina-A: id`, and, in a restriction note, for `Rotina A: id`.
- When the closing `---` is missing and a later `---` in the body closes the block, the text between them leaves with it. If the block is valid and every line in between looks like a property, a comment, an item or an indented line, nothing says so.
