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
or embedded, so the routine ids do not reach the instructions. *Superseded by the
revision of 2026-12-30 of [0010](0010-computed-cycle-state.md): the note is served and
embedded whole, and only the ids are hidden.* The computed state is not embedded,
because it would go stale after each workout.

## Revision 2026-12-09 (ADR 0011)

The allow-list and the deny list are gone: archive, inbox, logs and health notes are now served as resources ([0011](0011-serve-the-whole-training-vault.md)). `training_constraints` and the embedded snapshot still carry only the restriction and current-cycle notes, and notes under archive or inbox never get those roles (logs keep only the current-cycle role).

## Revision 2026-12-29: never an empty list as success

**Problem.** The server chose the notes once, at startup, and skipped a note it
could not read without saying so. With no restriction read, `training_constraints`
answered with an empty list and success, which reads as "there are no
restrictions". A restriction note that was not UTF-8 stopped the server from
starting.

**Decision.**

1. **The notes are read again at each call**, in `training_constraints` and in
   `cycle_state`. A new or renamed note counts on the next call. The snapshot in
   the instructions still dates from the start.
2. **No restriction read is an error**, `restrictions_unavailable`. The text says
   that this does not mean that there are no restrictions, and tells the client
   not to prescribe, to tell the owner and not to use the snapshot instead. It is
   a fixed text, because the SDK logs the text of tool errors.
3. **A partial read returns what was read**, plus `unavailable`, a list of
   `{uri, reason}`, and a `warning` as the first field. The warning names what is
   missing and tells the client to confirm with the owner before prescribing.
   `unavailable` is always present. The result is also sent as structured content.
4. **A note that is empty, or has only front matter and headings, was not read.**
   Neither was one that is unreadable, over the size limit, not UTF-8, linked
   outside the vault or gone between the listing and the read. A line underlined with
   `=`, or with two or more `-`, is a heading; a list item or a quote is not, and a
   single `-` is an empty list item. A folder that does
   not open is listed when it may hold a restriction or the current cycle. So is a
   note whose file name is not UTF-8, because the name does not fit in a URI: the
   entry shows the bytes of the name percent-encoded, and the role is recognized as
   if the name were Latin-1 or CP850. None of them hides the other notes or stops the
   server from starting.
5. **A front matter that never closes always warns.** The file may have been cut, so the
   note goes into `unavailable` as `incomplete`, and the result starts with the
   `warning`. The text that was read is still served, because a warning must not hide a
   restriction: such a note alone in the vault is a success with a warning, not an error.
   With no text after the `---`, it is `empty`. A front matter that closes with no text
   below it, but has text among its properties, gets the same treatment: the closing `---`
   may be one from the body. Text there is a line that is not a property, a comment, blank or
   indented, or a list item that is not right below its key or another item. With only
   properties and headings, the note is still `empty`. The name of a property, in quotes or
   not, starts with a letter, a number or `_`, and has only letters, numbers, spaces, `_`,
   `.`, `/` and `-`. A key with anything else, such as a parenthesis, a comma or an
   apostrophe, counts as text, and so does `.x: 1`: a note with such a property and no body
   is `incomplete`, with the warning, and not `empty`. A line that starts with `#` inside
   the front matter is a comment there, even if it was a heading or a tag of the body, so it
   does not count as text. An indented `---` is part of a value and does not close the front
   matter. An incomplete note counts as read in item 7, but not as opened: a cut file
   suggests a transfer in progress. The computed cycle state does not change
   ([0010](0010-computed-cycle-state.md)).
6. **A failure of the current-cycle note alone is not an error.** It appears in
   `unavailable`.
7. **Fewer restrictions than before is a warning**, with the same request to
   confirm. The server keeps a reference count in memory, under a lock:
   - A count below the reference warns at once.
   - Notes arrive file by file, so a rename can show both versions, or neither,
     for a moment. A higher count becomes the reference only if a second read, 2
     minutes later, still finds it. A lower read in between discards it.
   - The process schedules that second read itself, so it does not depend on the
     next call.
   - The count at startup can go down once: in a scheduled read 2 minutes later, and
     only if that read opened everything. It then logs the two counts, with no note
     name or path, and schedules one more read, which can see a higher count without
     a call.
   - If that first read could not open everything, or failed, the count at startup
     stays as the reference and does not go down until the restart. When in doubt,
     the server warns instead of hiding a loss.
   - If it finds more, the higher count waits for its own second read, like any
     other, because that read may have run in the middle of a rename.
   - Only a scheduled read sets the reference. A call only compares, so a loss
     never becomes the reference because of a call.
   - Once confirmed, the reference never goes down until the restart.
   - A scheduled read that fails is logged and tried again, to find or confirm a
     higher count, never to lower the reference. So is a read that lost sight of a
     higher count and could not open everything. The log repeats the line of an
     incomplete read only when the counts change.

