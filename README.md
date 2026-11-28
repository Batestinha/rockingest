# Rockingest

Rockingest is part of **RockSuite**, the collective name for Rockingest,
Rockexplorer, RockDev and RockDB. RockSuite has no separate repository.
The [RockSuite climbing model and delivery contract](docs/rocksuite-climb-delivery.md)
defines the agreed change to producer-owned climb assembly and one-climb imports,
including the distinction between genuine omissions and unfinished processing.
**Raw Facts** stay inside Rockingest. It assembles and validates **RockSuite
Climbs** expressed in the **RockSuite Language** before delivery, with no Raw Fact
fallback or expectation that Rockexplorer will finish or correct the assembly.
That delivery migration is not yet implemented.

The deployed legacy workflow is described below:

Rockingest captures uploaded guidebooks and monitored websites, extracts cited
climbing facts, verifies them and brings them to human review. Processing,
recovery and verified parser improvement run unattended. Once a human approves
facts, Rockingest delivers exactly those approved values and their source
evidence to RockDB automatically, including after the browser closes.

**Qualification status: major design failure, open.** Cabo da Roca's ingestion
does not reliably converge without engineering intervention. Unattended
ingestion remains unqualified until the requirements in the
[major design failure escalation](docs/MAJOR_DESIGN_FAILURE_2026-10-15.md) are proven.

**Discard the current scheduler and recovery design.** On 28 November 2026,
seven engine releases addressed individual stalls between 16:43 and 20:17 UTC.
Across all sources, Rockingest updated one previously imported climb and
delivered zero new climbs in that interval. The formal 48-hour run never started.

To qualify a replacement, all three frozen sources must finish within 48 hours
without engineering intervention. Independently check the imported climbs
against the source inventories and confirm their Rockexplorer delivery receipts.
See the [unattended ingestion qualification procedure](docs/UNATTENDED_QUALIFICATION.md).

## Product promise

Add supported files or monitored URLs. Rockingest processes each accepted source
fully unattended until its extracted facts are ready for human review and
approval. Humans add sources, review and correct the extracted facts, and
approve or refuse them. Rockingest owns every technical step between those
actions: capture, preparation and OCR, parsing, extraction, automated review and
verification, scheduling, retries, recovery, and any required technical repair.
Users do not need to keep the browser open or manually start, advance, retry,
repair, or resume processing. Monitored URLs repeat that workflow for each new
source version. Review feedback that requires reprocessing also resumes it
automatically.

Technical failures remain the application's responsibility. They must stay
visible and retain durable work while automatic recovery or remediation
continues. Missing evidence or unfinished processing never counts as completed
review. Actual human approval remains required; the application never supplies
it. Approve and submit seals exact values, evidence and the approving Platform
UUID. A durable delivery queue retries transport independently of the browser,
rechecking current Platform authority. Rockexplorer owns the shared climbing
records; RockDB presents them. No later technical action is required from the
source reviewer.

