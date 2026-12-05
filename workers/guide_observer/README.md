# Rockingest guide observer

The observer is an independent Python 3.11+ process. It polls the deterministic importer's scoped read API and commits each page and its cursor into its own SQLite file. The process can be stopped or paused independently. It uses no engine database, source mount, owner token, model provider or reference files.

## Configure the reader grant

On a deterministic qualification importer, point `ENGINE_GUIDE_OBSERVER_GRANT_FILE` at a private JSON file with a dedicated token and a separate server-only signing key. Generate each using independent random bytes. The process file named by `--token-file` contains only the value of `token`.

The grant accepts one or more explicit scopes.

| Key | Entries | Effect |
| --- | --- | --- |
| `editions` | `{"sourceId":"UUID","editionId":"UUID"}` | Pins exact registered editions and reports missing or superseded pins. |
| `sources` | Source UUIDs | Follows each source's current edition. |
| `originals` | Lowercase SHA-256 digests | Discovers a registered current sealed copy matching the digest. |
| `intakeActors` | Authenticated intake actor UUIDs | Discovers new top-level sources created by those actors, including uploads and URLs whose identities were unknown when armed. |

The file also has `"token"` (32–256 printable ASCII characters) and `"evidenceSigningKey"` (64 lowercase hexadecimal characters). Keep the signing key on the engine. Intake ownership uses the existing creator recorded on `sources.actor_id`, scoped to one importer instance. Rockingest has no tenant column. A duplicate registration does not transfer a different creator's source to an observer. The grant cannot open an unrelated source, and noncurrent editions cannot supply live evidence.

## Run and inspect

```sh
PYTHONPATH=workers/guide_observer/src python -B -m rockingest_guide_observer \
  --origin http://127.0.0.1:4105 --token-file /private/reader-token \
  --state /private/observer/holds.sqlite
```

`--once` issues one bounded poll turn. `--status` reads current overdue and stalled alarms without contacting the importer. `--poll-seconds`, `--timeout-seconds`, `--batch` and `--overdue-seconds` control polling. Fetch a specific evidence representation for an open hold with `--evidence HOLD_KEY EVIDENCE_ID`. The command writes the hash-checked bytes to stdout and reports rejected or obsolete handles as errors.

## Supervised qualification installation

The manifests start only explicitly selected roles. Use a private Compose project, already loaded local images, and the qualification reader network. Use cleartext HTTP only on loopback or a private qualification network. Use HTTPS for a routed origin. The scoped clients prohibit redirects and proxy inheritance.

| Files and profile | Running roles |
| --- | --- |
| [compose.yaml](compose.yaml), `guide-observer` | Read-only intake/hold observer |
| Also [compose.proposals.yaml](compose.proposals.yaml), `guide-proposals` | Observer, continuous proposal worker and native broker |
| Also [compose.marked.yaml](compose.marked.yaml), `guide-proposals` | Same roles with the separate marked endpoint and broker signing capability |

The primary file takes `GUIDE_OBSERVER_PROJECT`, `GUIDE_OBSERVER_PYTHON_IMAGE`, `GUIDE_OBSERVER_UID`, `GUIDE_OBSERVER_GID`, `GUIDE_OBSERVER_ORIGIN`, `GUIDE_OBSERVER_TOKEN_FILE`, `GUIDE_OBSERVER_STATE_DIR`, `GUIDE_OBSERVER_CONTROL_DIR` and `GUIDE_OBSERVER_NETWORK`. The chosen UID/GID must read the dedicated token and write the private sidecar state directory. Use an `intakeActors` grant for ordinary future registrations from an authorized actor. The engine retains the evidence signing key and issues the signed, per-representation read handles.

```sh
export PYTHONPATH=workers/guide_observer/src
python -B -m rockingest_guide_observer.supervision init --control "$GUIDE_OBSERVER_CONTROL_DIR"

docker compose -f workers/guide_observer/compose.yaml --profile guide-observer up -d
docker compose -f workers/guide_observer/compose.yaml \
  -f workers/guide_observer/compose.proposals.yaml --profile guide-proposals up -d
```

