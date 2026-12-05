# Daily native provider client updates

This is an external release-owned control operation. It does not start retired
import scheduling, automation, upload submission or owner writes. The four
clients use official resolver and installed runtime pins. Subsequent unattended
source diffs are restricted to ops/native-clients/pins.json. Initial installation
of this operator, monitor, engine settings command and installer is a normal
reviewed multi-role application release.

## Initial installation

Deploy the integrated code via normal signed direct release. Provision a
dedicated root-owned clean main checkout of the public Rockingest repository
(not the archived direct-current source, which is not a Git checkout):

    origin https://github.com/Batestinha/rockingest.git

The external publisher uses only the repository-specific key and pinned
known_hosts under /etc/topomare/rockingest/secrets/native-client-publisher/
with public Git read and fixed authenticated SSH destination. The key is
never mounted into a role, benchmark actor or canary.

Install the real Fedora board relay and confirm acknowledged acquire/release.
Configure root-owned mode 0600 /etc/topomare/rockingest/native-clients.json:

    {
      "contract": "rockingest.native-client-updater.v1",
      "sourceCheckout": "/var/lib/topomare/rockingest/native-clients/main",
      "controlDir": "/var/lib/topomare/rockingest/automation",
      "benchmarkManifest": "/etc/topomare/rockingest/native-client-benchmark.json"
    }

Use the actual existing control directory, not an empty replacement. After
independent source/package/route verification, initial explicit installation:

    cd /opt/topomare/rockingest/direct-current
    python3 ops/native-clients/install-timer.py --config-sha256 "$(sha256sum /etc/topomare/rockingest/native-clients.json | cut -d' ' -f1)" --enable
    systemctl status topomare-rockingest-native-client-update.timer

The timer runs daily 04:00 UTC with 30m jitter, persistent across reboot.
Subsequent ordinary reviewed direct releases refresh the unit but cannot
enable an uncommissioned timer. The operator is single-flight and observes
real PostgreSQL freeze and ordinary controls. A current deployment mismatch,
absent account, missing board, unfamiliar client output, pressure, auth
failure, changed main, or unmatched native dispatch is a visible refusal.
No choosing a different account to circumvent quota, or redeeming resets.
Pin-only source publication is genuine fast-forward compare-and-swap after
independent evidence; no blind force push.

Inspect authorized workspace GET /api/workspace/v1/native-clients,
rockingest_native_client_* monitoring metrics, and durable root status:

- /var/lib/topomare/rockingest/native-clients/status.json, drift-state.json,
  catalog-status.json, observations/* (actual per-day readings).
- /srv/topomare-hot/staging/rockingest-native-release-<identity> or
  rockingest-native-model-<identity>: exact observed and executed attempt.
- An intent without result is unsettled. active-attempt.json is deliberately
  retained across reboot if reservation, source publication, promotion or
  settings mutation remains ambiguous. Reconcile actual native, role or Git
  evidence through the normal authority before another attempt; do not remove
  merely because time passed.

The updater closes its own daily PostgreSQL fence after settled independent
qualification/refusal, before normal release. A manually opened 48-hour window
cannot be closed early; direct role activation checks it under the same host
lock. Unavailable PostgreSQL is not a clear freeze. freeze.py status reads
the actual indexed audit records.

Fresh catalogs are read for enabled and disabled registered credentialed
accounts without model turns. Official OpenAI subscription lists and API
metadata are distinguished from Claude Code authenticated zero-user-message
initialize aliases. Aliases are not exact selectable model entitlements.
Disabled accounts never enter native route selection, irrespective of
metadata. Unavailable account catalogues never become static model suggestions.
Workstation caches and actual pipeline observations from exact accounts are
separate; a different account is not proof of a hidden same-account model.

## Registered stronger-model study

Client-only releases retain previous commissioned routing if the stronger
runner is absent or comparison regresses. This is a visible pending
assignment, not successful stronger-model credit. The same daily updater
discovers candidates on unchanged client images; it does not repeat an
unchanged rejected model comparison every morning.

The separately installed root-owned rockingest.native-client-benchmark-runner.v1
manifest pins the following:

- runner and checker: separate trusted Python entrypoints, each absolute path
  and SHA-256. Only the checker receives protected reference material.
- corpus and cases: exact corpus and six frozen case-file SHA-256s
  (catalog-photo, source-number, grade-systems, approach-proof, legend-cliff,
  historical-sheet).
- budget: exact maxProviderCalls, maxCallsPerCase,
  maxConcurrentProviderCalls=1, paidApiCalls=0, minQuotaRemainingPercent>=30.
  Runner independently owns its actual durable native meter and quota reads.
- maxCaseSeconds: equal bounded per-arm opportunity. The package release
  requires fresh canary proof; a paired native allowance exceeding 18h is
  deferred instead of misrepresenting an older route as fresh.

The benchmark-qualify.py adapter invokes the real registered executable
methods select-discovery, select, run and separate check, with exact
manifest, case, selection, intent and evidence digests. It compares the
same inputs and complete individual check roster from distinct actual runs:
prior passed checks must remain passed, no new failed/held checks, no
regressing score. An aggregate equal score cannot exchange one protected
success for another. Fresh role canaries for the proposed model precede
actual model evaluation.

After an accepted independent comparison, the trusted engine-only settings
command reopens the exact account generation, current settings revision and
model-route receipts, uses ordinary change_routing and records dedicated
machine actor 69d3ee30-6377-5c08-8a60-c9e7c17e29a6 in the audit ledger.
No generic HTTP retirement bypass, owner or upload authority. All unrelated
routes, provider choices, fallback order, budgets and controls are retained.

## Locally tested

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="engine:workers/ingestion/src:workers/web_capture/src" python3 -m unittest discover -s ops/native-clients -p test_update.py -v

Deterministic tests cover ordinary settings-owner behavior, frozen role
identity, durable attempt markers, actual model-not-offered account partitions,
Claude alias-only metadata and independent comparison regressions. A separate
disposable local PostgreSQL smoke test executed the real freeze SQL against
the indexed production audit schema. Neither test grants native, release,
benchmark or real-host qualification. No model calls or production changes
were made by the implementer.
