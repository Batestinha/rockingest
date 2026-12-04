# Unattended website appearance comparison

Run `python -B scripts/qualification/unattended_website_appearances.py --config /qualification/website/config.json` in the same private qualification environment as the ordinary worker. Use an isolated foreground database and a private writable state directory. Keep the reference and verifier settings in the verifier's mount. Wait for `state.json` to report `waiting_for_intake` before using ordinary URL registration.

```json
{
  "stateDirectory": "/qualification/state",
  "reference": "/qualification/reference/website.json",
  "referenceSha256": "<SHA-256 of website.json>",
  "timeoutSeconds": 7200,
  "pollSeconds": 20,
  "peers": {
    "owner": {"origin": "https://catalog.example", "tokenFile": "/qualification/settings/owner.token", "caFile": "/qualification/settings/ca.pem"},
    "publicOwner": {"origin": "https://owner.example", "tokenFile": "/qualification/settings/rockingest-to-owner.token", "caFile": "/qualification/settings/ca.pem"},
    "catalog": {"origin": "https://catalog.example", "tokenFile": "/qualification/settings/catalog.token", "caFile": "/qualification/settings/ca.pem"},
    "rockdev": {"origin": "https://rockdev.example", "tokenFile": "/qualification/settings/rockdev.token", "caFile": "/qualification/settings/ca.pem"}
  }
}
```

Set `allowExistingEdition` to `true` for an already registered and sealed exact edition. Use a separate state directory for each observation. The owner credential reads the source assembly snapshot. Set `publicOwner` to the direct Rockexplorer HTTPS listener and its Rockingest producer bearer when `owner` is a relay. Enable `CLIMBING_PUBLIC_APPEARANCE_CUTS=1` on that private owner ledger. If both routes are served by the same direct owner, omitting `publicOwner` reuses `owner` for the public-card query. The Catalog credential reads projected photographs. The RockDev credential reads published PNGs and queries scoped native evidence.

```json
{
  "schemaVersion": 2,
  "registrationUrl": "https://publisher.example/",
  "scope": "website",
  "editionSha256": "<SHA-256 of the sealed website archive>",
  "section": "https://publisher.example/climbing",
  "lineReference": {"file": "frozen-lines.json", "sha256": "<SHA-256 of frozen-lines.json>"},
  "markingReference": {"file": "frozen-markings.json", "sha256": "<SHA-256 of frozen-markings.json>"},
  "plates": [{"slot": 1, "place": "Under the arch", "originalFile": "gallery-1.jpg", "numbers": ["31"]}]
}
```

The line reference is keyed by string gallery slot. Each plate carries `slot`, `originalSha256`, `frame` as `[1000, height]`, and `routes` keyed by printed number. Each selected route supplies `extent: "full"` and ordered `points` in that frame. Put the line reference and original photos under the same directory as the wrapper. Select complete, whole-photo appearances by source place, printed number, gallery slot and original digest. Distinct slots for one climb can be compared separately.

The marking reference identifies `sourceEdition`, `sourceLineFile` by SHA-256, and the section URL in `sources`. It has a `plates` object keyed by gallery slot. Each selected plate supplies `slot`, `place`, `rawSha256`, `frame`, at least three `naturalControls` as `[x,y]` points, and `routes` keyed by printed number. Each selected route supplies the same ordered `sourcePath` as the line reference, its measured `sourceInkLab` in OpenCV's 8-bit Lab encoding, and the independently marked `gradeBox` as `[left, top, right, bottom]` in the same frame. The verifier checks the original for measurable stroke and bright printed grade ink, then tests both the clean image and published PNG for removal and preservation of the untouched rock samples. Use a new state directory when upgrading an existing comparison to full-frame Catalog binding.

The verifier follows the sealed photo fact and its full-frame association to the exact original Catalog asset. It reproduces the Catalog JPEG from the frozen source, using the original frame for ordinary capture and the 2400-pixel full-frame rendition for historical captures. The authenticated bytes must match exactly. The verifier asks Rockexplorer which numbered card its public Explorer displays and rechecks the same delivery, source preparation and PNG immediately before recording the comparison. Private, archived and incomplete projections do not qualify. Two distinct eligible public projections for the same prepared photo produce a conflict. A missing preparation or current cut can still settle. A conflicting immutable identity, crop or projection is recorded against its row and the verifier exits once all other rows have settled.

The state file records each selected row's current comparison basis, measurements and hold or failure reason. A row can attach while others are waiting. On replacement, invoke the same command with the same configuration and state directory. The stored deadline, proof identities and comparison checkpoints carry over. Exit 0 means the selected appearances have current comparisons. Exit 2 reports a refusal or unresolved comparison at the deadline, 1 indicates startup infrastructure is temporarily unavailable, and 75 means the state directory is already locked.