For proposals set `GUIDE_PROPOSAL_TOKEN_FILE`, `GUIDE_BROKER_NATIVE_IMAGE`, `GUIDE_BROKER_CONFIG_FILE`, `GUIDE_BROKER_COMMISSIONED_FILE`, `GUIDE_BROKER_NATIVE_CREDENTIAL_DIR`, `GUIDE_BROKER_STATE_DIR`, `GUIDE_BROKER_PROVIDER_NETWORK` and `GUIDE_BROKER_SECCOMP_PROFILE`. Use the pinned native-client engine image compatible with this candidate and the ordinary broker's dependencies. Compose mounts the exact broker module and observer package from this checkout read-only. Keep that checkout fixed while the roles run. Match the existing native controller boundary. Only the broker controller runs as container root with the five native-controller capabilities, and the native client runs as the distinct UID/GID 62010. Provision root-owned private broker state and credentials. Only the dedicated admitted native auth cache is writable for the existing rotation and renewal locks. Do not mount the application's connection store or duplicate an active rotating credential across independent stores. The provider network and seccomp policy must match the qualification host's authorized native-provider egress and confinement. Apply any required host-specific sandbox settings through the operator's approved private overlay. `GUIDE_BROKER_CPUS` defaults to one core. No role publishes a host port. Only the broker needs provider egress. The reader network must route to the scoped qualification peer.

Use these container paths in the broker's existing JSON.

| Key | Value |
| --- | --- |
| `token` | Same value as the proposal worker's dedicated token file |
| `feedOrigin` | Qualification reader's origin accessible from the broker |
| `feedTokenFile` | `/observer/reader-token` |
| `state` | `/broker/state/broker.sqlite` |
| `commissionedFile` | `/broker/commissioned.json` |
| `credentialDirectory` | `/broker/native-credentials` |

For marked mode add the third file before `--profile`, and set `GUIDE_MARKED_DELIVERY_ORIGIN`, `GUIDE_MARKED_DELIVERY_TOKEN_FILE` and `GUIDE_MARKED_BROKER_SIGNING_KEY_FILE`. The isolated engine needs `ROCKINGEST_DETERMINISTIC_IMPORTS=qualification`, its foreground qualification database and its existing `ENGINE_GUIDE_MARKED_GRANT_FILE`, with the exact broker signing key, the worker's separate delivery token, authorized provider/model/route tuples and authorized editions or intake actors. An engine still needs its ordinary source-import and assembly configuration. The overlay grants no marker access to the read-only observer. The broker can sign only evidence it actually reviewed through the established offer contract. Producer admission, ordinary assembly and owner review still apply. Leaving out the marked overlay keeps the proposal worker without a delivery token and the broker without its signing identity.

### Pause, drain and inspect

All three roles share one operator-owned control directory mounted read-only. Keep it on a local filesystem with working `flock`, make the directory searchable by the worker UID, and keep the initialized lock files in place. The status command reads the private role leases and last safe operation results. Use the existing observer status and proposal export for hold ages, exact admission reasons, provider receipts and marked owner status.

```sh
python -B -m rockingest_guide_observer.supervision status \
  --control "$GUIDE_OBSERVER_CONTROL_DIR" \
  --observer-state "$GUIDE_OBSERVER_STATE_DIR/holds.sqlite" \
  --broker-state "$GUIDE_BROKER_STATE_DIR/broker.sqlite"
python -B -m rockingest_guide_observer.supervision pause \
  --control "$GUIDE_OBSERVER_CONTROL_DIR" --deadline-seconds 300
python -B -m rockingest_guide_observer.supervision resume --control "$GUIDE_OBSERVER_CONTROL_DIR"

python -B -m rockingest_guide_observer --state "$GUIDE_OBSERVER_STATE_DIR/holds.sqlite" --status
python -B -m rockingest_guide_observer.proposals --state "$GUIDE_OBSERVER_STATE_DIR/holds.sqlite" --export
```

The operator should use each role's authorized state-directory access. `pause` closes new operations before waiting. A `drained` result means the broker has released its own native-call and journal lease even if its requester disappeared. The workers and importer stay running. A deadline exits nonzero and keeps the marker in place. Wait for a later `drained` result before reclaiming model capacity or stopping the sidecar. Process-local work outside this manifest, including engineering roles, is outside that proof unless it also uses the same operation lock. Dependencies need to stay available while draining.

