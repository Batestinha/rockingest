# Daily native client release decision

The scheduled external updater uses the ordinary reviewed source/release path
and guarded build. It must not enable retired automatic ingestion or provider
roles, change routing, add accounts or spend, or bypass existing deployment
checks. A new published CLI is a candidate, not a commission. The pure
decision implementation does not run a model or deploy an image.

## Bounded metadata and observation

```sh
python ops/native-clients/native_client_drift.py resolve --pins ops/native-clients/pins.json \
  --latest-out NEW/latest.json --linux-out NEW/linux.json --now UTC_ISO
python ops/native-clients/native_client_drift.py observe --pins ops/native-clients/pins.json \
  --role host --now UTC_ISO
# In actual nominated engine/auto_patch runtime: same command with its role.
```

`resolve` reads only the official npm stable latest + exact version metadata,
the applicable Linux dependencies and the declared regular/runtime wrapper
dependencies. Output paths are new and write-once; no package downloading or
secret/account reads occur. A changed package identity/roster, downgrade, same
version with different tarball, unsupported dependency range or unavailable
metadata prevents an update. An unchanged release does not rewrite the pins
merely because it was observed again.

The control operator combines the actual local/host probe and the two exact
image runtime observations as:

```
{contract: "rockingest.native-client-observations.v1", observedAt,
 host: {providers: {openai: OBS, anthropic: OBS, google: OBS, xai: OBS}},
 images: {
  engine: {imageId, releaseCommit, pinsSha256, rolePinsSha256, providers: {...}},
  auto_patch: {imageId, releaseCommit, pinsSha256, rolePinsSha256, providers: {...}}
 }}
OBS = {versionStatus: "observed"|"not_installed"|"unavailable"|"unsupported",
       version: stableVersion|null, observedAt, modelsStatus:
       "observed"|"not_requested"|"unavailable"|"unsupported",
       models: [modelId...]|null, modelsObservedAt: UTC|null,
       accountRef: opaqueAccountHash|null, modelsSource, modelsComplete}
```

`imageId` is the independently observed exact runtime image digest;
`releaseCommit` is its actual release commit. Full pin digest or a role digest
computed from that image's actual immutable manifest is required; null means
not independently proven, never equal. Role digest is
`role_pin_sha(manifest, role)`; a Grok-only change need not rebuild the
three-provider automation role. The actual version executable probe uses a
fresh private HOME, isolated environment, dead proxy and `--version` only.
It does not claim model visibility. The authorized normal subscription client
or provider API catalog collector supplies the optional model observations
with the same actual account reference. Static provider documentation,
incomplete/truncated list, missing CLI, stale or mismatched account never
proves a model is hidden for the same account.

Separate **informational** host-versus-pipeline catalogue discrepancy:
`pipelineCatalogs` in observations binds the independent enabled roster
`accounts:[{accountRef,provider,accessType,roles}]` and every actual observed
catalogue `catalogs:[{role,accountRef,provider,accessType,source,checkedAt,models,complete:true}]`.
Do not infer the roster from successful reads. A fresh, complete subscription
client listing (or explicitly labelled `local_cache`, with subscription access type and unbound identity, or `subscription_client_cache`) on the
host can use null accountRef; a provider API list is compared only with API
access catalogues. A model missing from the union of **all** independently
listed enabled account/role catalogues of that provider/access type opens a
`catalogue-discrepancy:<provider>:<model>` signal. It carries identity confidence,
access type, source label, coverage counts, possible entitlement difference
and `clientPinCauseProven:false`. It is not evidence the pin caused the
difference, not routing authorization, not an automatic rebuild, and does
not block an otherwise valid client-only update. Missing, incomplete or stale
catalogues hold any existing signal without falsely clearing it; actual
visibility on any enabled account resolves it. The same-account native
visibility alarm remains separate; a cache does not prove same-account hiding. An established alert remains held rather than
silently disappearing when a later observation is unavailable.

```sh
python ops/native-clients/native_client_drift.py plan --pins PINS \
  --official-latest LATEST --official-linux LINUX --observations OBSERVATIONS \
  --control-dir CONTROL [--previous-state PREVIOUS] [--freeze FREEZE] --now UTC_ISO
```

Output is `rockingest.native-client-drift-decision.v1`, decision
`no_change|candidate_required|blocked|frozen`, exact pinSha256, liveRuntime,
affectedRoles, reasons, and nextState with stable per-signal firstSeen,
lastObservedAt and state. Persist append-only actual daily decision and next
state; do not re-open a resolved alert unless fresh evidence changes. On
candidate_required, `candidatePins` and `candidatePinsSha256` are exact source
proposal bytes (sorted JSON, indent 2, ending newline). Use an isolated new
normal source revision; no direct modification of active files or prior
immutable records. The source pin can advance only through the normal
qualified release. An observed host executable lag is reported independently,
not permission to replace a user's host CLI or assert a stronger model route.

Both intentional control markers `pause` and `freeze-promotions` are honored.
An optional actual formal freeze receipt
`rockingest.native-client-release-freeze.v1` binds status
active/completed/aborted, startedAt, deadlineAt exactly 48 hours later,
closedAt (null for active), cohortSha256, releaseSha256 and routingSha256.
The frozen period ends at its authoritative deadline or an authenticated
completion/abort; no manual reset or extra authorization is introduced.
Intentional separate operator pause remains respected.

