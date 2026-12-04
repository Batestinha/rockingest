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

For an isolated installation, configure the local Python image, private token, state directory, and the same reader network in [compose.yaml](compose.yaml). Launch only the observer with `docker compose -f workers/guide_observer/compose.yaml --profile guide-observer up -d observer`. Its container receives the one token and its state directory. Only use cleartext HTTP over loopback or the private qualification network. Use HTTPS for a routed origin. The client refuses redirects and does not use proxy environment settings.

## Read API

All requests use `X-Guide-Observer-Token` under `/guide-observer/v1`.

1. `GET /editions` lists only granted scope.
2. `GET /editions/{sourceId}/{editionId}/sections` lists current inventory IDs.
3. `GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/items` lists sector items, their current producer receipts, exact hold codes, and per-appearance status. `offset` and `limit` page each collection. Follow `nextOffset` with that collection's `snapshot`. A changed snapshot requires restarting the scan at offset zero.
4. `GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/evidence/{id}?item=…&snapshot=…` also requires the descriptor's `capability` in `X-Guide-Evidence-Capability`. The signed handle binds source, edition SHA, inventory, item, snapshot and locator. The route checks the current inventory and the selected climb's current acknowledged producer receipt before resolving the locator. The response includes `X-Evidence-Sha256`, `X-Evidence-Source-Sha256` and `X-Evidence-Representation`.

Evidence includes captured PDF text and page frames, archived website DOM excerpts, exact small images, verified crops and full-frame JPEG previews bounded to a 1280-pixel edge. A preview is an attributed derivative identified separately from the original. Historical inventory may lack a scoped locator or bytes. The API reports that condition rather than substituting another page or photo. The feed observes what the deterministic importer accounted for. It does not certify unmeasured source coverage or unpublished fields.

The local status `not_reported` means a complete newer inventory stopped reporting the hold. It is not a decision that the original concern was resolved. Partial scans, transient errors, edition rollover and unobserved scopes preserve prior holds and their ages. Evidence credentials are stored separately from observation and history JSON.

## Independent source coverage and proposal review

`GET /editions/{sourceId}/{editionId}/sections/{inventoryId}/coverage` follows the same scope, pagination and signed-evidence contract. It enumerates the archived table cells in column and captured pagination order, exact gallery titles and captions, scoped prose, and native PDF pages. It reports gallery entries whose original is missing or ambiguous. A ready sector can be inspected while source-wide capture remains open.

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

The admitted settings projection retains `connections` and `routing.tasks.topo_verification` from commissioned configuration, with credential paths written for the broker's isolated mount. It uses exact enabled, verified vision configurations and requires its own live image-plus-JSON canary. OpenAI and Claude are peers, subscriptions precede paid fallback, and Grok is last. Shared paid API routes remain held until a broker can reserve the account's existing monthly budget. This broker has a call limit and no shared-account spending authority. The model sees only the fixed prompt and bounded source excerpts or images. The broker exposes one proposal route and no connection or settings API.

```sh
python -B -m rockingest_engine.guide_proposal_broker canary
python -B -m rockingest_engine.guide_proposal_broker serve --host 0.0.0.0 --port 4115

PYTHONPATH=workers/guide_observer/src python -B -m rockingest_guide_observer.proposals \
  --state /private/observer/holds.sqlite \
  --feed-origin http://reader:4105 --feed-token-file /private/reader-token \
  --broker-origin http://broker:4115 --broker-token-file /private/proposal-token
```

The proposal worker shares only the observer's own SQLite state. Run it beside the observer for continuing intake. It retains a seeded sample of received entries without open holds and flags selected archived rows absent from the reader's inventory. One sector's missing evidence backs off without stopping others. The requested value is withheld from the prompt while the model can still read the selected source. A bounded image box remains a partial reading with the line pending.

Use the same proposal module with `--state … --export` to read results without contacting either service. `--after` and `--limit` page by the returned `nextAfter`. A record contains the natural subject and source scope in `case`, a decision/value or abstention, deterministic `checks`, exact evidence IDs and source/read-byte SHA-256 values, source spans or read-frame boxes, skips, and provider, route, attempt and canary provenance. Capture status counts include unretained originals. Exports exclude signed read handles and contain no reference answers, owner changes, or promotion decisions.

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
