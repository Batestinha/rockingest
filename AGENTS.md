# Rockingest repository instructions

## Boundaries

- Rockingest owns immutable capture, extraction, candidates, reviews, parser
  improvement, sealed proposals, and submission receipts.
- RockDB alone owns canonical Catalog data. Never add canonical tables, direct
  Catalog SQL, dual writes, or publication fallback. Submit only strict V1
  proposals to `POST /v1/catalog/proposals`.
- Platform alone owns IAM/session/grants. Keep the thin, strict session and
  submission-authorization projections; never copy IAM or accept user identity
  from mutable names/request bodies.
- Preserve the exact human browser credential and bind
  `submittedByUserId` to Platform's opaque UUID. Do not invent service
  delegation for proposal V1.
- Parser/LLM output is candidate evidence, never truth. A human Final Stamp is
  required before sealing/submission. Safety-sensitive facts stay explicit.
- Source originals, rendered evidence, and web snapshots are immutable.

## Runtime

- `ops/production/compose.yaml` is the only production Compose input. Images
  are digest-qualified; no builds, source mounts, Docker socket, host app
  runtime, mutable tags, or host dependency aliases are allowed.
- `compose.development.yaml` is development-only and may build/mount source.
- Production validator changes need positive and negative targeted tests.
- Do not add host Node/Python/application systemd jobs. Scheduling may invoke
  only a reviewed container launcher.

## Change hygiene

- Do not alter or clean `/home/sidecar/climbing-guide-ingest*` provenance
  checkouts or live storage.
- Keep stable wire identifiers (`CLIMBING_INGEST`, `climbing-ingest`,
  `climbing_ingest.submit`) unless owners version the contracts together.
- Use append-only migrations. Never rewrite an applied migration.
- Prefer targeted type/static/unit checks; run Docker/database/integration tests
  only when explicitly authorized and required infrastructure is isolated.
- Frontend remains Ant Design with Lucide icons; do not create substitute
  component/icon systems.