Observer and proposal work retain their ordinary persisted cursor, first-seen observations, broker receipts and pending offer checks. Ambiguous interrupted native attempts and offers retain their existing audit and retry decisions. The broker's daily call limit, per-call deadline, fallback route limit and native canary still apply. A listening broker with no eligible commissioned route is a hold. A configured route has yet to demonstrate successful inference until its exact canary passes. Run the existing canary inside the running broker container with `docker compose … exec broker python -B -m rockingest_engine.guide_proposal_broker canary --control /observer/control`. Add `--line` for the separate geometry schema. This uses the same gate as ordinary calls. A blocked or pending owner offer does not prove a user-visible value.

## Read API

All requests use `X-Guide-Observer-Token` under `/guide-observer/v1`.

1. `GET /editions` lists only granted scope.
2. `GET /editions/{sourceId}/{editionId}/sections` lists current inventory IDs.
3. `GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/items` lists sector items, their current producer receipts, exact hold codes, and per-appearance status. `offset` and `limit` page each collection. Follow `nextOffset` with that collection's `snapshot`. A changed snapshot requires restarting the scan at offset zero.
4. `GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/evidence/{id}?item=…&snapshot=…` also requires the descriptor's `capability` in `X-Guide-Evidence-Capability`. The signed handle binds source, edition SHA, inventory, item, snapshot and locator. The route checks the current inventory and the selected climb's current acknowledged producer receipt before resolving the locator. The response includes `X-Evidence-Sha256`, `X-Evidence-Source-Sha256` and `X-Evidence-Representation`.

Evidence includes captured PDF text and page frames, archived website DOM excerpts, exact small images, verified crops and full-frame JPEG previews bounded to a 1280-pixel edge. A preview is an attributed derivative identified separately from the original. Historical inventory may lack a scoped locator or bytes. The API reports that condition rather than substituting another page or photo. The feed observes what the deterministic importer accounted for. It does not certify unmeasured source coverage or unpublished fields.

The local status also reports `sourceScopes`: up to 100 separately discovered source/edition scopes (with explicit total and truncation), including an edition with no sections yet. A complete output, capture or independent comparison is counted only for its current inventory and the appropriate completed snapshots. Historical or refreshing unresolved observations, a superseded/unavailable scope, and a current edition-level layout hold remain separate from current section success. `currentNeverAttempted` and `currentOverdueNeverAttempted` describe recorded attempts, not engineering leases or an inferred model charge. `proposalTargets` is unavailable before the separate proposal worker has initialized its own tables; a current target with a retained result does not imply an accepted owner field. A source with zero sections or an empty queue is not a completed qualification. The ordinary selection excludes a replaced inventory's older holds and queued targets before applying its bounded selection limit, without deleting their observations or history.

The local status `not_reported` means a complete newer inventory stopped reporting the hold. It is not a decision that the original concern was resolved. Partial scans, transient errors, edition rollover and unobserved scopes preserve prior holds and their ages. Evidence credentials are stored separately from observation and history JSON.

For archived PDFs, the first `/sections` page accepts `includeReaderStatus=true`. Its optional `readerStatus` has a separate snapshot and identifies a held `numbered_pdf` job during original reading even before a section inventory exists. The normal worker requests this extension automatically and reports open cases in `editionReaderHolds`. An empty native text layer and unavailable page bytes stay explicit. Signed reads from `/editions/{sourceId}/{editionId}/reader-evidence/{id}?item=…&snapshot=…` can return bounded representations of up to four sampled captured pages. The handle can only reopen its current edition, job and page binding. The worker's `--evidence` command supports these items.

An in-progress retry preserves the open hold and its age. A newer terminal job resolves it only when its current inventory has source entries on the exact reader basis. Publication remains a separate requirement. If the identical reason is already reported by a current section inventory, that inventory represents the hold. Engineering intake records the edition-level job and evidence without a geographic section. Such a record needs `independent_edition_selector_required` before the existing section-scoped engineering gate can dispatch it. This observation does not schedule a model reading or authorize a reader change.

## Independent source coverage and proposal review

`GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/coverage` follows the same scope, pagination and signed-evidence contract. It enumerates the archived table cells in column and captured pagination order, exact gallery titles and captions, scoped prose, and native PDF pages. It reports gallery entries whose original is missing or ambiguous. A ready sector can be inspected while source-wide capture remains open.

