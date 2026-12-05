# Independently reported source findings (default off)

An external audit can identify an actionable reader/mapping discrepancy even
when import created no open ordinary reader hold or source-entry inventory.
Such observations are **not** fabricated entries, sections or reader-job
states. They carry a separate immutable reporter attribution, exact checked
source authority, diagnostic and evidence byte hashes, snapshot and
content-addressed finding ID.

A trusted independent reviewer, not the model or importer, submits a signed
record through the local rockingest_engine.guide_external_findings CLI (or
calls its checked registration adapter). Provision a small private finding
store, a separate protected reporter signing key registry, and explicit
service access to the approved guide-observer package. The ordinary source API
is **read-only**, and retains its same observer token/grant middleware;
neither native actor nor candidate checkout can register or resolve findings.

1. Use python -m rockingest_engine.guide_external_findings authority
   --source <uuid> --edition <uuid> [--inventory <uuid>] in the trusted
   read-only source service with the normal qualification lane. This derives
   a current source/edition/original and, when specified, actual current
   inventory/section/basis snapshot from stock source metadata. A null
   inventory is a distinct edition-level external finding, not an ordinary
   reader job or invented geographic section.
2. The independent checker proves its discrepancy from actual source and
   receiver/projected evidence, prepares the strict
   rockingest.external-reader-finding-record.v1 descriptor and signs its
   canonical JSON with its independently configured reporter key. Descriptor
   fields/restrictions are defined by external_finding.valid_record.
   Diagnostic {projection,logs} is bounded source-only public/typed data;
   do not include independent answer/reference bodies, bearer tokens,
   credentials, capabilities or private logs. Evidence files under a separate
   blobs/<sha256> directory must reopen with exact registered byte length,
   MIME/source hash and digest.
3. Use python -m rockingest_engine.guide_external_findings register
   --record ... --authority ... --projection ... --signature ...
   --blob-directory .../blobs; this checks actual source authority again, reporter
   authorization and all exact input bytes before durable registration.
   Re-registering identical checked material is a no-op and preserves the
   original report age. The service owner uses private files; signing keys are
   absent from sidecar/native clients. No owner/database mutations occur
   (ordinary source connection is readonly; only separate finding store
   changes).
4. Ordinary source API opt-in: GUIDE_EXTERNAL_FINDINGS_ROOT and
   GUIDE_EXTERNAL_FINDINGS_KEYS_FILE identify separately provisioned
   trusted private storage/keys. Mount the guide observer library as
   required by the existing engine-sidecar integration. The normal read-only
   token/grant verifies GETs under
   /guide-observer/v1/editions/{source}/{edition}/external-findings;
   evidence and diagnostic requests additionally require exact signed
   capability, finding/item/snapshot/evidence identity, and current source
   authority. Historic reconstruction records cannot appear in this live
   feed. If the source/edition/inventory changes, old capabilities fail.
5. Run ordinary observer with --external-findings (previous flags unchanged).
   A separate bounded round-robin page scan keeps original age,
   refreshes scoped refs, closes only a complete source snapshot and retains
   withdrawn/stale history. Its status includes separate external finding
   alarms. Ordinary reader engineering intake/current/lease then consumes
   these exact independently verified observations; the independent scope
   registry must explicitly authorize that source/edition/original and null
   section under the expanded reader profile. The broker must explicitly
   enable externalFindings:true and use the stock commissioned routing,
   new profile canary, bounded lease and exact Git dependency. A candidate or
   no-code response is **not** a resolution or automatic promotion.
6. Only the trusted independent reviewer, with checked resolution evidence
   and its signed rockingest.external-reader-resolution.v1, may resolve a
   finding through ... resolve --proof ... --signature ... --proof-bytes
   ..... It binds the same finding and snapshot, authentic resolution proof
   hash and reporter. Retained observations stay immutable. Access revocation,
   source changes, or incomplete scans leave a stale/unavailable observation,
   not a false independently verified resolution.

A separately isolated qualification harness may register a
historical_reconstruction against an independently retained
retained_historical authority and use the matching external endpoint
contract. That is a retrospective native benchmark, never proof that current
ordinary intake created the finding or that a release qualified. Its source
witness, exact historical baseline, and independent scoring remain separate.

Default no --external-findings, no configured root/key registry, and no
broker external feature means existing observer/importer/owner behavior is
unchanged. Rollback disables those opt-ins and retains the separately owned
store and journals. Never enable automatic producer or reader promotion from
this feature.