## Independent normal qualification

```sh
python ops/native-clients/native_client_drift.py qualify --pins BASE_PINS \
  --candidate-pins CANDIDATE_PINS --observations LIVE_OBSERVATIONS \
  --qualification QUALIFICATION --authority INDEPENDENT_AUTHORITY \
  --authority-sha AUTHORITY_SHA256 --control-dir CONTROL [--freeze FREEZE] --now UTC_ISO
```

The independently configured authority cannot be produced by the candidate.
It is an exact protected `rockingest.native-client-qualification-authority.v1`
with generationSha256, policySha256, checkerSha256, runnerSha256, budgetSha256,
artifactRoot, checkerArtifact and runnerArtifact, cases, routes and
isolationChecks. Descriptors everywhere are `{path,sha256}`, exact bounded
ordinary files under the authority's separately protected artifact root;
the actual fixed checker/runner bytes must reopen. Cases list
`{id,inputSha256,referenceSha256,checks:[checkId...]}`.
Routes list
`{routeId,role,provider,accountRef,model,reasoningSettings,schemaSha256}`
for the actual commissioned accounts/configurations. Every changed role
requires its genuine fresh canary(s), not a static catalog or invented grant.

The qualification envelope `rockingest.native-client-candidate-qualification.v1`
binds assignmentDecision (`preserve_current` for a client-only update, or
explicit `compare_model` for fixed model comparison), baselinePinSha256, candidatePinSha256, authoritySha256, baselineRuntime,
candidateRuntime, candidateCommit, plan (exact prior candidate-required
decision descriptor), candidateObservations, benchmark (required only for compare_model), isolation (map role
to descriptor) and canaries (map routeId to descriptor). Runtime maps are
the exact actual image identity projections from plan/observe. No unrelated
role can be rebuilt or replaced by this decision.

A client-only update with the exact existing commissioned assignments
requires the real fresh image isolation/canary checks below, not a six-case
model benchmark. The result explicitly preserves the current assignment and
cannot authorize a model change. An independently registered stronger-model
comparison uses the common exact `compare_check_states` no-regression rule.

The fixed comparative report `rockingest.native-client-fixed-benchmark.v1`
binds generationSha256, policySha256, checkerSha256, runnerSha256,
budgetSha256, baselinePinSha256, candidatePinSha256, baselineRuntime,
candidateRuntime and cases. Each case repeats exact id,inputSha256,
referenceSha256 plus baseline and candidate objects:
`{result:{path,sha256},checks:[{id,status,evidence:{path,sha256}}]}`.
Every check evidence byte file and independent per-side checker result is
reopened. Side result contract
`rockingest.native-client-fixed-case-result.v1` binds caseId, side,
inputSha256, referenceSha256, generationSha256, checkerSha256, runnerSha256,
budgetSha256, pinSha256, runtime and checks
`[{id,status,evidenceSha256}]`. Status pass/fail/held/unmeasured is explicit.
The exact source, checker, runner and budget are unchanged; a status may
only stay unchanged or improve to an independently measured pass. An
incumbent pass may not disappear and no aggregate score can hide regressions.

Credential isolation receipts `rockingest.native-client-isolation.v1` bind
role,imageId,pinsSha256,checkerSha256,observedAt,controllerUid,childUid and
checks `[{id,status,evidence}]`, each passed and independently reopened.
The minimum stock test roster is in REQUIRED_ISOLATION_CHECKS (the existing
`workers/ingestion/tests/test_codex_environment.py` suite: actual distinct
unprivileged child cannot read controller file/proc environment; strict tool
profile, private auth modes, refresh account binding, reaper and environment
allowlist). Run in the actual isolated candidate image using synthetic
credential sentinel data and the normal child UID; skipped tests are not a
pass. The exact CLI offline startup test and network-disabled final runtime
artifact/version verification are additional ordinary build requirements.

Commissioning proof `rockingest.native-client-commissioning.v1` repeats the
full route, imageId,pinsSha256,policySha256,observedAt, vision,structured,
sourceFree,passed,attemptId,jobId,inputSha256,nativeResponseSha256,receiptSha256,
nativeReceipt and request descriptors. Native receipt must reopen and match
the real attempt, provider/model/account/route/response digest. The actual
canary request witness binds inputSha256 and schemaSha256. A real stock native
call through the authorized unchanged account is required, not an offline
startup or a synthetic provider. No attempt can be shared across routes.

Qualification returns qualified only after the applicable evidence, actual
fresh image identity, isolation and same-account schema+vision canaries;
for explicit model comparison the same fixed no-regression comparison is
additionally required. Otherwise blocked/frozen. The package gate still
returns preserve_current; normal independently qualified model routing owns
any separately authorized assignment change. The normal
guarded release and rollback still own actual activation. A build/test/CLI
version alone never qualifies a runtime.

Portable policy tests:
`cd ops/native-clients && python -m unittest -q test_native_client_drift`.
