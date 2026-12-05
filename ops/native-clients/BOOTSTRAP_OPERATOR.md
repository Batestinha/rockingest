# First-release daily controller (known-good old engine)
The daily updater is a **host** service. Its initial installation need not
claim that the candidate app is active. In the 2026-12-05 transition the active
88e7c262 engine and disabled automation reference remain unchanged; the BBA
engine artifact is independently qualified, but automation and live assigned
canaries are not yet complete. BBA is not installed by this command.

Use a clean, reviewed, root-owned checkout of this controller at exactly
`/opt/topomare/rockingest/native-client-controller` (not a symlink, no build).
It may equal a later active source, but is independently retained during this
transition. Keep the existing stock daily config
`/etc/topomare/rockingest/native-clients.json` with its ordinary dedicated
sourceCheckout, controlDir, and registered benchmark manifest. No producer
credential or publisher private key is copied into this checkout.
The distinct protected bootstrap manifest is root-owned mode 0400, exact
SHA-256 on the command line. Format (values of PATH/COMMIT/TREE/CONFIG_SHA
are those independently verified on the actual host):
```json
{
  "contract": "rockingest.native-client-bootstrap.v1",
  "controllerCommit": "COMMIT",
  "controllerTree": "TREE",
  "stockConfigSha256": "CONFIG_SHA",
  "engineRoleSha256": "eb2809e4fee7febdd24fe47c55e4787da1babf34997aba10b9f97dcef10c1e0a",
  "engineIsolationSha256": "048814e06a1a3b537a55423ff43f851f4fac72f44cf2a7e68013d48253659fec",
  "probe": {
    "path": "/PATH/d50-metadata-probe.py",
    "sha256": "e3fa94bf6bb27598d9ace103f6f949b9dbb74f15fd4f79e03640b0712974f09a"
  },
  "releaseOperator": {
    "path": "/srv/topomare-hot/staging/rk-native-registry-lookup-4c3448d81713/bootstrap-trusted-registry.py",
    "sha256": "ccb478d09a469554c305403c1184c12e2ee5a73d8252aaae436b87b71e972155"
  }
}
```
The probe is the retained actual hosted-fallback qualification tool. The release
operator is the proven mTLS registry transport wrapper, which independently
reopens its stock original SHA256SUMS-v3 and every original file; the controller
also pins its sibling registry-lookup.py (2e2b125e626503ab6468c554f5c9527d1c7db7bf6680c63c7c9e0470d05a87b5).
No unauthenticated buildx registry lookup is used. The BBA stage and plan bytes are
unchanged. These engine role/isolation/probe hashes are from the real
47559146545-1 hosted artifact admission, not fixtures.

## Canonical workstation relay
Update only the ordinary installed Fedora user relay script to this reviewed
`board-relay.py`, preserving its existing service, state dir/inbox and
credentials. The trusted Strongsidecar endpoint is now
`/opt/topomare/rockingest/native-client-controller/ops/native-clients/board-relay.py`.
It remains there even when the app changes. Copy the exact script to
`~/.local/libexec/topomare-native-client-board-relay.py` mode 0755, verify
its hash on both sides, then `systemctl --user daemon-reload` and
`systemctl --user enable --now topomare-native-client-board-relay.service`.
Use existing ordinary Fedora login/startup or already commissioned user
lingering; if not commissioned, do not falsely report unattended relay.
The script still uses strict existing SSH identity and known_hosts, one
root-owned durable broker inbox, and the real flocked workstation board.

After ensuring no existing updater service is executing, run as root:
```sh
B=/opt/topomare/rockingest/native-client-controller/ops/native-clients/bootstrap-update.py
M=/etc/topomare/rockingest/native-client-bootstrap.json
# Independently compare checksum to approved receipt before executing.
H=$(sha256sum "$M" | cut -d' ' -f1)
python3 -B "$B" board-check --manifest "$M" --manifest-sha "$H"
python3 -B "$B" install --manifest "$M" --manifest-sha "$H" --enable
systemctl is-enabled topomare-rockingest-native-client-update.timer
systemctl list-timers topomare-rockingest-native-client-update.timer
systemctl start topomare-rockingest-native-client-update.service
```
The real board acquire and release receipts share the same attempt ID; the
released line gains an explicit outcome and therefore a new digest. Both are retained under `/var/lib/topomare/rockingest/native-clients/bootstrap`.
Do not claim relay operational if either receipt is absent. This installs
only the existing named daily timer/oneshot; the same single-flight lock
prevents two schedules. The existing 04:00 UTC timer, 30m jitter and
persistent scheduling are unchanged. Do not use a timer restart to redeem
quota. An ordinary manual service start is another source-free check only.