This is the required product contract. Current implementation gaps and the
acceptance criteria are recorded in
[Capture and document review](docs/CAPTURE_AND_DOCUMENT_REVIEW.md#unattended-processing-contract).

Rockexplorer owns authoritative climbing state. Rockingest never creates a second
authoritative catalogue or writes another application's SQL. Versioned approved-source intake is distinct from
the preserved strict V1 proposal boundary. Platform alone owns users, sessions,
roles, grants and exact approved-delivery authorizations.

## Source and fact workflow

The responsive Ant Design workspace at `https://rockingest.topomare.de` follows
the source through preparation, extraction, review and its final result.

- **Sources** groups rows by Ready for review, Processing and Approved.
  Ready for review means extracted facts need a human decision. Processing
  means capture, extraction, verification or recovery is underway. Approved
  means no new facts await review; URL monitoring continues and the row shows
  its next scheduled check. Ready facts take precedence over other processing.
- **Add and process** accepts mixed supported files and URLs. Names, editions,
  URL scope and schedule are optional. New URLs default to site scope and a
  30-day interval; each source can override that interval.
- **Categories** filter sources within each processing-state tab. Category
  names, descriptions, order and archive state are editable by users with
  configuration access; source operators can choose one or more categories during
  intake or from source details. Topos and Gyms are initial records, not code
  branches or an enum. New categories need no deployment. Unassigned sources
  remain visible under Uncategorised and continue processing normally.
  New uploads, URLs and accepted linked files are automatically categorised
  once captured content is available, using the active category names and
  descriptions and the configured extraction model. One durable task samples
  up to six pages (6,000 text characters each) and three images for sparse text;
  ambiguous or unmatched content stays Uncategorised. Original evidence and
  provider receipts are retained. Manual saves, including an empty selection,
  take precedence over automatic results. Existing sources can receive the same
  durable task through `source_categorization.backfill`, an explicit catch-up
  limited to 100 sources per call. It skips manual choices, existing assignments
  and sources with any prior classification task; repeating it is safe. Later
  monitored versions are not automatically reclassified. Renamed or archived
  choices are checked again before an automatic result is applied.
  Renaming preserves category IDs and assignments. Archiving prevents new
  assignments while keeping existing ones visible, and can be reversed.
  Each processing tab remembers its own category filter. Counts and filtering
  happen before pagination; linked files stay with their source family, so a
  matching child keeps its parent visible as context. Multi-category families
  can contribute to several category counts. Processing-state counts remain
  independent of the category filter. Category edits do not alter source
  evidence, extracted facts, approval or delivery.
- **Fact review** presents subjects as rows and facts as columns, alongside the
  original quote and captured page image. Coherent verified sections appear as
  they become ready. Search and Needs review focus attention. Select facts to
  approve and submit, reject, or correct through structured field controls.
  Corrections automatically queue verification before another decision.
- **Source versions** preserve immutable evidence and the original approval
  identity. Confident, verified unchanged facts carry their actual prior human
  approval. Changed, new, uncertain and completely verified removals require a
  decision. Partial captures never prove absence.
- **Settings** exposes new-URL defaults; multiple connected accounts for each AI
  provider; exact provider/model/reasoning assignments with optional ordered
  account preferences; observed attempt and token activity; and processing
  health with an optional administrative pause. Provider limits appear only
  when the provider reports them.

Source originals, rendered evidence, web manifests, captured assets, snapshots,
page versions and approvals are immutable. Ending or removing a source requires
confirmation; its recorded history and submitted receipts remain available.

Public climbing-facility coverage combines directories with municipal and public
operator pages in `data/facilities/portugal-monitoring.json`. Official Lisbon
facility, public-registration and outdoor-sports pages cover Casal Vistoso and
Vale do Silêncio; the IPDJ Jamor page adds its public-use conditions. These
bounded pages are checked weekly, with automatic publication disabled. Municipal
ownership alone does not establish public admission: review the facility's own
registration, booking or access terms. A park's opening hours are not necessarily
the climbing wall's supervised hours. School-only and private walls do not
qualify; artificial public outdoor walls do. None of these sources establishes
national completeness, and a queued capture is not acquired evidence. Time Out's
Vale do Silêncio listing and Pumpkin's Areeiro listing provide independent
public-access corroboration when municipal websites reject automated requests.
Retain their provenance as secondary sources; an HTTP 403 remains a failed
capture and cannot be represented as evidence from the municipality.

## Trust flow

1. File upload or bounded web capture stores immutable source evidence.
2. Deterministic parsers create cited candidates, never truth.
3. Provider-neutral controllers add and verify candidate evidence.
4. A human decides exact facts using an authenticated Platform browser session.
5. Rockingest seals canonical JSON, source bindings, evidence hashes and the
   actual approver; Platform authorizes that exact delivery.
6. A machine transports only the immutable approved payload. RockDB verifies
   current Platform authority, Rockingest's native approval proof and its own
   source-copy receipts, then appends an intake receipt.
7. RockDB curators own matching, linking and canonical publication. Historical
   strict V1 proposals retain their existing contract and provenance.

Services cannot supply human approval, and browser request bodies cannot supply
identity. Access, closure, approach, parking,
hazard, and other safety-sensitive facts always remain explicit review items.

## Browser boundary V3

The public gateway exposes only static application assets, Platform auth plus
the four strict `review`, `operate`, `submit`, and `configure` projections, and
the `/api/workspace/v1` façade. Raw internal, historical review, Catalog, and
model-administration routes return 404 at the gateway.

Every workspace request freshly verifies the exact Platform session and
permission projection. The UUIDs must match. Mutations require canonical Host
and Origin, the exact session cookie, a matching CSRF cookie/header, and no
browser `Authorization` header. Mutation bodies cannot supply identity fields;
audit attribution comes only from Platform.

## Provider-neutral runtime

Settings has four tabs: Tasks, Accounts, Models & results, and Sources & system.
Each of the seven tasks has an optional exact primary configuration and an explicit
ordered fallback list. Each entry pins provider, model, access method, endpoint and
provider-native reasoning settings. Empty controls use provider defaults. There
are no Rockingest categories, shared effort presets or automatic model choices.
Preferred accounts run in order, then the optional global preferred account, then
other suitable accounts for that entry. An unconfigured task waits for configuration.

Native API adapters cover OpenAI, Anthropic, Google, xAI, DeepSeek, Qwen, Mistral,
Meta, Kimi, Cohere, Z.ai, MiniMax, and compatible endpoints. Official subscription
clients are release-pinned: Codex `0.159.3`, Claude Code `2.1.286`, Gemini CLI
`0.62.0` and Grok Build `1.0.49`. Account catalogs and documented provider contracts describe their native
controls. Unknown models can use provider defaults and discovered controls after
an access check; model names never imply a capability category.

Account cards and selectors show provider logos, email and access type. Provider
sessions supply subscription identity; new API connections require a user-supplied
email, editable without re-entering the key. Identity lookup failures do not block
model discovery. Credentials remain private files. Subscription children receive
isolated staged caches and read-only evidence; same-account refresh is atomic.
Public provider egress permits HTTPS and rejects private/host destinations. A
separately commissioned internal model service can use only
`http://rockingest-local-model:8000/v1` through the optional local-model overlay.

Configuration saves queue bounded background access checks. Browsing catalogs does not
run inference. Checks prove access to the exact model and native settings and required
modality, not task quality. Every execution pins its actual account, provider,
model, native settings, configuration revision, selection basis and receipt. Independent
task checks and attributable human reviews can exclude unsuitable configured entries; request
success or agreement between models cannot. See [task routing](docs/TASK_ROUTING.md)
for evidence rules and current assessment coverage.

Accounts stay connected when they are not preferred. Disconnect archives the
connection, deletes its credential, and removes its preferences. Active work
blocks disconnect; saved preferences do not. Provider usage remains observed
request/token data, with no generalized subscription quota estimate.

Heavy work shares a PostgreSQL advisory lease
and starts only below the configured one-minute load threshold with sufficient
`MemAvailable`. Compose also bounds CPU, memory, PIDs, capabilities, filesystems,
tmpfs, secrets, and networks.

## Production and rollout

[`ops/production/compose.yaml`](ops/production/compose.yaml) is the state-host
production Compose input. The direct release command stages a clean `main`
commit and builds only the image roles named for that change. It retains
completed images, source bundles, and migration checkpoints, so a failed
activation can resume without repeating completed builds. See
[Direct releases](docs/DIRECT_RELEASES.md) for the exact commands.

The database and evidence remain in persistent storage. A schema or database
access change uses `--migrate`, which saves a verified database dump before
running append-only migrations. A failed activation restores the prior Compose
environment and images; applied migrations are never reversed.

The former release authority, signed seven-image inventory, registry
publication, and restricted GitHub deploy path are retired. Recovery execution
remains a separate bounded operation selected by the host profile. The local
Restic repository and off-host recovery coverage protect persistent data.

See [the operations runbook](docs/OPERATIONS.md),
[architecture](docs/architecture.md), and
[ownership inventory](docs/ownership-inventory.md) for runtime details.

## Repository layout

- `apps/api` — capture, review, workspace façade, proposal, operations, and
  monitoring API, exact approved-fact delivery and private provider broker client.
- `apps/web` — Ant Design/Lucide Sources, fact review and Settings UI.
- `packages/core` — candidate and extraction schemas.
- `workers/ingestion` — parsing, review, campaigns, and queue controllers.
- `workers/web_capture` — bounded SSR capture and immutable snapshots.
- `workers/auto_patch` — isolated parser-improvement image.
- `db/migrations` — append-only Rockingest workflow schema.
- `ops/production` — production Compose, launchers, and units.
- `ops/direct-release` — resumable targeted build and deployment.
- `ops/integration` — Platform-owned route, egress, and alert declarations.

## Development and checks

Copy [`.env.example`](.env.example), provide five pairwise-distinct URL-safe
database passwords, point the development controllers at a disposable ChatGPT
auth directory, and use only the development Compose file:

```bash
cp .env.example .env
npm install
docker compose -f compose.development.yaml up --build
```

Useful host-safe checks are:

```bash
npm --workspace @topomare/rockingest-api run typecheck
npm --workspace @topomare/rockingest-web run typecheck
node --test scripts/tests/*.test.mjs
python3 -m py_compile workers/ingestion/src/climbing_ingest_worker/*.py
```

Database, Docker, restore, browser-runtime, and image-boundary tests require
appropriate isolated infrastructure. Direct release snapshots and completed
images are retained for reuse; production evidence is never cleanup material.

Before another soak, run the complete [stack qualification suite](docs/STACK_QUALIFICATION.md).
Only its successful `--phase all` receipt qualifies a source snapshot. A clean
queue, passing unit tests or an individual browser check is insufficient.

## Shared display preferences

Theme and interface language are shared with the Hub and its other child apps
in the same browser. Each app can change either setting. The default is dark
mode and Portuguese, independent of the operating system or browser language.
The presentation-only `topomare-ui-preferences-v1` cookie is scoped to the Hub
hostname; children are deployed directly under that hostname. It contains no
identity or authorization data. Visible tabs refresh within 1.5 seconds and
background tabs refresh on focus. React pages keep their forms and drafts.
Interface translations preserve user-entered names, messages, and evidence.
Unknown extension metadata falls back to English.
