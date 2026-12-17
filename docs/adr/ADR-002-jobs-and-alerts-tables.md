# ADR-002: `jobs` and `alerts` tables in addition to spec section 10

Status: accepted

The spec's data model has no table for background jobs or for alerts, but FR-25 (alerts with
acknowledgement), the dashboard's job progress, and recovery after a restart need them.

- `jobs`: type, status (queued/running/done/failed/cancelled), progress, log, parameters, result,
  error. Interrupted jobs are marked failed on API start, never silently re-run.
- `alerts`: severity, source (poller/verification), camera, text, acknowledged_by/at.

Both are append-mostly; neither changes the meaning of the spec's tables.
