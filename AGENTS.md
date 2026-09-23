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

- `ops/production/compose.yaml` is the state-host application Compose input.
  The direct release command builds only explicitly selected image roles and
  records the local image tag for each exact Git commit. Keep persistent
  volumes, secrets, and the Docker socket out of application containers.
- Recovery execution is selected only by `topomare.host-profile.v1`: `local`
  or `pinned-ssh` through the `topomare.recovery-executor.v1` forced-command
  boundary. A recovery node may retain only explicitly provisioned Rockingest storage classes, such as
  encrypted Restic repositories, backups, evidence, database replicas, or
  automation work. Every persistent class needs a fixed dedicated path,
  ownership and mode checks, encryption at rest, capacity monitoring, an
  explicit retention/recovery policy, and positive and negative validator
  tests. Undeclared paths and plaintext provider credentials remain forbidden.
  Compute jobs still require bounded input/output, explicit CPU/memory/time
  limits, and tmpfs for ephemeral input, credentials, and scratch.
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
- Release from an exact, clean `main` commit with
  `ops/direct-release/deploy.py`. Specify only the roles changed by the work.
  A completed image remains available by its commit tag after a later check or
  activation fails; the next invocation must reuse it. Existing compatible
  images may be passed with `--reuse ROLE=IMAGE`. Never rerun a completed build
  merely because a later stage failed. Run the migration step only when the
  schema or access rules changed. See `docs/DIRECT_RELEASES.md`.
- The former local release authority and seven-image verification pipeline are
  retired. Do not invoke, repair, or recreate them. Keep old image bytes and
  Git history available for rollback until they are no longer needed.
- Production validator changes need positive and negative targeted tests.
- Do not run application or candidate code as host Node/Python jobs. The
  direct release command orchestrates Git and Docker on the host. It executes
  application code in containers and serializes deployments with a host lock.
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
