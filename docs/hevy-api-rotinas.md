---
description: "What the Hevy public API offers for routines and folders (no delete, limits, keys and OAuth scopes), as read from its documentation on 2026-12-13; background for ADR 0014."
---

# Hevy API: routines and folders

Background for [ADR 0014](adr/0014-agent-sends-approved-routines-to-hevy.md). Source: the public OpenAPI file and the authentication and rate-limit pages at `developers.hevy.com`, read on 2026-12-13 without a key. Check them again before relying on a number.

## Authentication

- **Personal key**, header `api-key`. It needs Hevy Pro and there is **one per account**. It reads and changes every kind of data: workouts, routines and body measurements.
- **OAuth app**, `Authorization: Bearer`. Its scopes are narrower: `modify-routine` covers creating and updating routines, creating folders, and everything `read-routine` allows. The access token lasts 3600 s and comes with a refresh token. An app in development connects a few test accounts without review.

## Endpoints

| Method and path | Notes |
|---|---|
| `GET /v1/routines` | paginated, at most 10 per page |
| `GET /v1/routines/{routineId}` | id (UUID), title, `folder_id`, `updated_at`, exercises with sets and `pinned_notes` |
| `POST /v1/routines` | `{"routine": {title, folder_id, notes, exercises}}`; 201, 400, or 403 for the free-account routine limit |
| `PUT /v1/routines/{routineId}` | same body; `folder_id` moves the routine; 404 when it is not the account's |
| `GET /v1/routine_folders`, `GET /v1/routine_folders/{folderId}` | id, index, title |
| `POST /v1/routine_folders` | creates at index 0 and **shifts every other folder** |
| `GET /v1/exercise_templates` | the template catalog, at most 100 per page |

An exercise has `exercise_template_id`, `superset_id`, `rest_seconds`, `pinned_notes` and sets. Its `notes` field is deprecated and ignored when `pinned_notes` is sent. On `PUT`, `pinned_notes` **replaces all** notes of the exercise, and an empty list removes them. A set has `type` (`warmup`, `normal`, `failure`, `dropset`), `weight_kg`, `reps` or `rep_range`, `duration_seconds`, `distance_meters` and `custom_metric`.

**No delete.** The API has no `DELETE` for routines or folders, and no `PUT` for folders. A routine or a folder created by mistake is removed only by hand, in the app.

## Rate limits

Each limit is a fixed window that starts with the first request. Over a limit the answer is HTTP 429 with an empty body and **no `Retry-After`**. The account limits are shared by everything that acts on the account: the personal key and every connected app.

| Endpoint | Limit | Counted per |
|---|---|---|
| every request | 1,000 / 5 min | IP address |
| `POST /v1/routines` | 40 / 5 min | account |
| `PUT /v1/routines/{id}` | 20 / 5 min | account |
| `POST /v1/routine_folders` | 20 / 5 min | account |

## What this means for a writer

- A `POST` that times out may have landed. Retrying it can create a duplicate that the API cannot remove.
- A `PUT` with the same body is safe to repeat. Reverting means sending the earlier routine again.
- Several routines in one call do not fit the gateway's 60 s once the update limit is reached.
