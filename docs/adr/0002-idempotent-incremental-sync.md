# 0002. Idempotent incremental sync with an event cursor

Status: accepted.

## Context

The sync runs unattended on a schedule. It can be interrupted, re-run by hand or run twice. Workouts can be edited or deleted in Hevy after they were imported.

## Decision

- Every write is an upsert on a natural key (`hevy_id`, `strava_id`, `(workout_id, exercise_order, set_index)`, deterministic `uuid5` for log sessions).
- Hevy changes come from `/v1/workouts/events`, starting at a cursor stored in `sync_state`. `updated` events upsert the workout and prune vanished sets; `deleted` events set `deleted_at` (soft delete).
- The saved cursor is the time taken before downloading, written in the same transaction as the changes. The Strava cursor advances only after all pages succeed.
- Without a cursor, `sync.py` imports the local backup first.
- Revised 2026-12-29: events carry no muscles, so after the workouts are saved the sync looks in the database for used exercises that have a Hevy template and no primary muscle. Only if there are any, it reads the Hevy catalogue and fills the empty muscle, secondary muscles and equipment. It never changes a value that is already there.
- Secondary muscles set by hand stay as they are, even when they include the primary muscle that comes from the catalogue. The volume queries count that muscle only as primary.

## Alternatives considered

- **Full reload every run.** Simple, but slow, heavy on rate limits, and it would lose enrichments (RIR and notes from the logs).
- **Fetch by an `updated_at` window.** Would miss deletions, which only the events endpoint reports.
- **Import the whole catalogue in every sync.** Would overwrite muscles adjusted by hand and add exercises that were never used.
- **Hard delete.** Loses history; soft delete keeps it and the views filter it out.

## Consequences

- Running any import twice leaves the counts unchanged.
- A crash causes some events to be read again, never a gap.
- If the catalogue cannot be read, or the answer does not have the shape of a catalogue, the sync warns and still succeeds: the workouts stay, the Strava sync runs, and the next sync tries again. Until then those sets are missing from the volume per muscle; `treino verify` shows how many.
- A malformed item of the catalogue is skipped and the good ones still fill. A page that fails discards the pages already read, also when `page_count` promises a page that answers 404.
- An exercise without a Hevy template keeps no muscle: there is no source to take it from.
- Analytics must always filter `deleted_at IS NULL` (the views do).
