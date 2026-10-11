# Rockingest stack qualification

Run this gate before restarting a soak. All application and test execution is
containerized; the Python entry point only orchestrates Docker and isolated
native host scheduler/executor services. Each run creates
empty databases and private networks with no host ports, production credentials,
production state mounts or container access to the Docker socket.

The independent scheduler replay uses the failed soak's workload shape: 121 web
pages, a 20-page initial topo and six linked PDFs (57, 13, 8, 7, 16 and 2 pages). An
irrelevant botanical download and duplicate topo link exercise admission and
deduplication. Printed routes and grades have independent expected values.
The four exact retained PDFs listed in `tests/e2e/soak-inputs.json` separately
exercise real preparation, all 98 pages of extraction, evidence presentation and repair. Their hashes are mandatory; binary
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
| Cabo stalled at 27/121 while Baía stayed at 0/20 | Native pending-work discovery, durable queue, admission, executor and workers; replay the retained 27-page observation against the watchdog; separately suppress live web discovery, release it and require automatic continuation at production quanta |
| Capacity-gated discovery and RockDev starvation | Discover before memory admission opens; continuously ready competing work; native scheduler replay must drain both backlogs. Negative controls restore the old 3 GiB reservation and suppress discovery and must fail completion |
| Large scan monopolized preparation | Prepare the exact 97,868,435-byte, 57-page guide alongside Baía, Ursa and Espinhaço; a smaller file must finish after the large guide makes durable progress and before it completes; persist checkpoints across bounded quanta |
| False PDF text-layer failures | Seed the historical failed validation version for the exact Ursa and Espinhaço inputs; current native scheduling must repair them without a manual retry or fabricated success |
| Pressure pauses and process/deployment interruptions | Three admission pressure pulses with no new launches while closed, steady 3% I/O below the normal 10% admission ceiling, SIGTERM during preparation, API and scheduler restarts, and hard executor loss; require durable continuation and final zero work, preserving the separate emergency recovery gate |
| Native launch/completion failures | Resolve the actual production Compose overlays, race scheduler/executor archival of the same request, and invoke topo matching with the native candidate controller's job identity |
| One application's pending-work probe fails | Keep its durable requests closed while healthy Rockingest runs through normal admission; clear the fault and require native RockDev completion. Both proofs are mandatory |
| Provider failures hidden by an already-finished source | Missing-account blocker before commissioning; native vision canaries; 429, 503, malformed and authentication failures while sources remain incomplete; require subsequent automatic completion |
| Missing highlights and opaque progress | Real browser checks PDF/web selection highlights, captured/extracted/verified/presentation/review counters, external blockers and indented children on desktop and mobile |
| Heartbeats hid stalls; timing and interruption accounting | Restart-safe per-source watchdog and accounting replays; other-stage activity cannot reset extraction age, downtime is deduplicated, and only human review can remain at completion |

The scheduler replay advances an observation clock for long starvation cases;
the stack runs real processes and leases. Test adapters isolate names, paths and
external services. They do not call worker stages to advance the default run.
Executors and their worker containers share exact run-owned lane slices. The
scheduler case verifies kernel membership and memory accounting for both lanes;
retained PDFs require the heavy-lane proof. Private lane and aggregate cgroups
retain the native host's memory, swap, CPU and I/O policies. Cleanup retires
their exact slices and recorded runtime unit files.
Capacity injections can only make real host admission stricter. All native cases
preserve the reviewed profile's memory, quantum and timeout values (120-second
extraction/preparation quanta in the current profile). The
old 30-second override forced one page per extraction launch because it matched
the worker's shutdown margin. It is removed. The exact 27/121 negative control
uses a projected, provenance-hashed observation from a prior native run; the
read-only watchdog clock advances without spending thirty minutes trying to
land a live worker on one exact page. Live suppression/resumption is a separate
scheduler assertion; no worker is launched manually. Retained real PDFs qualify
preparation, not AI extraction quality or full ingestion of those real documents.

The full replay also exposed a coastal PDF waiting fifteen minutes for its
final preparation step while other files progressed. Short preparation steps
now share an allocation only while another complete atomic assembly and its
shutdown margin fit the original timeout. Every file still uses a fresh
offline process. PDF extraction rotates after a completed page when another
source is queued, and all source turns share the original allocation deadline.
Fast review units can share an admission, bounded by 128 units and a 120-second
soft window; one slow unit retains its native provider deadline and then
returns the slot. These changes do not relax the per-source watchdog, overall
scenario deadlines, memory limits, or competing RockDev work.

