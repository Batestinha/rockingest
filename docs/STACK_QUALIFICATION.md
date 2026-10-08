# Rockingest stack qualification

Run this gate before restarting a soak. All application and test execution is
containerized; the Python entry point only orchestrates Docker. Each run creates
empty databases and private networks with no host ports, production credentials,
production state mounts or container access to the Docker socket.

The browser uploads a generated three-page climbing topo (including a scan-only
page) and adds a two-page climbing website. The website links one climbing PDF
and an explicitly irrelevant botanical PDF. These are deterministic climbing
fixtures; the suite never uploads unrelated documents into the live service.

## Coverage

| Boundary | Required evidence |
| --- | --- |
| API, workers, crawler, scheduler | Type checking, unit/contract checks, stage selection, source rotation, execution-time fairness, memory admission and stall detection |
| PostgreSQL | Fresh migration ledger, restricted runtime roles, worker/API/capture integration tests, queue predicates and blocked exports, with no skipped database checks |
| Intake and capture | Real browser, gateway, session/CSRF enforcement, private-route denial, native PDF preparation/OCR, immutable web capture, relevance filtering, linked-source hierarchy |
| Recovery and providers | SIGTERM during claimed preparation, released lease and successful continuation, persisted quantum checkpoint, missing-account blocker, real broker/canary, HTTP 429/503/authentication and malformed-output handling |
| Extraction and verification | Native file/web workers, native reviews and independent census, exact printed route/grade gold, zero remaining automated work across every source and job family |
| Human review and delivery | Browser evidence highlighting for PDF and web, desktop/mobile progress, actual browser approval, exact opaque user identity and payload digest at RockDB intake |
| Recovery storage | PostgreSQL dump restored to a second empty server, native restore verifier, identical retained evidence hashes and source/review/delivery rows |

Platform, RockDB and the external model HTTP transport use strict deterministic
fixtures. Rockingest's gateway, API, private broker, controllers, parsers and
database policies remain native. A passing run establishes workflow correctness;
it does not measure a real provider's extraction quality, prove live IAM setup,
or qualify Cabo da Roca/Baía performance. Those are subsequent acceptance and
soak measurements.

## Run

Build `tests/e2e/Dockerfile.stack-tests` and
`tests/e2e/Dockerfile.stack-worker` using a task-specific Docker builder. The
worker build takes `QUALIFIED_INGESTION_BASE`, an existing native ingestion image
with its pinned OCR/model dependencies. Use `topomare-guarded-build` on hosts
where it is installed and declare expected growth. Retain exact image IDs and
remove only the task's builder/cache after the run.

Stage a credential-free Rockingest source snapshot and the matching Platform
source (`SOURCE/platform`, or `--platform-source`). Then run:

```sh
python3 scripts/qualification/run-stack-e2e.py \
  --phase all --source "$SOURCE" --platform-source "$PLATFORM_SOURCE" \
  --tests-image "$TESTS_IMAGE" --worker-image "$WORKER_TEST_IMAGE" \
  --capture-image "$NATIVE_CAPTURE_IMAGE" \
  --automation-image "$NATIVE_AUTOMATION_IMAGE" \
  --gateway-image "$NATIVE_GATEWAY_IMAGE" --output "$RECEIPT_DIRECTORY"
```

The runner records source digests, actual image IDs, bounded check results,
whole-container memory peaks and exact resource ownership. Changing staged code
during a run invalidates it. Exit failure, missing required checks, skipped
database checks and partial phases cannot produce `qualifiedForSoak: true`.
Native host protection remains enabled. A pressure deferral waits up to twenty
minutes for the native admission check and resumes the same durable work; it
does not consume a processing quantum or establish completion. Continued host
pressure fails the gate with its retained admission log.
Independent phase runs help diagnosis but do not replace a final complete run.
The tests image must contain the matching compiled core and web assets; rebuild
it when those sources or dependencies change. The gate compares their baked
build inputs with the qualified source before accepting the compiled assets.

Normal success and failure remove the exact owned containers, networks and
scratch data while retaining logs and `receipt.json`. `--keep-failed` is an
explicit diagnostic hold; its failed receipt never qualifies a soak. End that
hold by using `Stack.cleanup()` with its recorded resource list, after debugging.
Never clean other tasks' Docker resources.

## Soak measurements after qualification

Keep the previous soak evidence and provider credentials. Restarting a soak is
a separate operation, after the gate passes. Define completion as verified zero
automated obligations, including preparation, children, technical recovery,
presentation, verification and source transfer; human fact decisions may remain.

`scripts/qualification/soak_metrics.py` persists observations by source and
generation. Record upload/source acceptance time, first verified completion,
explicit downtime intervals, unique worker execution IDs and unique interruption
IDs. Its report gives wall time and active elapsed time; active time excludes the
union of operator pauses, deployments and service outages, while queue/provider
waits remain visible. Worker execution seconds are reported separately. Measure
review-ready pages and facts per active hour; page counts alone are capture or
extraction throughput, not ingestion throughput.

The accounting command runs inside the worker/qualification container:
`python /app/scripts/qualification/soak_metrics.py --state /measurements/state.json`.
Supply a `rockingest.soak-observation.v1` JSON sample on stdin, with UTC epoch
seconds and explicit source counters (see `apply_observation` and its replay
test). Mount only the run's measurement directory as writable. The command
atomically persists accounting state and prints the report; it does not start
work or infer completion from queue activity.

Classify each interruption as `working_properly`, `defective` or `unclassified`.
A pressure/quantum stop is working properly only after evidence confirms durable
continuation. A stalled stage, lost checkpoint or failed automatic recovery is
defective. Repeated polling of one interruption must not increase its count.
The durable watchdog uses stage completions, not heartbeat activity, and marks
an unexplained 15-minute stall as defective. A genuine unavailable provider is
an external blocker. Preserve classification and timing state across restarts.