Website gallery evidence follows the importer's current sector association for separately registered companion captures. The parent edition and caption locators retain their own digests. A verified preview reports the archive that supplied the image in `originalProvenance` and `X-Evidence-Archive-Sha256`. Conflicting placements retain `originalVariants`, and available variants can be read separately under their signed `source-variant-preview` descriptors. Refresh coverage to renew an expired website evidence handle or to obtain a handle for a changed gallery.

An archived Wix rendition links the exact publisher object URL to the captured transformation URL and its raw byte digest. Review it through `source-rendition-preview`. A rendition alone leaves the original marked unavailable. Different transformation settings can coexist. Conflicting bytes for the same settings retain their individual previews and an ambiguous status.

Run the proposal broker separately from the importer and observer. Use the existing native-client image in an isolated runtime and include the observer package on its Python import path. The image's normal native-client credential isolation still applies. Mount only the broker configuration and state, its authorized importer read token, the commissioned settings projection, and the admitted provider credential directory. The observer and proposal runner never receive this directory or any account management credentials.

Set `GUIDE_PROPOSAL_BROKER_CONFIG_FILE` for the broker. Its private JSON file has the keys below.

```json
{
  "token": "<separately generated proposal token>",
  "feedOrigin": "http://reader:4105",
  "feedTokenFile": "/private/reader-token",
  "state": "/private/broker/broker.sqlite",
  "commissionedFile": "/private/commissioned.json",
  "credentialDirectory": "/private/native-credentials",
  "callSeconds": 120,
  "outputTokens": 2048,
  "dailyAttempts": 24
}
```

The admitted settings projection retains `connections` and `routing.tasks.topo_verification` from commissioned configuration, with credential paths written for the broker's isolated mount. It uses exact enabled, verified vision configurations and requires its own live image-plus-JSON canary. OpenAI and Claude are peers, subscriptions precede paid fallback, and Grok is last. Shared paid API routes remain held until a broker can reserve the account's existing monthly budget. This broker has a call limit and no shared-account spending authority. The model sees only the fixed prompt and bounded source excerpts or images. The broker exposes one proposal route. The commissioning, connection and settings files remain local.

```sh
python -B -m rockingest_engine.guide_proposal_broker canary
python -B -m rockingest_engine.guide_proposal_broker serve --host 0.0.0.0 --port 4115

PYTHONPATH=workers/guide_observer/src python -B -m rockingest_guide_observer.proposals \
  --state /private/observer/holds.sqlite \
  --feed-origin http://reader:4105 --feed-token-file /private/reader-token \
  --broker-origin http://broker:4115 --broker-token-file /private/proposal-token
```

The proposal worker shares only the observer's own SQLite state. Run it beside the observer for continuing intake. It retains a seeded sample of received entries without open holds and flags selected archived rows absent from the reader's inventory. One sector's missing evidence backs off without stopping others. The requested value is withheld from the prompt while the model can still read the selected source. A bounded image box remains a partial reading with the line pending.

Numbered historical legend and panel questions use a separate image-only native schema. The proposal cites exactly one signed whole-frame preview. It records a box for the complete printed legend row, or a heading box and a separate number box within one signed candidate area. A legible heading with unresolved number association can be recorded as partial. These boxes are locators for independent review. Printed association, physical parent, and line accuracy remain pending. The existing proposal export includes `historicalStrategy` and `checks.historicalLocations` alongside the ordinary primary image citation.

The broker commissions this schema as part of normal operation. An operator can also preflight it with the existing broker canary command and `--historical`, using the same supervised control directory. Keep the broker and proposal worker on the same package version for historical job-key agreement. The current strategy admits one successor to a retained pre-schema citation-format failure after reopening its exact source and passing the matching canary. The old attempt remains in both journals and exports. The new receipt links its predecessor, and malformed results under this strategy receive no same-schema retry.

Use the same proposal module with `--state … --export` to read results without contacting either service. `--after` and `--limit` page by the returned `nextAfter`. A record contains the natural subject and source scope in `case`, a decision/value or abstention, deterministic `checks`, exact evidence IDs and source/read-byte SHA-256 values, source spans or read-frame boxes, skips, and provider, route, attempt and canary provenance. Capture status counts include unretained originals. Exports exclude signed read handles and contain no reference answers, owner changes, or promotion decisions.