## Behavior and holds
Each unfrozen tick confirms exact actual old engine ID/current source, BBA
candidate source/tree and pins, obtains fresh official package metadata and
reads live public main. Different main or official pin identity is an
actionable blocked state, never blind promotion. It reads actual Fedora
model visibility without claiming same-account identity; candidate visibility
comes from the authenticated isolated actual engine d50 zero-turn probe. The
old active image identity is distinct; the normal stock complete
account-bound model/list path reads that exact live image with the same
registered credential generation after the candidate probe. Exact fresh
missing-model signals are published only if both authenticated catalogues
are available; old-role refusal is an explicit availability hold, not a false
missing-model assertion. Private scan evidence contains both actual catalogues,
exact candidate model IDs, and authentic quota windows. On 96% weekly use with reset 2026-12-12
09:00:19Z, the 30% reserve is not satisfied; no model turn occurs. Every tick
checks again rather than treating the reset date as a permission or a dead
generation. A fresh lower measured quota alone can unblock.

The same exact stage still requires both stock qualified role receipts,
ordinary isolation proof, actual route canaries on current assigned roles
and exact independent stock packaging/promotion/rollback. The bootstrap
does not repeat a canceled cold automation build or fabricate its receipt.
Once that package is genuinely supplied, it may continue through stock
qualification and promotion. Client-only disposition preserves every
assignment, does not claim a stronger-model benchmark. The stock explicit initial client-only disposition is validated by the same
release checker and cannot carry an assignment change. The regular scheduled
comparator handles stronger models after the new controller runtime is live.
The complete current registry and both applicable roles are rechecked by the
actual route tool and normal release gate; a d50 metadata result is never a
canary permit for an unmetered route. No automatic processing unit resumes.

A route zero-dispatch refusal is retryable only with settled stock receipt,
no intent/native receipt on **any** scoped route and an exact account/role/
settings-bound quota reserve failure. It retains the attempt and opens a
new scoped attempt on a later fresh actual reserve observation. The same exact zero-dispatch quota classifier is also used by the normal
future-package updater. It retains a generation-specific receipt instead of
permanently refusing that generation; any later package attempt is preceded
by a real zero-turn current-engine quota preflight on all exact assigned
subscription routes. No new package attempt is opened while reserve is held.
Each actual host role owns the shared board and kernel heavy lane until its
peer settles; board heartbeat or pressure closes admission by a pause marker
without killing an in-flight paid response. Partial spend, ambiguous native
intent, unconfirmed peer cleanup, and stale passed native evidence remain held; no new budget or repeat is inferred. On a fully
settled promotion and failed normal verification, the ordinary stock rollback
is used. An unknown activation is independently read back; never a repeated
unattributed activation. The dormant historical automation reference is
not represented as a runnable rollback image.

Public status is the same canonical workload-summary JSON and durable
status, with the standard blocked reason/codes. Additional private scan and
quota/visibility details are in bootstrap/status.json and exact scan dirs.
Old API/web versions may not expose the status; systemd and the genuine
host workload summary remain the interim channel, not a claim of deployed
admin UI. Do not delete pending attempt or stage evidence.

After actual full follow-on deployment, the ordinary updater can take over
when its root-owned active code matches the reviewed controller modules
and authenticated public main (otherwise explicit hold). The normal active
source `install-timer.py` may restore the ordinary service ExecStart with
the same names and same state root, once actual runtime, registered
benchmark, publisher, monitor and relay have been independently verified.
Keep the stable relay controller directory or deliberately rebind both sides
of the single relay at a verified boundary; no competing daemon.

## Automatic admitted predecessor -> successor (optional, additive grant)