Source verification also shares fast immutable passes within a 128-pass,
120-second soft window and one original provider deadline. Each saved pass
rotates behind other ready sources; slow passes, provider waits and failures
return the allocation. A native database regression first reproduces the old
one-pass allocation, then requires a smaller source to finish between a larger
source's passes. Staging time reduces the remaining provider timeout. The
scheduler case requires observed multi-pass allocations as well as final zero
work, so an idle exit or a unit test alone cannot qualify this behavior.

Final candidate reviews and targeted repairs alternate using durable dispatch
receipts. A continuing review backlog cannot postpone eligible source matching.
Their native worker shares fast jobs within the same 32-job, 120-second soft
window and original provider deadline; evidence staging consumes that deadline.
Each current final job also has a progress deadline starting when its required
page evidence becomes available. Completed pages, another job's success, and
changing queue counts cannot hide an overdue final check. Database regressions
cover dispatch across worker restarts, unavailable evidence/providers and this
progress warning; the scheduler case requires observed multi-job allocations
and zero remaining automated work.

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

## Independent cases and results

`--phase all` runs six cases sequentially, each with its own disposable resources.
Stack cases have separate empty databases, private networks, evidence stores and
native schedulers. A case failure is retained and the next case still runs after
cleanup.

Each stack uses a private copy of the installed native scheduler service and
the versioned Platform timer. The 15-second inactivity interval, timer accuracy and service
hardening are verified before work starts; a two-second test dispatch loop is
not equivalent. The sole permitted timer-policy difference replaces the boot
trigger with a one-second activation trigger so stop/start can recover after
systemd discards an inactive service. Its exact source and rendered digest are
recorded separately from the installed policy; deployment must install those
qualified bytes. Restart checks require a new observation after restart.
Unit identities and deployment paths are private to each case. Cleanup stops
the timer before its service and workers, then retires the exact owned files.
The required `native-scheduler-timer` receipt prevents an accelerated controller
from silently qualifying. Admission snapshots use production's 120-second
freshness contract; the 60-second unknown-observation allowance, 900-second
capacity allowance, per-source stall limit and scenario deadlines are unchanged.
The executor-loss recovery check has a separate 360-second wall deadline.
Brief CPU, memory or I/O waits consume that window and remain visible in its
receipt; they neither add time nor cause an immediate failure. A recovered
claim observed at or after the deadline cannot pass. The regression executes
the retained-case recovery path across an I/O wait and checks the exact cutoff.

| Case | Scope |
| --- | --- |
| `contracts` | Types, application contracts, scheduler regressions, suite-oracle tests and retained 27-page watchdog replay |
| `database` | Migrations, roles, PostgreSQL integration and export boundaries; mandatory checks cannot skip |
| `journey` | Small native climbing cohort through zero work, PDF/web highlighting, browser approval, delivery and restore |
| `providers` | Separate small cohort; visible missing accounts, canaries, then 429/503/malformed/authentication faults before source completion and recovery to zero work |
| `scheduler` | 244-page workload with competing RockDev work, closed admission, SIGTERM, API/scheduler restarts, pressure pulses, discovery suppression/resumption and zero work |
| `retained-pdfs` | Four exact retained inputs, historical validator failures, preparation fairness, executor loss, all 98 pages extracted and presented; missing providers stay visible |

To diagnose one case, add `--phase stack --scenario providers` (or `journey`,
`scheduler`, `retained-pdfs`). `--phase unit` and `--phase database` run the first
two cases separately. `--phase stack --scenario all` runs all four stack cases.
These partial runs never qualify a soak. `--fixture-scale smoke` reduces only
the scheduler workload and also prevents full qualification. Small cohorts in
the journey/provider cases are intentional: workload size is qualified by the
separate scheduler case. Missing private PDF inputs fail their own case.

The database case also starts the compiled candidate-review worker with only
its own settings and restricted database credential. It must return a native
idle result on an empty queue without API origins or mutation credentials.
Shared fixture settings cannot conceal a production worker startup failure.

