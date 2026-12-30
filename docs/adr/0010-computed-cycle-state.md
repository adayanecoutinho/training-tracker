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
4. **Exposure.** A read-only tool `cycle_state`, and the same object inside `training_constraints`. Any failure of the computation, of the database or not, returns `status: unavailable` there, and the restrictions and the notes are still served. A missing block returns `not_configured`. An invalid one returns `invalid_block` with the key name, never the value (since the revision of 2026-12-30, with the line number when the key is neither a fixed one nor `rotina_` with a valid label).
5. **The block never leaves.** *Superseded by the revision of 2026-12-30: the note is served whole and only the ids are hidden.* When the front matter of the current-cycle note has anything that looks like a cycle key, valid or not, `read_note` removes the whole front matter before serving the note in the tool, the resource and the instructions. It fails closed: a malformed key is never served. The state returns letters only.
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
rotina_A: f1c71c1a-0000-4000-8000-00000000000a
rotina_B: f1c71c1a-0000-4000-8000-00000000000b
rotina_C: f1c71c1a-0000-4000-8000-00000000000c
rotina_D: f1c71c1a-0000-4000-8000-00000000000d
---
```

## Alternatives considered

- **Classify by workout title.** Rejected: the role would read free text. Every current-cycle workout has a `routine_id`.
- **The `mesocycles` tables or a config file.** Rejected: the methodology stays in the note (0006), and the rules would have two sources.
- **A JSON block or full YAML.** Rejected: Obsidian does not show JSON as properties, and YAML needs PyYAML.
- **Serve the block with the note.** Rejected: the routine ids would reach every client and take up the instructions budget. (Adopted by the revision of 2026-12-30, without the ids.)

## Consequences

- Positive: the next routine and the week follow the data, and a change of rule is an edit to the note.
- Negative: the note needs the block, written by hand, and the queue starts from `ciclo_inicio` only.
- Open: with every routine of the week done, the next is the due one. This is to be confirmed by the methodology. The write path is step 2.

## Revision 2026-12-09 (ADR 0011)

*The first sentence is superseded by the revision of 2026-12-30.*

The cycle block is stripped from every served note, not only the current-cycle one, because archived cycles are now served. A current-cycle copy under archive or inbox is not a current-cycle note and does not count as a second block ([0011](0011-serve-the-whole-training-vault.md)).

## Revision 2026-12-29 (ADR 0009)

- `cycle_state` finds and reads the current-cycle note at each call, like `training_constraints`. A new, edited or renamed note counts on the next call, without a restart.
- When the state has no block to use and a current-cycle note, or a folder that may hold one, could not be read, the status is `unavailable`, not `not_configured`: a note that failed to load is not a note without a block.
- When one current-cycle note has a valid block and another could not be read, `cycle_state` alone answers `ok` with the block it has, and does not say that a note is missing. `training_constraints` lists that note in `unavailable`.
- A current-cycle note with only front matter and headings is listed in `unavailable` of `training_constraints` as `empty`, because it has no prose to follow. Its block is still used ([0009](0009-training-constraints-and-instructions.md)).

## Revision 2026-12-30: hide the id, not the text

**Problem.** To keep the ids in, the server removed the front matter, so it had to guess where the front matter ends. When it was cut or malformed, an id came out or text was lost. The worst case gave no warning: with the closing `---` missing, a valid block and another `---` further down, everything between them was gone, and it could be a restriction.

**Decision.** It replaces decision 5 and the first sentence of the revision of 2026-12-09.

1. **The whole text of every note is served, and each id becomes `[hidden id]`.** Nothing else is removed. It does not depend on lines, on the front matter or on the role of the note. The update line, with the address and the version, is not changed.
2. **What counts as an id**, in any letter case:
   - a UUID, the form the Hevy tools already require ([0014](0014-agent-sends-approved-routines-to-hevy.md));
   - a UUID with another kind of dash in place of the hyphen, as an editor may write it;
   - the same 32 characters with no hyphens, with no letter or number next to them;
   - at the very end of the file only, the start of a UUID with its first two groups and the hyphen after them: an id cut by an unfinished copy.
3. **One function**, `hide_ids` in `mcp_ids.py`, applied where the note is read for the client (`read_note`) and to the living plan on the dashboard, always before the text is clipped.
4. **The error of an invalid block** names only the fixed keys and `rotina_` followed by a valid label, which has up to 8 letters or numbers. Any other key is "unrecognized routine key on line N", because an id may be in the key itself. The first 8 characters of an id written as the label, such as `rotina_f1c71c1a`, are therefore shown. This is accepted: alone, they do not identify the routine to Hevy, and a stricter rule would refuse valid labels.
5. **The Hevy tools still return `routine_id`.** They need it to update a routine, and they have their own scope.

**Why "Serve the block with the note" is no longer rejected.** Its first reason was the ids, and they no longer leave. The second was the instructions budget: the front matter is short, and the restrictions come first, so it can only push out text of the current-cycle note, which `training_constraints` returns whole. The client now sees the rules of the block, which `cycle_state` already returned, how many ids each routine has, and the other properties of the note. For the next routine and the week, the computed state still wins (decision 6).

**Limits.**

- A UUID that is not a routine id, or any code of 32 hexadecimal characters, such as the one in some page links, also becomes the mark. The rest of the line stays.
- An id split by a space, a line break or an invisible character is not recognized.
- At the end of the file, a piece shorter than two groups and a hyphen is shown. It does not identify the routine. So is a cut id written with no hyphens.
- An id cut at the end of the file and followed by a line break, a space or a period is shown, almost whole. Text appended to a record that ends in a cut id also makes that id appear. This is true of the notes and of the dashboard. In some of these cases the previous version showed nothing, because it removed the lines of the cycle block. The trade is deliberate: a piece of an id may appear, and no text disappears.
- Plain text with the form of the start of a UUID, such as `20261230-0915-1030` or the telephone number `55619999-1234-5678`, becomes the mark when it is the end of the file, with no warning.
- A code in any other form is shown, even when a person can still tell the routine from it. An id written with `_` in place of the hyphens is shown in the text of the note. Only the error of an invalid block does not show it.
- An id in a file name is shown in the address of the note.
- If the agent deletes, translates or rewrites the mark in its plan instead of copying it, the id is lost with no refusal. The previous version stays in the history ([0013](0013-agent-writes-notes-in-its-own-folder.md)).

**Alternatives.** Hide only the values of `rotina_` keys: it depends again on recognizing the key. Keep removing the front matter and always warn: a warning on every read is soon ignored. Compare with the ids of the parsed block: it depends on parsing the block, which is what fails. Stop hiding ids: simpler, but a client with only read access to the training data would get them.

## Revision 2026-12-30: say when the cycle is an estimate

**Problem.** In a test conversation with the status `invalid_block`, the model worked out the routine and the week by itself, and said that it was an estimate only after naming them. When it then planned the session, it did not repeat that the computation had failed.

**Decision.** Only the server instructions change. Right after the sentence that sends the model to `cycle_state`, they say that, when its status is not `ok`, the next routine and the mesocycle week could not be computed. In every answer that gives one of them or plans a session, the model says that first, and says that the next routine and the week it gives are its own estimate, before naming them. The rule covers only these two because only they come from the failed computation: a routine already done, or one read from Hevy, is a fact, and calling it an estimate would be false.

**Why.** The estimate is still useful, so the model may give it. But a person who reads the routine first may act on it before reaching the warning, and an answer that plans a session may be read alone.

**Limit.** It is a request to the model, not a lock. The description of `cycle_state` and its result do not change.