Frozen website sectors can supply separate location and original map-image inspection packets from an ordinary current sector inventory. Location uses only the independently bound named cliff and printed route. Each packet preserves signed publisher pages, the linked digital map and full-frame previews of captured image originals with separate acquisition digests. The broker requires every role before starting inference and rechecks the packet afterward. Results retain one observation per original and an explicit refusal to issue an owner mark. A missing original or a stale scope holds the review. The existing worker samples settled questions and uses the ordinary backlog for targeted work.

Commission these two read-only schemas separately with `canary --website-assessment websiteLocation` and `canary --website-assessment websiteGuideMapImage` under the same supervised control directory. An earlier inventory without signed page and authored-cliff scope inputs needs an ordinary reader replay before it can supply the packets.

The proposal runner also compares independent coverage and current acknowledged
output per sector. Keep the ordinary observer running against the same SQLite
ledger so it can refresh the output inventory. For comparison without a broker
or marked-delivery credentials, run the proposal module with `--review-only`,
`--state`, `--feed-origin` and `--feed-token-file`.

The comparison supports exact archived catalogue fields, explicitly numbered
pitch grades and explicitly stated pitch totals, independently inventoried catalogue rows, uniquely bound native
PDF literals and documentary placements backed by a retained photo and a unique
authored caption reference. Matching uses the scoped, acknowledged producer
record. Website rows with regenerated block numbers can use the same archived
page digest, exact DOM location and dataset row with a verified publisher identity.
A missing comparison or rejected model proposal leaves the relevant
reading unverified. A sector can make progress after both of its own snapshots
complete while other sectors are pending.

Acknowledged printed grade readings carry their source evidence separately from
the effective rating. A list of printed grades alone leaves pitch order and
pitch count unverified. A disputed finding retains its earlier allegation,
the current evidence for the dispute, and its original age.

Documentary review uses the existing authored-caption check. All archived
language placements must agree on the publisher row and original image
digest. The review cites each language while creating one new finding per
physical placement.

A confirmed mismatch adds one `independentReview` hold to the ordinary
engineering intake. It retains the cited source assertion, current record and
revision, capture and output snapshots, checks and first-observed age. The
independent review alarm also counts disputed findings. A newer snapshot
without a comparable field preserves the existing finding as disputed. A current
positive comparison is required for resolution. The engineering coordinator
applies its own intake, pause and triage rules.

Use `--export --findings-after CURSOR` for the paged
`independentReview.events` feed. The ordinary observer's `--status` includes
`independentReviewAlarm`, and `--evidence HOLD_KEY EVIDENCE_ID` reopens
evidence for a current finding through the existing read grant.

### Exact owner delivery refusals

A source inventory can expose a downstream `ownerDelivery` hold for an
actually refused sealed RockSuite Climb. The currently supported typed
owner response is HTTP 409 `approach_valhalla_verification_required`. Its
detail is a bounded `rockingest.owner-approach-refusal.v1` witness, not an
arbitrary response body: it binds the source and edition digest, sealed
delivery/idempotency identity, payload SHA, revision and assembly, the exact
owned PATH_SEGMENT record, optional existing comparison chunk and proof
digests, and one enumerated owner reason. Its locator remains the actual
source row. The exact audited seal and current assembly are required for
projection. An older acknowledged revision remains visible but is not
evidence of acceptance of the refused update; receipt recovery suppresses
the hold only for the same or later receipt. Changed owner observations keep
the same physical hold age where the record/chunk remains the same; history
is retained in the producer's exact delivery audit.

These are owner verification prerequisites, not source-reading errors.
The engineering intake does not open a reader-ready job or infer missing
geometry from the refusal, and the observer has no retry, refresh or
publication authority. Unknown/malformed/foreign/over-limit response detail
is never exposed as a scoped typed witness.

### Ordinary shared-face questions and website paging

The observer and proposal service can now discover the already-supported
review-only anonymous-face field without an operator choosing a climb.
Set `ENGINE_GUIDE_OBSERVER_ANONYMOUS_FACE_QUESTIONS=enabled` on the
engine's **read API only**, after admitting its normal private source grant.
The default is off. This only enumerates exact existing signed study packets
on current captured/inventoried website sections. The ordinary proposal
worker leases these with the field's existing, separately commissioned
vision/structured-output canary and provider policy. No new importer model
permission or owner/marked-delivery authority is conferred. An uncommissioned
strategy defers with preserved age; do not enable an unapproved paid fallback.

