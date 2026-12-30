# 0002. Idempotent incremental sync with an event cursor

Status: accepted.

## Context

The sync runs unattended on a schedule. It can be interrupted, re-run by hand or run twice. Workouts can be edited or deleted in Hevy after they were imported.

## Decision

- Every write is an upsert on a natural key (`hevy_id`, `strava_id`, `(workout_id, exercise_order, set_index)`, deterministic `uuid5` for log sessions).
- Hevy changes come from `/v1/workouts/events`, starting at a cursor stored in `sync_state`. `updated` events upsert the workout and prune vanished sets; `deleted` events set `deleted_at` (soft delete).
- The saved cursor is the time taken before downloading, written in the same transaction as the changes. The Strava cursor advances only after all pages succeed.
- Revised 2026-12-29: each Strava sync reads again the 30 days before its cursor, because an activity can be uploaded after a more recent one. The cursor is the start of the latest activity seen; it never goes back, and one in the future counts as now for the reading. A field missing from the activity list never erases a stored value.
- Revised 2026-12-30: one Strava activity that cannot be read or saved is skipped and counted, and the others still enter.
  - **Failure of one activity:** its detail answers 404, its data does not have the expected shape, or the database refuses a value (data or integrity error). What was stored stays as it was.
  - **General failure:** 401, 403, 5xx, network, database connection or permission, and any error in a page of the list, including a 404 or an answer that is not a list. It stops the sync and the cursor does not move. A 429 waits and tries again, as before.
  - **Output:** the sync goes to the end and saves the cursor. Then stderr gets the count and the kinds of failure, without any data of the activity: one line that starts with `aviso:` for the stored activities, one that starts with `erro:` for the others.
  - **Exit code:** 0 when only stored activities failed, because nothing is missing from the database, which keeps the old values. 1 when an activity that is not stored failed, or when the sync cannot tell, because something may be missing. This includes a Hevy copy whose detail answers 404.
  - **Cursor:** a failure in a stored activity does not hold it. A failure in one that is not stored holds it at 30 days minus one second after the start of that activity, so the next sync reads it again, except in the case of two syncs at once described below. This includes a Hevy copy, which is never stored. If the start cannot be read, or the sync cannot tell whether it is stored, the cursor does not move.
  - **Two syncs at once:** the write keeps the later of the new cursor and the one in the database. All cursors are in UTC with the same format, so they are compared as text, byte by byte. The previous version could save a fraction of a second. Such a cursor can go back once, by less than 1 second. No activity is lost, because the next sync reads 30 days again.
  - **Exception, two syncs at once can release a held cursor:** sync A reads the list before a new activity exists. Sync B sees that activity, it fails, and B holds the cursor. If A writes a later cursor, before or after B writes, that later cursor stays. If the activity started 30 days or more before it, the activity leaves the window and is not read again. Only B reports the failure and exits with code 1; this activity does not make the next syncs fail. Two syncs at once could already lose a failed activity before this revision.
- Without a cursor, `sync.py` imports the local backup first.
- Revised 2026-12-29: events carry no muscles, so after the workouts are saved the sync looks in the database for used exercises that have a Hevy template and no primary muscle. Only if there are any, it reads the Hevy catalogue and fills the empty muscle, secondary muscles and equipment. It never changes a value that is already there.
- Secondary muscles set by hand stay as they are, even when they include the primary muscle that comes from the catalogue. The volume queries count that muscle only as primary.

## Alternatives considered

- **Full reload every run.** Simple, but slow, heavy on rate limits, and it would lose enrichments (RIR and notes from the logs).
- **Fetch by an `updated_at` window.** Would miss deletions, which only the events endpoint reports.
- **Import the whole catalogue in every sync.** Would overwrite muscles adjusted by hand and add exercises that were never used.
- **Stop at the first bad activity.** Simple, but with the 30 days read again, one bad activity would block all new ones in every sync.
- **Always exit with success after a skip.** Nobody would know that a new activity is missing.
- **Always exit with failure after a skip.** A stored activity with a bad value would keep the job in failure for weeks, with nothing missing, and would hide other failures.
- **Hard delete.** Loses history; soft delete keeps it and the views filter it out.

## Consequences

- Running any import twice leaves the counts unchanged.
- A crash causes some events to be read again, never a gap.
- If the catalogue cannot be read, or the answer does not have the shape of a catalogue, the sync warns and still succeeds: the workouts stay, the Strava sync runs, and the next sync tries again. Until then those sets are missing from the volume per muscle; `treino verify` shows how many.
- A malformed item of the catalogue is skipped and the good ones still fill. A page that fails discards the pages already read, also when `page_count` promises a page that answers 404.
- An exercise without a Hevy template keeps no muscle: there is no source to take it from.
- A Strava activity that starts more than 30 days before the cursor and arrives late is still missed.
- The 30 days assume that Strava's `after` filters by the start time of the activity. Its [reference](https://developers.strava.com/docs/reference/#api-Activities-getLoggedInAthleteActivities) only says "activities that have taken place after a certain time".
- Reading again replaces manual changes in the stored activities of those 30 days with the values from Strava. An activity deleted in Strava stays in the database.
- An edit made in Strava enters by itself within the window. A field removed there, such as the heart rate, stays in the database. A stored activity that becomes a strength session in Strava stays as cardio, as before.
- An activity deleted by hand from the database comes back in the next sync, if it is still in Strava and in the window.
- Calories are the exception: the list does not have them, so an edit made in Strava does not enter and a value set by hand is not replaced.
- A permanent failure repeats in every sync, while the other activities still enter. It ends when the activity is fixed or deleted in Strava.
  - **Not stored:** every sync exits with code 1, the cursor stays held and the window grows: one more request for each 100 activities. Each Hevy copy in that window recognized only by its description also takes one request in each sync.
  - **Stored:** every sync warns and exits with code 0. It also ends when the activity leaves the window, and the database keeps the old values.
- While an activity that is not stored fails in every sync, the job is already in failure. An alert that is sent only when the state changes gives no new notice for another failure of Hevy or Strava in that time.
- With a cursor in the future, which never goes back, a new activity that keeps failing leaves the window 30 days after its start. A start far in the future that can be read also becomes the cursor, and leads to this case.
- The list takes no extra request with up to 100 activities in the window. A Hevy copy recognized only by its description takes one request in each sync.
- Analytics must always filter `deleted_at IS NULL` (the views do).