A fresh official release while the first native package is still unqualified
must **not stop catalogue/usage observations**. If newer official pins exist,
the first admitted BBA package remains a staged predecessor, not the latest
qualified generation. It can activate only with its actual two-role package,
isolation, current native canaries, reserve, and unchanged public main; the
separately approved successor grant below is required before promoting an
already superseded first package. Without the grant the original manifest
works, reports the new official versions and current authentic quota, and holds
when the reserve clears instead of activating an obsolete unchained release.

The optional protected manifest field is:

```json
"followOn": {
  "targetCommit": "EXACT_REVIEWED_FINAL_CONTROLLER_COMMIT",
  "targetTree": "EXACT_REVIEWED_FINAL_CONTROLLER_TREE",
  "source": "/ABSOLUTE/DEDICATED/NORMAL/RELEASE/CHECKOUT",
  "operatorDir": "/ABSOLUTE/ROOT-OWNED/R5-OPERATOR-DIRECTORY",
  "capsule": "/ABSOLUTE/ROOT-OWNED/R5-OPERATOR-DIRECTORY/release-TARGET12",
  "manifestSha256": "ACTUAL_MATERIALIZED_R5_TARGET_MANIFEST_SHA256",
  "benchmarkManifestSha256": "ACTUAL_REGISTERED_V4.4_HOST_MANIFEST_SHA256"
}
```

This grant is installed **after** the actual reviewed final controller source
is fixed; it is not embedded in that commit. Target commit/tree must equal the
controller commit/tree, source must be the dedicated normal updater
sourceCheckout at a clean local main alias of that exact target, be a
descendant of BBA and have the official origin. No push is needed to stage it.
Use the existing R5 local materializer with the exact independently reviewed
compiled inputs and immutable original R4 base capsule. This docs addition is
not proof of an actual package or registered corpus; supply their actual pins.
Use the existing real normal registered V4.4 manifest from the protected v4
root; retained historical per-case receipts and independent refs are unchanged.
The granted operator's four source files (R5, R4, prior dynamic driver and live
invariants) are independently hard-pinned by `bootstrap-successor.py`.

The existing bootstrap service can be commissioned before this grant. Replace
its exact root-owned controller checkout at a quiescent boundary, verify new
clean commit/tree; replace the protected manifest and record both old/new
digests. The normal installer recognizes only the exact previous bootstrap
unit generated for the same manifest path. Use `install --previous-manifest-sha
OLD_ACTUAL_PIN --manifest ... --manifest-sha NEW_ACTUAL_PIN --enable` after
verifying the service is inactive; no new timer is introduced. The stable
Fedora relay endpoint and inbox remain the same.

After a real BBA activation the same oneshot releases the old freeze lease,
runs the actual R5 plan binding the V10 active/qualification receipts, verifies
and retains the exact prior API, builds and checks both new runtime roles via
the stock guard, qualifies immutable role references and rollback, rechecks
actual BBA current status, and only then publishes approved source by the
ordinary repo-specific authenticated fast-forward CAS (current remote main
must be BBA, or the exact previously-attributed published target). A changed
unrelated main holds. Existing completed stock phase receipts are reused, no
uncertain stage is repeated. A genuine no-effect pressure refusal can resume;
a canceled/unknown build with mutation markers remains held rather than
assuming a clean retry.

The R5 compatibility shim does not report a fictitious inactive timer:
it proves the actual canonical activating oneshot's parent PID, exact
root-owned unit bytes, exact manifest identity and process cgroup; during
activation and any verified rollback this same service owns the transition.
Only the existing unit idle gate receives this exact alternative. It continues
to use stock R5 role/guard/registry/rollback checks and inherited kernel
heavy-work lock on guarded build descendants. Original R5 artifacts remain
unchanged. After actual successor activation, stock status/metrics, qualified
role index and actual timer install must succeed. The stock installer replaces
the very same unit's ExecStart; the current process then hands off to the
ordinary active updater with the same single-flight lock, no competing
poller and no new inference authorization. An already superseding official
provider generation is handled by this normal installed updater rather than
pinning the initial version forever. A known failed post-activation readback
uses stock verified rollback; ambiguous activation, missing receipt or
unrelated main remains a visible hold. No automatic guide imports resume.
