# Reader engineering sidecar

Run the engineering coordinator as a separate user with access to the
observer's SQLite ledger and a private writable engineering state directory.
Grant the engineer access only to the exported work request and the scoped
evidence from that request. The engineer returns a JSON response and Git
objects from an isolated checkout. The coordinator's state and CLI, the
checker checkout and evidence, and any publisher credentials belong to their
respective trusted processes. A file passed to the coordinator is an input
document. Do not mount the coordinator state in an engineer's environment.

```sh
export PYTHONPATH=workers/guide_observer/src
python -B -m rockingest_guide_observer.engineering \
  --ledger /private/observer/holds.sqlite --state /private/engineering/work.sqlite \
  --enable --pause-file /private/engineering/pause watch
```

The coordinator uses a read-only connection to the API-derived observer
ledger. It has no provider, importer, owner or repository credential. The
observer must continue running independently. Bound a poll with `--once`,
`--batch` and `--poll-seconds`. Both `--enable` and a configured pause path are
required for mutating commands. Creating that file pauses new work. Use
`replay --after SEQUENCE --limit COUNT [--work-id ID]` with `--state` to read
the retained event stream in order. Continue from `nextAfter` while `more` is
true. The default allowlist is `physical_rock_unresolved`,
`climb_location_not_established`, `numbered_panel_trace_unverified`,
`appearance_trace_blocked`, and `appearance_trace_awaiting_reader`.

Each engineering item binds the observed hold to the exact source, edition,
original, sector and row or placement. The work ID and first-seen time survive
observer refreshes. The exported snapshot, evidence descriptors and original
age identify what was seen. The observer remains responsible for serving
evidence by hold and evidence ID with the current capability. A current
observed transport receipt is explicitly unreviewed. A hold disappearing from
the observer is recorded as no current observation.

Run `claim --worker WORKER [--lease-seconds SECONDS]` with the same global
arguments to get one request, or `null` when no work is available. Repeating
the claim as that worker returns the same active offer. The earliest first-seen
time and work ID order competing items. An expired offer can be assigned again
with a new generation. A substantial change in evidence invalidates the offer.

For `submit --response FILE`, copy `contract`, `workId`, `claimant`,
`generation` and `offerSha256` from the offer. Use `outcome: "no_code"` and
give a machine-readable `reason` if there is no reader change. The reason is
retained for review. For `outcome: "candidate"`, give `changes` in the exact
[independent gate declaration format](ENGINEERING_GATE.md) and an `affected`
array with one `{ "workId": "…", "scope": "…", "format": "…" }`
entry for each target, in target order. Use the independent checker's sector
IDs. For each target, the coordinator compares the row, view and hold code
with a current observer hold and binds the relevant work ID and original.
A submitted candidate is unreviewed. The response retains both commits, the
exact gate request digest, and the deterministic branch name. Repeating the
same response returns the existing submission.