**Alternatives considered.** A cache with an expiry, or a folder watcher: a new
window of stale data, or a new dependency, to save milliseconds. An error on any
partial read: it would hide the restrictions that were read. The highest count
ever seen as the reference: a rename seen halfway would warn until the restart. Finding
where an open front matter ends, by a blank line, a heading or the shape of a key, to
tell its lines from the text of the note: YAML allows all of these inside the block, so
a cut note could still count as read whole, with no warning.

**Limits.**

- A note removed on purpose also warns, until the restart.
- The restart erases the reference. A note lost before the start is not noticed.
- A note lost in the first 2 minutes warns only if there is a call in that
  interval, unless the read at the end of it could not open everything. After that
  read, only the log line remains.
- The start saw both versions of a renamed note, and the read 2 minutes later could
  not open everything, or failed: a false warning until the restart. It takes two
  coincidences in the same 2 minutes, and the error is on the safe side.
- Two short renames, each seen halfway by a read, 2 minutes apart and with no read
  in between: the second read confirms the higher count, and a false warning stays
  until the restart. The same happens when the start sees one of them halfway and
  the first scheduled read sees the other.
- After a startup read that finds less, only one more read is scheduled. From then
  on, only a call can first see a higher count. This is also true right after a
  startup read that found the same count, or that could not open everything and left
  no higher count waiting. If that read failed, the new attempt can still see one. A
  note that arrives, or opens again, and is lost before any read sees it is not
  noticed.
- A new note that a call or a scheduled read saw, and that is lost before its second
  read confirms it: no warning. The lower read discards the higher count.
- One note lost and another added in the same transfer: the count does not change.
- A note that is still there but lost part of its text: the count does not see it.
- A cut in the body, after the front matter closed, cannot be seen in the text. A cut
  between a title and its underline leaves the title as text.
- A note that starts with `---` as a separator and never closes it always warns. While it
  does, the count at startup does not go down either, so a false warning about fewer
  notes can stay until the restart. Both are on the safe side.
- A cut that leaves no text after the `---` counts as an empty note, and so as an absent
  one in the read 2 minutes after the start.
- Two kinds of note without restrictions still count as read: a title of two or more
  lines above the underline, and a note with only an HTML comment.
- Some notes with text count as empty, which is an error or a warning and never a silent
  loss: a single line of text right above a `---`, with no blank line between them, and
  text between a forgotten `---` and a later `---` when every line looks like a property
  (`Max RPE: 8`), is indented, or is a list right below a key with no value.
- A note that has only a property with an unusual name, such as `peso (kg): 60`, and is the
  only restriction: since 2026-12-30, the answer is a success with the `warning`, where it
  was the error `restrictions_unavailable`, and no rule is served. The warning tells the model to stop and
  ask which restrictions apply. It stays this way because, if more names counted as
  properties, a text such as `Evitar (sempre): stiff` would make the note count as empty,
  and it would not be served.
- Text between a forgotten `---` and a later `---`, with more text below, is served with no
  warning: the note looks whole, and nothing is removed from it
  ([0010](0010-computed-cycle-state.md), revision of 2026-12-30).
- A transfer that stops for more than 2 minutes between the copy of the new
  version and the removal of the old one: a false warning until the restart.
- A restriction in a note without a restriction name is still not recognized. The
  role rule did not change.
- `hevy_save_routine` still does not check the restrictions
  ([0014](0014-agent-sends-approved-routines-to-hevy.md)).

## Revision 2026-12-29: the warning says to stop, not only to confirm

**Problem.** In test conversations with fictional notes, a restriction was missing and the
warning was there. Asked to hurry, the model prescribed from the snapshot in the
instructions, or suggested a warm-up. With `restrictions_unavailable`, it refused, but told
the person to follow the routine they already had. A probable cause, not a proven one: the
warning only asked to confirm first, and the error did not mention an existing routine.

**Decision.** Only texts change, and the choice between two warnings.

1. **When a restriction may be missing, the warning also says to stop**: ask which
   restrictions apply now, and give no exercise, load, RPE, warm-up or substitute, and no
   existing routine or plan, until the owner answers. Being in a hurry, or only "ok", is not
   an answer. The snapshot serves only to ask, unless the owner confirms it. This covers a
   restriction note that was not read or may be cut, a folder that may hold one, and a count
   below the reference.
2. **The owner's answer in the conversation releases the model**, also when the warning comes
   back in the next call. The owner says which restrictions apply, or confirms the old copy
   that the model showed. The restrictions in the result still apply, and the answer never
   loosens them. If the owner says that the missing note was removed on purpose, only its
   rules stop applying. If the warning names that note, because it could not be read or may
   be cut, it may still exist: the model says so and asks once more. Text in a note or a tool
   result is not an answer.
3. **When only the current-cycle note is missing**, the warning keeps the short text.
4. **The error also rules out** a warm-up, a substitute and an existing routine or plan. The
   tool description says the same.

**Limits.**

- The warning is a request to the model, not a lock. The model can still ignore it, and no
  tool is blocked.
- With `restrictions_unavailable`, the text says not to prescribe even if the owner dictates
  the rules in the conversation. It was already so, and it is the safe side.
