# ADR-003: Camera poller runs inside the API process

Status: accepted

The spec lists the poller as one of the monolith's processes. Polling 16 cameras every 10 s is a
few hundred small HTTP requests a minute: an asyncio task, not a workload. Running it in the API
process lets "poll now", camera control (record, lens) and the poller share one HTTP client and
one view of camera health, with no IPC.

The worker (calibration, detection, verification) stays a separate process because those jobs
are CPU heavy. If the API is restarted, polling resumes within one interval; status history is in
the database. Set `VRCS_POLLER=off` to disable polling (tests, offline analysis).
