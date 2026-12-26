---
description: "Site page: the five decisions that shaped the project, with alternatives and cost, and links to the ADRs."
---

# Key decisions

Five decisions shaped the project. Each one links to its architecture decision records (ADRs), which have the full reasoning. The [ADR index](adr/README.md) lists all of them.

## 1. Each metric is defined once, in a SQL view

[ADR 0001](adr/0001-postgres-with-views.md)

- **Context.** The dashboard, the weekly report and the chat need the same numbers. If each one carried its own formula, they would slowly disagree.
- **Decision.** Everything goes into one Postgres schema, and the metrics that the chat and the dashboard share are SQL views. `treino verify` recounts the weekly volume in Python, set by set, and fails if the view differs.
- **Alternatives.** A SQLite file: simpler, but weaker when scheduled jobs and other readers share it. Scripts over the exported files: quick to start, but every reader would copy the formulas. A BI tool: the definitions would leave version control.
- **Trade-off.** Changing a rule needs a migration. The recount repeats the rule on purpose, so it changes too.
- **Consequence.** When the dashboard needed volume per day, the muscle rule moved to a daily view and the weekly view became its sum. A test checks that the weekly numbers stayed the same.

## 2. Every sync can run again

[ADR 0002](adr/0002-idempotent-incremental-sync.md)

- **Context.** The sync runs on a schedule, with nobody watching. It can stop halfway or run twice, and a workout can be edited or deleted after it was imported.
- **Decision.** Each record has a natural key and is inserted or updated by it. The position of the last read moves only at the end: with the changes for Hevy, and after the last page for Strava. A workout deleted in Hevy is marked as deleted, not erased.
- **Alternatives.** Reload everything each time: simple, but slow, and it would lose the details added from the old logs. Ask only for recently updated workouts: it would miss deletions.
- **Trade-off.** After a crash, some data is read again.
- **Consequence.** Repeating an import leaves the counts unchanged. Matching sessions between sources is harder than repeating one source, and it still has [open cases](quality.md#known-limits).

## 3. A person reviews exercise names before they are merged

[ADR 0003](adr/0003-canonical-exercise-aliases.md)

- **Context.** One exercise has names in two languages, custom names and free text in old logs. Splitting it hides progress. Merging two different exercises invents progress.
- **Decision.** A script lists the names found in the data, and a person reviews the file that maps each one to a single name. A name nobody is sure about stays on its own.
- **Alternatives.** Fuzzy matching: fast, but it silently merges a machine exercise with its dumbbell version. A model choosing the matches: the same risk, and a different answer each time.
- **Trade-off.** A new name stays separate until someone reviews it.
- **Consequence.** Every merge is a line in a reviewed file. The file in this repository has only the demo names, and the reviewed file lives outside it.

## 4. The chat gets context, not a persona

[ADR 0007](adr/0007-no-coach-prompt.md), [ADR 0009](adr/0009-training-constraints-and-instructions.md), [ADR 0010](adr/0010-computed-cycle-state.md)

- **Context.** The first version had a long prompt for a coach bot. A general assistant already talks about training well enough. What it lacks is the right input.
- **Decision.** The server has no prompt and no persona. It serves numbers from views and the owner's notes. Two things are too important to leave to free reading: a tool returns the training restrictions, and the server computes the next routine from the workouts done.
- **Alternatives.** Keep the coach prompt: one more text to maintain, and it drifts away from the notes. Only tell the chat to read the notes: some clients never open them.
- **Trade-off.** The server cannot guarantee how a chat behaves. That has to be evaluated.
- **Consequence.** Any chat that speaks MCP gets the same input. The evaluation targets any chat with this server, not one bot.

## 5. Two narrow writes, each with several checks

[ADR 0013](adr/0013-agent-writes-notes-in-its-own-folder.md), [ADR 0014](adr/0014-agent-sends-approved-routines-to-hevy.md)

- **Context.** Reading was not enough: a plan agreed in the chat had to be copied by hand. But Hevy's API has no delete for routines, and the owner's own notes must never be rewritten by a chat.
- **Decision.** The chat can write notes only in its own folder, and one routine per call to Hevy. Each write has its own permission. A routine needs a preview first, and the save is refused if the content or the current version changed. The previous version is kept before a note or a routine is replaced.
- **Alternatives.** Let the chat edit any note: one mistake could change a restriction. Sync the notes both ways: conflicts, and a path from the server into every note. Store proposals with a confirmation token: more parts, and a token still does not prove that a person agreed.
- **Trade-off.** Each change takes more steps. The server checks what is written, but it cannot prove that the owner said yes.
- **Consequence.** A retry is safe for routines, because the save first checks whether Hevy already has the same content. It is not always safe when text is added to a note: see [known limits](quality.md#known-limits).

## Other decisions worth knowing

| Decision | Why | ADR |
|---|---|---|
| The server checks a signed identity on every request | Being on the internal network is not proof of who is calling. The gateway's side of it is [its decision 3](https://github.com/adayanecoutinho/mcp-gateway/blob/main/docs/decisions.md#3-the-clients-token-stops-at-the-gateway) | [0012](adr/0012-internal-http-with-gateway-assertion.md) |
| Chat answers are scored by a repeatable evaluation | With no persona, the behaviour has to be checked from outside | [0008](adr/0008-live-eval-against-production.md) |
| The dashboard is one static HTML file without JavaScript | Nothing has to run to show it, and it makes no request to another site | [0015](adr/0015-painel-de-evolucao.md) |
