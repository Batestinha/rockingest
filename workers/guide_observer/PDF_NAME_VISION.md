# Blind PDF name proposals

This read-only operator path uses the normal scoped observer API and the native proposal broker. Provision a private observer grant for the edition, a separate broker token and journal, and a commissioned subscription route for the existing `topo_verification` task. The broker reads that route’s provider, model, reasoning settings and credential generation from the existing projection. API billing routes stay outside this broker’s spending authority. Set `dailyAttempts` in the operator’s normal broker configuration. The route canary uses two native attempts, and each dispatched name proposal uses one.

Use a current private observer state populated by the deterministic PDF table-name audit. Both the ordinary items and capture scans must be complete at their current inventory. Start with an edition-scoped state so unrelated sections take no part in the blind selection. Keep the independent answer files outside the broker and worker mounts. The normal worker’s `--review-only` mode can prepare this state. A standalone evidence-only report does not populate the audit journal needed here.

From the integrated checkout, use the normal Python paths for `engine` and `workers/guide_observer/src`, Uvicorn, Pillow, and the provisioned native subscription client. The deterministic audit requires Tesseract and its configured languages. The vision-only worker consumes that completed audit and uses the existing pause directory.

```sh
python -m rockingest_guide_observer.supervision init --control "$CONTROL"
```

If the audit journal is missing, run the following in a separate read-only process until the selected scope has completed its audit, then stop that process before starting the vision worker. Each review poll audits at most one PDF cell per cycle.

```sh
python -m rockingest_guide_observer.proposals --review-only \
  --state "$OBSERVER_STATE" --control "$CONTROL" \
  --feed-origin "$SCOPED_FEED" --feed-token-file "$FEED_TOKEN_FILE"
```

```sh
GUIDE_PROPOSAL_BROKER_CONFIG_FILE="$BROKER_CONFIG" \
  python -m rockingest_engine.guide_proposal_broker canary \
  --pdf-name-vision --control "$CONTROL"

GUIDE_PROPOSAL_BROKER_CONFIG_FILE="$BROKER_CONFIG" \
  python -m rockingest_engine.guide_proposal_broker serve \
  --control "$CONTROL" --host 127.0.0.1 --port 4115
```

Commissioning takes one random invented printed name and one invented obscured name through the same structured output shape used for proposals. Both must pass on the same subscription configuration and credential generation. A different field’s canary cannot authorise this strategy. The proposal path requires the existing field-specific canary and will not commission on demand. Use the existing `--sweep` only if commissioning the bounded fallback set is separately budgeted.

Run the worker with no marked-delivery token or origin. One `--once` pass proposes at most one row. The same seed and `--samples-per-section` select a stable bounded sample from the current deterministic audit. For a finite qualification, repeat only within the independently agreed limit. Inspect the returned journal after each pass.

```sh
python -m rockingest_guide_observer.proposals \
  --state "$OBSERVER_STATE" --control "$CONTROL" \
  --feed-origin "$SCOPED_FEED" --feed-token-file "$FEED_TOKEN_FILE" \
  --broker-origin http://127.0.0.1:4115 --broker-token-file "$BROKER_TOKEN_FILE" \
  --pdf-name-vision-only "$EDITION" --seed pdf-blind-qualification-v1 \
  --samples-per-section 8 --once

python -m rockingest_guide_observer.proposals --state "$OBSERVER_STATE" --export --limit 50
```

The `pdfTableNameVision` field accepts only currently bound rows whose exact signed deterministic audit ended unverified after reopening the row evidence. Confirmed matches and mismatches, missing evidence, and unresolved row-label or panel-heading association receive no proposal. The broker authenticates `table-text`, `printed-row-label`, `printed-name-cell` and, for captured raster OCR, `printed-table-heading`. It checks the original page image hash, PDF page ID and number, bounded row region, exact name-cell box, signed scope basis and row label. Only the name-cell PNG reaches the native provider. The retained name, searchable PDF text, labels, headings, and independent reference answers do not enter the prompt.

The receipt for `pdf_table_name_pending_independent_review` includes the proposed literal, exact name-cell evidence ID and crop digest, page and row coordinates, source provenance, canary ID and the native attempt record. `independentComparison` remains `pending`; no receipt can create a marked offer, promote a value or submit an owner delivery. Abstentions, invalid structures, changed source, budget deferrals, and unavailable routes remain explicit. A compatible replay reopens its signed evidence and keeps the original paid attempt. Changed evidence suppresses the retained answer. A run with zero pending independent proposals has no blind comparison credit. Share scoped receipts with the separate checker and leave tokens and SQLite journals inside the private workspace.
