# Sealed Cabo machine scheduling

This internal command schedules the already authorized production model work
after the current native ingestion completes. It uses the released native
`enqueueTopoRecords` function, its immutable source preflight and the existing
background worker. It adds no public API route or Platform identity.

The fixed document, run and C6 digest are in `sealed-source-job.mjs`. Scheduling
requires a processed web snapshot, the exact completed 121-page run, 862 route
rows and 2,049 immutable image regions. Existing jobs are checked against current
source evidence, row inventory, page IDs, raw HTML, layout text, storage paths,
source URLs and complete original image metadata, including bounding boxes.
A failed, stale or differently bound job is rejected. Successful jobs are reused.

`enqueue-sealed-cabo.sh` is root-only and accepts no arguments. It pins the released
API image and command digest, serializes with the normal heavy-work and direct
release locks, applies host resource admission, and runs a bounded container with
the existing private database file and read-only evidence. It mounts no Codex
cache or IAM credentials. The released worker performs subscription model calls.
The container has 2,048 MiB memory, one CPU, a read-only filesystem, dropped
capabilities and a one-hour limit. Worker reservations and host policies are
unchanged.

`watch-sealed-cabo.sh` polls a fixed read-only native checkpoint every five minutes.
It invokes scheduling once after page 121 completes, then retains a root-owned
machine receipt. The temporary service is bounded to 48 hours. It does not retry
failed model jobs or change source state.

All receipts explicitly report zero review, approval and Catalog proposal writes,
and `productionAcceptance: false`. Machine scheduling grants no human review,
Final Stamp, proposal submission or export approval authority. The retained real
browser identity and the full source, model, review, browser download and gold
gates remain required for production acceptance.

## Verification

Run `node --test sealed-source-job.test.mjs` in the bounded Node test container.
The read-only QA mode uses the isolated QA fixture credentials and the same
native source functions. QA cannot enqueue. On 2026-09-29 the ten focused tests
passed, and a real QA check reused job `78d9a673-c55d-4fcf-8dd5-3736e3e3c7d9`
without writes. Its source evidence digest was
`5af247603f5a5664a17648bf54fc84ebfff26cbf1836105c45158407e8d3be74`.
The complete metadata check also passed against the same successful QA job at
11:22 UTC. Production scheduling and acceptance have not yet been verified.

`start-cabo-context-upgrade.sh` installs a temporary, root-owned retry for the
already staged context-check upgrade. It retries only exit 75 lock deferrals,
every 30 seconds for at most four hours. All source and integrity checks remain
in `upgrade-sealed-cabo-watch.sh`; any other failure stops the retry. It does not
interrupt native workers. The service has no network, 128 MiB memory and 5% CPU.
It stops when the new command and launcher hashes match or a model job is queued.
