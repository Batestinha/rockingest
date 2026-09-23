# Source queue rollout

Deploy the RockDB media gateway with source-copy storage and its receipt API first. Deploy the RockDB API with `ROCKDB_REQUIRE_SOURCE_COPY=false`; keep the machine transfer credential limited to the media gateway. Verify a prepared-input upload and its immutable hash-and-size receipt through the gateway.

Assign `climbing_ingest.review` through Platform to every active user who currently relies only on `climbing_ingest.submit`. Platform migration 067 refuses to retire the old role grant until that assignment is complete. Deploy Platform and verify both the review projection and RockDB's review-grant check with the same browser session.

Deploy Rockingest migration 045, API, ingestion workers, web capture worker, and source queue UI with `ROCKINGEST_SOURCE_AUTOMATIC_SUBMISSION_ENABLED=false` and `ROCKINGEST_SOURCE_AUTOMATIC_PURGE_ENABLED=false`. The API's bounded transfer loop backfills RockDB source copies for existing processed sources whose latest cycle is active. Check that each reviewable source has a `source_copy_receipts` row matching `source_documents.sha256`; a missing receipt keeps its pages unavailable for approval.

Smoke test a mixed file and URL intake, page feedback, cross-page grouping, one authenticated proposal submission, and an exact retry after a forced RockDB failure. Confirm that the proposal's `submittedByUserId` is the approving browser user and its `SOURCE_DOCUMENT` provenance binds the prepared source hash and document ID. Confirm a completed URL snapshot can be purged while later checks still compare retained page fingerprints and capture changed snapshots.

Enable `ROCKDB_REQUIRE_SOURCE_COPY=true` after the backfill and smoke test. Then enable Rockingest automatic submission. Enable automatic purge only after successful source-copy and proposal receipts are visible for completed work. Keep the existing 30-day backup expiry policy; purge receipts and RockDB proposal receipts remain in the source timeline.