The suite's `receipt.json` records every case, its receipt path, required checks
and result. Qualification requires all six cases and their exact required
checks, identical source digests and image IDs, unchanged source snapshots,
normal host policy, native controllers, and completed resource cleanup. A
successful process exit, a union of old partial receipts, a held failed stack or
a missing check cannot qualify. Intermediate receipts never claim success.

A complete fixture suite sets `qualifiedForLiveVerification`, not
`qualifiedForSoak`. The final gate also requires a fresh native observation of
the same source revision on the current host (at most 8 GiB, unchanged 1536 MiB
reserve, RockDev enabled), successful real-provider calls, both original root
inputs and zero automated work across the roots and their children. Run
`sudo python3 scripts/qualification/qualify-live.py --suite RECEIPT --since DEPLOYMENT_UTC --output LIVE_RECEIPT`
on the live host. It checks the deployed image revisions and installed scheduler,
collects a read-only native observation inside the API container, and applies
`scenario_suite.qualify_live_completion`. Credentials never leave their normal
consumer. A failed completion gate retains its observation and exits nonzero.
A provider fixture cannot certify real document semantics.

PDF model phases have immutable, source-bound checkpoints. The 1536 MiB PDF
worker runs layout, accurate tables and OCR in separate processes; completed
phases survive a work quantum or process loss. A model-free fork server imports
the common libraries and the pinned layout/table implementation classes once;
every model still loads its weights and runs in a fresh child. This keeps lazy
PyTorch/transformer initialization out of successive page phases. Cold server
startup consumes the original phase deadline, and each child's process group
is reaped on success, failure or timeout. Preparation also uses 1536 MiB,
with its 1 GiB tmpfs charged to that cap; evidence presentation uses 768 MiB.
After its last new OCR page, preparation yields and replays saved page receipts
in a fresh process, so PDF assembly does not retain the OCR models in memory.
Assembly preserves already-admitted narrow glyphs that the renderer's generic
OCR heuristic would otherwise drop. Native conversion tests require exact
characters and unchanged page pixels; other OCR inputs retain the heuristic.
Known PDF page totals remain visible during validation by reading the immutable
preparation receipt for the same input and recipe, without claiming preparation is complete.
Failed text layers become eligible once after an assembly-version change.
Qualify preparation, assembly and extraction against the retained corpus before changing the
live host profile. `tests/e2e/pdf_stage_qualification.py` checks all 98 pages
under the PDF limit, verifies warm checkpoint reuse and records output hashes
for comparison with the original pipeline.

PDF extraction admits new phases until its 120-second soft quantum expires.
An admitted phase saves its immutable checkpoint before yielding; its timeout
still uses the original hard execution limit and shutdown reserve. The minimum
20-second phase-start window is checked against that hard limit. Subtracting it
from the soft quantum as well discarded usable time in every allocation and
added cold starts and scheduler waits. Regressions cover work in the final ten
seconds, a phase crossing the soft boundary, checkpoint continuation, and refusal
to start after the soft deadline or without hard-limit headroom.

Preparation interrupted during a claimed allocation retains its next source
turn after returning to the queue. The next claim consumes that recovery marker;
a normal completed checkpoint rotates behind other waiting sources. Database
tests send real SIGTERM and SIGKILL signals and preserve live-owner exclusion.
The scheduler charges interrupted execution time, but a failed, deferred or idle
allocation does not count as completed stage service. The retained-PDF case
requires recovery within the existing deadline after native executor loss.

A failed application probe leaves the shared admission snapshot partial.
Fresh running Rockingest work, or explicit decisions for all its target queues,
remain observable. Missing or failed target discovery stays unknown; it never
receives capacity credit. The scheduler scenario requires both isolated healthy
application progress and the failed application's recovery before qualification.

The scheduler replay includes a continuously ready older preparation backlog
and a later website queue. It requires web extraction to advance beyond 27
pages while preparation and RockDev keep receiving service; aggregate activity
in another stage cannot satisfy that check. A second replay keeps Rockingest's
foreground ingestion and RockDev's background work continuously ready while
requiring multiple provider canaries to run. The foreground burst is counted
per application, so RockDev cannot consume Rockingest's background turn.
Recently serviced old queues must not report capacity starvation merely because
their original source timestamps are old.

