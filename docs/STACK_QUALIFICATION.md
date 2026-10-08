# Rockingest stack qualification

Run this gate before restarting a soak. All application and test execution is
containerized; the Python entry point only orchestrates Docker and isolated
native host scheduler/executor services. Each run creates
empty databases and private networks with no host ports, production credentials,
production state mounts or container access to the Docker socket.

The default replay uses the failed soak's workload shape: 121 web pages, a
20-page initial topo and six linked PDFs (57, 13, 8, 7, 16 and 2 pages). An
irrelevant botanical download and duplicate topo link exercise admission and
deduplication. Printed routes and grades have independent expected values.
The four exact retained PDFs listed in `tests/e2e/soak-inputs.json` separately
exercise real preparation/OCR and repair. Their hashes are mandatory; binary
inputs stay outside Git and the live application is never used for test intake.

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

## Failed-soak regressions

| Observed condition | Required replay |
| --- | --- |
| Cabo stalled at 27/121 while Baía stayed at 0/20 | Native pending-work discovery, durable queue, admission, executor and workers; freeze web discovery at page 27, prove the watchdog rejects that state despite other activity, then resume automatically |
| Capacity-gated discovery and RockDev starvation | Discover before memory admission opens; continuously ready competing work; native scheduler replay must drain both backlogs. Negative controls restore the old 3 GiB reservation and suppress discovery and must fail completion |
| Large scan monopolized preparation | Prepare the exact 97,868,435-byte, 57-page guide alongside Baía, Ursa and Espinhaço; smaller files must finish before the large guide; persist checkpoints across bounded quanta |
| False PDF text-layer failures | Seed the historical failed validation version for the exact Ursa and Espinhaço inputs; current native scheduling must repair them without a manual retry or fabricated success |
| Pressure pauses and process/deployment interruptions | Three admission pressure pulses with no new launches while closed, steady 3% I/O below the normal 10% admission ceiling, SIGTERM during preparation, API and scheduler restarts, and hard executor loss; require durable continuation and final zero work, preserving the separate emergency recovery gate |
| Native launch/completion failures | Resolve the actual production Compose overlays, race scheduler/executor archival of the same request, and invoke topo matching with the native candidate controller's job identity |
| Provider failures hidden by an already-finished source | Missing-account blocker before commissioning; native vision canaries; 429, 503, malformed and authentication failures while sources remain incomplete; require subsequent automatic completion |
| Missing highlights and opaque progress | Real browser checks PDF/web selection highlights, captured/extracted/verified/presentation/review counters, external blockers and indented children on desktop and mobile |
| Heartbeats hid stalls; timing and interruption accounting | Restart-safe per-source watchdog and accounting replays; other-stage activity cannot reset extraction age, downtime is deduplicated, and only human review can remain at completion |

The scheduler replay advances an observation clock for long starvation cases;
the stack runs real processes and leases. Test adapters isolate names, paths and
external services. They do not call worker stages to advance the default run.
Capacity injections can only make real host admission stricter. Initial 30-second
quanta expose exact checkpoints; after the page-27 control, workers drain using
the deployed 120-second quanta. Retained real PDFs qualify preparation, not AI
extraction quality or full ingestion of those real documents.

Platform, RockDB and the external model HTTP transport use strict deterministic
fixtures. Rockingest's gateway, API, private broker, controllers, parsers and
database policies remain native. A passing run establishes workflow correctness;
it does not measure a real provider's extraction quality, prove live IAM setup,
or qualify Cabo da Roca/Baía performance. Those are subsequent acceptance and
soak measurements.

## Run

Build `tests/e2e/Dockerfile.stack-tests`, `tests/e2e/Dockerfile.stack-worker` and
`tests/e2e/Dockerfile.stack-automation` using a task-specific Docker builder. The
worker build takes `QUALIFIED_INGESTION_BASE`, an existing native ingestion image
with its pinned OCR/model dependencies. Use `topomare-guarded-build` on hosts
where it is installed and declare expected growth. Retain exact image IDs and
remove only the task's builder/cache after the run.

Stage a credential-free Rockingest source snapshot and the matching Platform
source (`SOURCE/platform`, or `--platform-source`). Source staging must be
readable by the native service UID. The host requires root, systemd and Docker;
the scheduler uses private queue, status, lock and transient unit names.
On an SELinux-enforcing host, label the task's dedicated source, output and
private fixture staging directories with `chcon -R -t container_file_t -l s0`.
The shared `s0` level allows successive isolated containers to read those files;
copied private MCS labels can otherwise make existing files appear unavailable.
Apply this only to the disposable staging trees, with enforcement still enabled.
Then run:

```sh
sudo python3 scripts/qualification/run-stack-e2e.py \
  --phase all --source "$SOURCE" --platform-source "$PLATFORM_SOURCE" \
  --fixture-scale soak --retained-fixtures "$PRIVATE_PDF_DIRECTORY" \
  --tests-image "$TESTS_IMAGE" --worker-image "$WORKER_TEST_IMAGE" \
  --capture-image "$NATIVE_CAPTURE_IMAGE" \
  --automation-image "$MATCHING_AUTOMATION_IMAGE" \
  --gateway-image "$NATIVE_GATEWAY_IMAGE" --output "$RECEIPT_DIRECTORY"
```

The runner records source digests, actual image IDs, bounded check results,
whole-container memory peaks and exact resource ownership. Changing staged code
during a run invalidates it. Exit failure, missing required checks, skipped
database checks and partial phases cannot produce `qualifiedForSoak: true`.
The small `--fixture-scale smoke` and old `--legacy-controller` paths are
diagnostic only. Neither can qualify a soak. Missing any required failed-soak
scenario also fails the full gate; a successful worker exit alone is insufficient.
Running a duplicate stack on a busy host can leave insufficient memory for the
production reservations. `--diagnostic-host-reserve-mib 1024` permits a bounded
diagnostic profile while preserving worker limits and actual pressure sampling.
Every such receipt records the override and has `qualifiedForSoak: false`, even
if all scenarios pass. Use sufficient dedicated capacity for the default gate.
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