Packets for the same source-photo/legible publisher-row roster are grouped
and a deterministic representative reuses its existing exact manual-study
request identity. All member subjects/hold IDs and first-seen ages remain
accounted in `anonymousFaceReviewMembers`; only the representative can be
an attempted hold. A model result remains a review observation and does not
close the neighboring physical holds, establish a physical cliff, or permit
publication. Toggle off revokes coverage-issued anonymous-face handles;
the existing explicitly scoped manual read-study ABI remains independent.

The website `/items` feed verifies the grant and fresh source, edition and
inventory pointer per page, then may reuse a private, unsigned process-local
index only against an exact committed source/approval/receipt/projection
roster and original-photo file identities. The cache is capped (8 scopes,
24 MiB serialized total, 60,000 dependency rows per scope, 180 s absolute
life); oversize scopes use the uncached normal path. It never stores evidence
capabilities or changes receipt/optical/review checks. New input, withdrawal
or visible receipt changes are re-read; a changed page snapshot is rejected.
A retry on another replica can reconstruct from the database. PDF behavior
and coverage's separate captured-source analysis are unchanged.

Observer and proposal workers accept `--feed-timeout-seconds` (default 20,
range 1–60). The broker's scoped source transport config accepts
`feedTimeoutSeconds` with the same bound. Latest sanitized method/category,
phase, HTTP status, elapsed time and page bounds are retained in
`feedDiagnostics`; source capabilities, raw URLs, provider text, credentials,
and error bodies are not recorded.

The standard two-file Compose launch remains the ordinary entrypoint; its
`GUIDE_OBSERVER_FEED_TIMEOUT_SECONDS` defaults to 20 and configures the
observer and proposal worker together. An independently commissioned
broker still uses its own source transport limit. There is no per-subject
selector in these services. For one new immutable upload or URL edition,
prefer a grant containing only its registered `originals`/source-edition
identity; an authorized `intakeActors` grant may track future normal uploads
without repeated grant edits. Do not include an owner grant in this read-only
launch. For review-only initial collection, run the observer plus
`proposals --review-only` before actual broker commissioning.

Registered Catalog gallery frames are also dependencies of the website
index: the exact per-edition projection units, their referenced assets
(including assets shared from other editions), the current media receipt
and projected/staged file identities invalidate the cached view. The
existing API's database role must have the same seven read columns used by
registration: `climb_media_assets(asset_id,sha256,image_blob,width,height,mime_type,receipt)`.
A role without them never receives a cached media conclusion. No asset
bytes are read by the cache itself.

### Finite ordinary native qualification window

A private broker may set `qualificationWindow` to
`rockingest.guide-native-window.v1`: a unique SHA-256 `id`, Unix
`notBefore` and `expires` (maximum 48h), `maxAttempts`,
`maxCanaries`, exact `scope` (source ID, edition ID, edition SHA-256),
a list `fields` of allowed native schema profiles, exact approved
subscription `routes` (connectionId, provider, model, settingsSha256,
base route digest), and `priorCallsSha256` of the existing journal
rows sorted by immutable attempt ID. This is opt-in. Every new native
reservation, including any failed or unknown outcome, is journaled
atomically against this one finite cap. The daily limit still applies.
Neither a changed config nor a removed window can resume native work
in that journal; expiry never authorizes more calls. Prior results can
still be reopened and reconciled. An explicitly approved finite window
can commission an otherwise missing field's genuine vision/schema canary
within its separate cap; current route and relevant earlier cooldowns
must first clear across the approved peers. No substitute provider/model,
paid/API call or scope extension.

Use `proposals --plan-only` to collect the unfiltered ordinary source
coverage and its complete admission roster without any native endpoint.
The optional global `--native-field FIELD` can bound the next reviewed
native worker epoch; it never removes other source holds from accounting.
No subject-specific selector is introduced. `--retain-marked-offers`
stores sealed offers locally from the broker without delivery credentials;
a delivery remains impossible unless a separate producer origin/token is
explicitly configured as before.

