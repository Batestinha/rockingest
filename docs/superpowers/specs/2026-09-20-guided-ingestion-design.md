# Rockingest workflow repair

The operator must be able to capture a file or monitored URL, follow extraction
and Codex review, review the source evidence and applicable reconciliations,
record a human Final Stamp, and submit a sealed proposal with a persistent RockDB
receipt. All existing web workspace functions are in scope: evidence, editions,
source priorities, reconciliation, campaigns, and parser improvement.

## Confirmed product choices

- Provide a guided journey for each source, with its next action, prerequisites,
  failures, and links to the relevant review tools.
- Codex candidate review remains required. Do not add a manual candidate
  promotion bypass when Codex is unavailable.
- Rockingest does not need manual route-line drawing on rock photos. Preserve
  immutable images and extracted visual evidence for inspection, target linking,
  and review; remove manual topo creation and geometry drawing from the UI.
- Show edition, reconciliation, and geographic evidence work only when relevant.
  Existing per-subject publication prerequisites remain authoritative.
- Deploy through the signed local release authority in two releases: ingestion
  recovery first, then the full guided workflow and remaining fixes.

## Design

Keep Ant Design and Lucide. A source workspace keeps the selected source in the
URL and through stage changes. Its stages are capture/extraction, Codex, evidence
review, Final Stamp, and Catalog submission. Evidence review contains the
existing source, edition, reconciliation, and geographic tools in source context.
Operations remains available for queues, failures, campaigns, settings, and
parser improvement. Actions show meaningful blocked reasons and take the
operator to a specific item, rather than a generic unfiltered screen.

Preserve Platform's exact browser identity and permission projections, human
stamps, immutable originals and revisions, and RockDB's sole Catalog ownership.
Add source filters and read-only status projections where needed; retain the
current versioned proposal contracts. The development mobile app is outside
this web workspace change.

## Evidence and acceptance

Production at 96ccef957 has one source, two failed runs, and no downstream
candidates, review subjects, or receipts. One failure attempted a model download;
the latest failure cannot read a pinned model as UID 62005. A swallowed worker
exception makes the host job report success. Authority main 4da192b65 already
fixes model permissions and the missing pending-work probe, but its previous
build launcher failed before building.

Verification must exercise the final nonroot image with networking disabled,
then file and URL flows in isolated infrastructure, all relevant existing
integration suites, and browser navigation/review behavior. Production recovery
must use the normal application/worker flow; human stamps and submissions must
not be impersonated by infrastructure automation.
