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
