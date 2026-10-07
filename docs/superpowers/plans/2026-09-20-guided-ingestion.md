# Guided ingestion implementation plan

**Goal:** Restore working ingestion and make every web workspace workflow
reachable in the context of its source.

**Spec:** `docs/superpowers/specs/2026-09-20-guided-ingestion-design.md`

**Architecture:** Keep the existing API façade, immutable review services,
worker queues, React components, and signed release authority. Add a source
journey and source-scoped navigation. Repair failures at their owning boundary.

**Constraints:** Ant Design/Lucide; Codex before candidate Final Stamp; exact
Platform session; RockDB proposals only; immutable evidence; bounded isolated
application execution; no manual photo route drawing.

## Task 1: Recover extraction

- [ ] Build the worker and release-harness repair through the normal authority.
- [x] Verify pinned offline models and real PDF parsing as runtime UID.
- [ ] Resolve any failed required release checks without suppressing them.
- [ ] Release the verified images, observe the required health window, and
  recover the failed source through the existing application workflow.

## Task 2: Correct failure and review handoff contracts

- [x] Add a regression test for a run-once worker that records a failed job but
  exits successfully; return failure after recording the durable failure.
- [x] Test proposal selection by proposal UUID and source UUID after Final Stamp.
  Fix the query and add a strict optional sourceDocumentId filter.
- [x] Add source filtering to workflow-status and a review-authorized read alias.
  Test missing/invalid source IDs and permission boundaries.

## Task 3: Guide the source journey

- [x] Add typed URL navigation for source, stage, selected review item, and immutable snapshot;
  test refresh/back/forward and next-action routing.
- [x] Build a source journey with progress, relevant evidence tools, explicit
  Codex blockers, and links to stamp/submission/receipt actions.
- [x] Pass source context into candidate review, reconciliation, evidence,
  editions, and relevant operations. Honor each Platform permission independently.
- [x] Remove manual topo creation and photo-line drawing; keep evidence viewing
  and review. Retain access-map tools only for relevant geographic evidence.
- [x] Align README and UI descriptions with the actual resumable intake and
  guided review workflow.

## Task 4: Verify and release the full workspace

- [ ] Run relevant API, web, worker, capture, reconciliation, evidence,
  publication, campaign, and parser-automation checks in isolated containers.
- [ ] Exercise file and monitored-URL browser journeys, interrupted upload,
  failed parsing, Codex blocked/retry, stale reviews, source conflicts, stamp
  handoff, submission failure, and exact replay receipts.
- [ ] Review the complete diff independently, fix substantive findings, then
  publish through the normal signed authority and verify live health and queues.

## Review focus

- Source context survives navigation and cannot select another source's item.
- Review-only and operate-only accounts receive accurate available actions.
- An infrastructure exit code cannot conceal a failed ingestion run.
- Codex unavailability never appears as successful or completed review.
- Historical visual evidence remains inspectable after drawing controls vanish.

## Progress

- 2026-09-20: Source authority identified; isolated local branch created from
  4da192b65. Normal-authority build started as
  `rockingest-workflow-repair-build-4da192b-20260920.service`.
- That build deferred before image construction because the state volume lacked
  the required 27 GiB of available space. Disposable build caches were pruned;
  obsolete worker image caches were archived with verified SHA-256 hashes and
  their original registry manifests. Active images and retained provenance are
  protected. Production remains on 96ccef957 until signed activation succeeds.
- Repair commit `20dacdf` also fixes automation model permissions and checks
  model access as each actual runtime UID during image construction. Three
  worker tests pass, including durable failure followed by a nonzero exit.
  A real native PDF extraction passed without networking as UID 62005; the
  automation model manifest passed after dropping to UID 62010.
- Isolated PostgreSQL API qualification: 295 passed, 0 failed, 20 skipped.
  The source workflow subset passed all 19 tests, including exact snapshot
  selection, foreign-source rejection, rejected Final Stamps, and 1,200-candidate
  source counts. A stale Catalog transport-loss test fixture now supplies the
  required synthetic Platform session; the upload test has a 2 GiB logical
  tmpfs to satisfy its 1 GiB free-space check within the 1,536 MiB container.
- Web typecheck/build and all 30 web tests pass. Chromium source-journey checks
  pass for stamp handoff, submission failure/retry, persistent receipt, source
  isolation, refresh/history, review-only access, failed extraction, page
  pagination, and preserved drafts/selections when a newer snapshot arrives.
  Fifteen existing reviewer scenarios pass, including no photo drawing tools,
  preserved extracted geometry, geographic access tools, and unsaved-draft
  navigation. Browser fixtures use isolated synthetic API responses.
- Independent review completed; source snapshot pinning, stale response
  handling, submission retry, rejected decisions, and source filtering findings
  were resolved. Remaining work is the complete authority gates, both signed
  releases, and production intake/Codex recovery verification.
- Default Docker subnet allocation is exhausted by active production networks.
  The first worker build was stopped before verification to repair two release
  test harnesses that depended on that allocation. An optional private `/28`
  authority setting now selects their isolated test subnet; all 25 targeted
  network validation and existing boundary/recovery policy tests pass.
- The real signed web/gateway boundary smoke also passed with the configured
  `10.253.92.0/28` test network. Independent review found no blocker in this
  change. The existing provisioning consumer installed authority `8835fcc`,
  containing only the worker repairs and this release-test configuration.
  Normal qualification built the database and API images, then was paused to
  correct the upload acceptance harness. The guided UI remains a separate
  release based on the worker repair.
- The required 10 GB upload check attempted to write into a 320 MiB tmpfs and
  reproduced ENOSPC. Its replacement uses reserved, bounded disk output while
  preserving the original 512 MiB memory limit and RSS assertion. Targeted
  tests cover allowed image/path inputs, retained disk reserve, Docker failure,
  foreign container ownership, and failed removal. The full 10 GB fixture passed
  in 479 seconds with the original 512 MiB memory/RSS gates; cleanup removed its
  filesystem and restored its device policy. All ten targeted validator/cleanup
  tests passed. Authority `80e6075` is installed and its normal worker build is
  running with retries only for resource deferral (exit 75).
- Production readiness is blocked by stale backup/restore receipts. The
  repository already supplies daily backup and monthly restore-rehearsal units,
  but they were not installed. These four units are now installed and loaded;
  their timers remain disabled until signed rollout. Enable them and the already
  installed local-release timer after commissioning.
- A final visual review found that completed sources without a separate evidence
  projection still displayed unfinished evidence work. Three regression tests
  reproduced that error and now pass. The display requires current, complete
  evidence when a projection exists and retains unavailable/incomplete blockers.
  All 33 web tests, typecheck, and the production build pass in bounded local
  containers. Independent review found no blocker; review and submission gates
  remain unchanged.