The finite window also reopens the current signed source's anonymous-face
member roster. A previously studied different member of the exact same
photo/printed-row roster resolves to a no-call shared-scope review link
to the original immutable journal receipt (or explicit unknown attempt).
It is not new evidence about the representative, a resolved physical
parent, a mark or a publication. Missing or changed alias proof remains
held. Existing generic broker behavior is unchanged outside the window.

The finite reservation operation obtains an actual SQLite BEGIN IMMEDIATE
write transaction before reading the window, daily or canary count. The
reservation and call-intent rows commit together before the provider process
can start. Concurrent startup and last-slot attempts therefore cannot spend
two reservations on one slot, even on separate database connections. A
caller-owned open transaction is refused without altering its work. Each
finite source work key (including a shared anonymous-face roster) is also
claimed atomically before any new canary or source attempt. An exact intent
left by a process killed *before* the reservation is reclaimable only under
the journal's exclusive native file lease and unchanged input digest;
any retained reservation or uncertain attempt prevents this retry.

### Frozen multi-source qualification (private only)

Use an original-only read grant with the three reviewed immutable SHA-256
values (no broad actor grant). Run the normal observer; once the ordinary
upload/URL sources have registered their current editions, prepare a public
window without exposing provider or owner credentials. The reviewed roster
JSON uses contract `rockingest.guide-frozen-roster.v1`, `notBefore`, `expires`,
`maxAttempts`, `maxCanaries`, `priorCallsSha256`, exact `routes` (each
`connectionId`, `provider`, `model`, `settingsSha256`, `route`), and `originals`
(three entries each containing `originalSha256`, exact `fields`, and the
approved base `routes` SHA list). The prior digest must come from the existing
custodied broker journal, not from a fabricated empty history. The parent
independently reviews the actual time and budget. `0` routes is a valid
read-only roster, with no authority to create calls. The prep command opens
only the normal authenticated source read API and refuses a duplicate,
foreign, unregistered or superseded original:

```sh
PYTHONPATH=workers/guide_observer/src python -B scripts/qualification/frozen_guide_window.py \
  --feed-origin http://reader:4105 --feed-token-file /private/reader-token \
  --reviewed /private/reviewed-roster.json --output /private/window.json
```

Run the ordinary proposal worker against the same observer SQLite state:

```sh
PYTHONPATH=workers/guide_observer/src python -B -m rockingest_guide_observer.proposals \
  --state /private/observer/holds.sqlite --control /private/control \
  --feed-origin http://reader:4105 --feed-token-file /private/reader-token \
  --qualification-window-file /private/window.json --plan-only
```

For a separately approved native turn use the identical complete window as
`qualificationWindow` in the normal private broker JSON; launch the existing
stock broker through `serve`, and replace `--plan-only` with
`--broker-origin http://broker:4115 --broker-token-file /private/proposal-token`.
The worker binds the exact window digest on each normal broker request. It
selects only reviewed source/edition/original/field scopes; the broker admits
only their exact commissioned subscriptions. All sources, profile canaries,
ambiguous and reserved calls share one journal and finite budget. Use one
persistent broker journal and shared native file lease, not a fresh ledger
per source or worker. Old `v1` single-source windows remain compatible.
Any attempted scope, route, cap, expiry or prior-history expansion against
that journal is rejected. There is no paid API authority. A zero-route
window runs the plan-only service without a broker credential, and does not
hide the unstudied cases. Keep owner delivery and signing credentials absent
for read-only qualification.

Normal long-lived proposals use the durable next-interesting-event schedule
when no target is ready. `--until-idle-seconds 900` is an optional bounded
watch using the same normal service entry point: it drains the current
operation and returns when due work is settled/waiting or its watch deadline
is reached. It is not evidence that all source holds resolved. Do not use it
as a shortcut for the separately frozen 48-hour acceptance window.
`--schedule --qualification-window-file /private/window.json` reads the last
stored schedule without network or writes. `--status` and `--source-holds
SOURCE_ID EDITION_ID [--after-hold-key …]` expose source/edition scope,
field-level deterministic comparisons, unresolved/unscored reasons, and
subject-level current/historical holds with exact shared face-group
memberships. A membership is not an independent subject reading. A retained
abstention or missing evidence remains held. External independently frozen
reference comparisons are not accessible to these roles and remain separately
scored; these reports cannot claim qualification passed.