The admission snapshot carries bounded, durable capacity intervals for each
worker. Source stall clocks deduct only fresh, measured intervals shared by
every relevant worker; stale or missing observations earn no credit. Regression
coverage replays the native evidence stall at 902 wall seconds but only 693
eligible seconds, and still rejects a true 15-minute eligible stall. Newly
available verification or presentation work starts its clock when it becomes
eligible, without inheriting the age of a previously drained queue.
For pages whose images span extraction quanta, the first complete asset-set
receipt establishes review eligibility. Replaying that receipt cannot reset
the clock; presentation remains independently eligible from the saved page.

OCR retry coverage replays the exact pixel geometry of Praia da Ursa page 5.
Retries use the saved integer crop, then verify its original digest and
transform; normalized-coordinate roundoff cannot enlarge the crop. A failed
retry remains an outstanding defect until the latest adjudication resolves
that same region and digest. The historical failure record remains immutable.

Connection-check workers drain ready configurations within the existing
180-second quantum, with at most 32 sequential checks and a shrinking timeout
for each provider call. They stop on an empty queue or insufficient remaining
time. Account leases, credential revisions and retry deadlines still govern
each claim, and failures remain visible even when another account succeeds.
The stress case must drain its ten canaries within the original deadline;
one successful check does not satisfy that gate.

Every native wait records wall seconds, eligible seconds, capacity-wait seconds,
capacity reasons, limits and failure classification. Only a fresh scheduler
observation proving that all relevant work is capacity-gated receives the
separate capacity allowance (normally at most 900 seconds per wait). An active
worker, `lane_busy`, provider cooldown, mixed/unknown reasons or another app's
resource wait does not stop the eligible clock. Unknown observations are bounded
to 60 cumulative seconds. Exhausted capacity is `environment_capacity_timeout`;
exhausted eligible time is `progress_deadline`. Neither passes. The total wall
bound is the sum of the two allowances. These eligible seconds are a test budget,
not the soak's active elapsed time: queue and provider waits remain part of soak
active time.

Whole-pipeline waits include every Rockingest scheduler activity. Targeted waits
use the native activity key: connection checks, web capture, guide processing
or content review. A running canary or crawler cannot disappear from accounting
because it uses a different activity from extraction.

The shared per-source oracle tracks durable preparation checkpoints and page
counts across wait phases. Heartbeats, another source's progress and another
stage's progress cannot reset its 15-minute eligible stall deadline. Lost page
counts/checkpoints fail immediately. Page completions and remaining review jobs
have separate counter identities and deadlines even when they share a displayed
stage name. Source verification exposes the current job's immutable model-pass
count in the UI and oracle; a saved pass advances that stage even while one
verification job remains. Heartbeats and replayed passes do not extend its
deadline, and partial passes never count as full ingestion.
Unexpected product defect reports fail
before even a true completion predicate can pass. Injected provider and old
validator errors have exact source/stage/code expectations with finite expiry;
`durable_progress_stalled` can never be allowlisted. The retained-PDF case scopes
this oracle to preparation, extraction and evidence presentation; real-provider
review completion is required by the subsequent live qualification gate.
The other native cases cover all stages and require zero queued,
active or blocked technical jobs, complete counters and no outstanding issues.
The parent's linked-file count is a completion dependency: each observed child
is watched for durable progress in its own stages. Missing children or a parent
that still waits after its children complete remain unexplained obligations.

Review, delivery and restore assertions run independently once their genuine
zero-work prerequisite is satisfied. They are not fabricated when ingestion
fails. A failed browser check is retained while the remaining eligible checks
still execute. A timeout stops its exact owned check container. Every case
cleans its resources on failure, including source-integrity failures.

The runner records actual image IDs and whole-container memory peaks. The tests
image must contain matching compiled core/web assets; the gate verifies baked
build inputs before accepting them. Reuse compatible dependency images when
only orchestration or mounted worker/test source changes.

`--diagnostic-host-reserve-mib 1024` remains available for bounded diagnosis and
always prevents qualification. Host protection remains enabled. The old
`--legacy-controller` and `--keep-failed` options are restricted to explicit
single-case diagnostics; multi-case qualification requires native dispatch and
automatic cleanup. End a diagnostic hold through `Stack.cleanup()` using its
recorded resource list. Never clean another task's resources.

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
