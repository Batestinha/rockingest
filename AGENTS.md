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
- OpenAI provider-secret commissioning is retired. Codex subscription
  commissioning is not a proposal or a human action and may use only the
  installed, no-argument root-only `topomare-rockingest-codex-auth-import`
  consumer. Never attribute that machine action to a Platform user, expose an
  internal commissioning route at the gateway, or extend it to review, Final
  Stamp, or submission.
- Parser/LLM output is candidate evidence, never truth. A human Final Stamp is
  required before sealing/submission. Safety-sensitive facts stay explicit.
- Source originals, rendered evidence, and web snapshots are immutable.

## Runtime

- `ops/production/compose.yaml` is the only state-host production Compose
  input. Images are digest-qualified; no builds, source mounts, Docker socket,
  host app runtime, mutable tags, or host dependency aliases are allowed.
- Recovery execution is selected only by `topomare.host-profile.v1`: `local`
  or `pinned-ssh` through the `topomare.recovery-executor.v1` forced-command
  boundary. A recovery node may retain only explicitly provisioned Rockingest storage classes, such as
  encrypted Restic repositories, backups, evidence, database replicas, or
  automation work. Every persistent class needs a fixed dedicated path,
  ownership and mode checks, encryption at rest, capacity monitoring, an
  explicit retention/recovery policy, and positive and negative validator
  tests. Undeclared paths and plaintext provider credentials remain forbidden.
  Compute jobs still require signed digest-pinned images, bounded input/output,
  explicit CPU/memory/time limits, and tmpfs for ephemeral input, credentials,
  and scratch.
- Remote recovery orchestration must use a dedicated pinned-host-key SSH
  identity and fixed forced command with reviewed operation-specific compute
  and storage allowlists in `topomare-rockingest-recovery-executor`. Never
  request interactive SSH, sudo, or browser authentication. A workload
  configured for remote execution or storage must fail closed rather than
  silently fall back to the state host. Registry or repository authentication
  may be received only on stdin into `/run` and must be destroyed on every
  exit.
- Historical GitHub production delivery used only the dedicated sshd bound to
  `127.0.0.1:2222` and `deploy.topomare.de` through a pinned Cloudflare Tunnel
  and Access Service Auth policy. Both
  sshd and its sole `authorized_keys` entry must force
  `topomare-rockingest-restricted-deploy`; interactive login, forwarding, TTYs,
  passwords, the host's ordinary SSH listener, and alternate public ports are
  forbidden. GitHub receives the client key and pinned host key only from
  `/etc/topomare/rockingest/deploy-ssh/github-actions-ed25519` and
  `/etc/topomare/rockingest/deploy-ssh/github-actions-known-hosts` on stdin.
  Agents may invoke the reviewed provisioning consumer but must never print
  either file or place the private key in argv or an environment variable.
- `compose.development.yaml` is development-only and may build/mount source.
- The authoritative release path is local Git, bounded container builds, the
  host-only mutual-TLS registry, and the host-profile SSH signer. Its current
  endpoint is `169.254.74.1:5055`, assigned with host scope only to `lo`; the
  exact pre-DNAT rule rejects new non-loopback requests and admits only tracked
  replies to host-originated requests. This avoids
  Docker's implicit insecure classification of `127/8`, which omits client
  certificates. Historical `127.0.0.1` inventories remain readable. Inventory V4
  binds all seven roles and independent verification. Parser-only candidates
  at every risk level may merge and deploy after the required machine checks;
  there is no human code-review queue. Human Final Stamp for facts is unchanged.
  GitHub mirroring is optional and disabled. Historical Inventory V3 remains
  readable for rollback and audit; it must not cause an online GitHub request.
- The retained local browser delivery path may stage API/web/gateway images
  using `rockingest.local-browser-image.v1` receipts. Both inventory and bundle
  must verify against the existing host-profile signer. Receipts bind the exact
  source, normal Dockerfile, build evidence and published image digest/ID; the
  installed consumer checks source labels. A configuration-only gateway build
  may select the normal Dockerfile's `retained-browser-gateway` target with the
  exact previously verified gateway digest, preserving its binary and packages.
  Other roles keep their existing
  verification, and this path does not claim a GitHub signing identity.
- Production validator changes need positive and negative targeted tests.
- Do not run application or candidate code as host Node/Python jobs. The
  reviewed local release authority may orchestrate Git, signatures, Docker,
  and the coordinated release manager on the host. It executes candidate
  code only in bounded, isolated containers and shares the heavy-work lock.
- Provider credentials supplied for unattended work must be named by a
  root-owned mode `0400` file path under Rockingest's secret directory. Agents
  may invoke the reviewed consumer but must never print, copy into argv or an
  environment variable, or persist plaintext beyond that source file.
- Codex model work uses only the commissioned ChatGPT subscription cache.
  Agents may invoke the reviewed consumer, but must never request a pasted
  credential, browser token, OpenAI API key, or manual IAM/session mutation.
  Never display either the source or commissioned `auth.json`.

## Change hygiene

- Do not alter, clean, or delete retained pre-migration provenance checkouts,
  source releases, or archived experimental storage.
- Keep stable wire identifiers (`CLIMBING_INGEST`, `climbing-ingest`,
  `climbing_ingest.submit`) unless owners version the contracts together.
- Use append-only migrations. Never rewrite an applied migration.
- Prefer targeted type/static/unit checks; run Docker/database/integration tests
  only when explicitly authorized and required infrastructure is isolated.
- Frontend remains Ant Design with Lucide icons; do not create substitute
  component/icon systems.

## Brand wording

User-facing Portuguese uses “Topo & Maré” without an article: “de Topo & Maré”,
“em Topo & Maré”, and “para Topo & Maré”. Use “Hub” as the Hub header subtitle.
Presentation names do not change stable application identifiers.
