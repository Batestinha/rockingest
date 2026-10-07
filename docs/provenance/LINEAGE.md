# Extraction lineage

Rockingest was created without modifying a source checkout. The standalone
repository was cloned with `--no-hardlinks` from the clean advanced release,
its inherited remote removed, local branch named `main`, and empty private
destination configured as `git@github.com:Batestinha/rockingest.git`. No push
was performed.

## Selected baseline

- path: `/home/sidecar/climbing-guide-ingest-release-20260818`
- commit: `79a8015794aaf1c6bcf7a11fbc88692e9ad03a85`
- tree: `9024c4955e6d38fc1d6b2c8d6c8e4b99a803e162`
- extraction status: clean

This lineage already combined production/release hardening, browser Final
Stamp, migration-ledger integrity, immutable guidebook/web evidence,
candidate/review/training flows, parser auto-patch, and sealed Catalog proposal
snapshots.

## Supporting clean provenance

| Checkout | Commit | Tree | Status |
| --- | --- | --- | --- |
| browser-ui-20260818 | `5dedcc12d7730e2c472462b1f1c6a1de8b38042c` | `120da119496f8cbd02dccbf3a1f3e3b7862484b7` | clean |
| catalog-bridge-20260817 | `3550f7f88747e5942e9f225403ef6a85a8fecbbb` | `c3b403e036721769a6f31e292757e75e800d93a0` | clean |
| integration-20260818 | `54cf834218ef9f6c605ca0a09fd2c3789ed95b24` | `31a2d278f0ecc008b529a67f156c8e9f52211723` | clean |
| migration-ledger-20260818 | `bbc2a2472a66c539da49c37e2c2652b8a9a6d334` | `bedc636abad40f705e6f8cc2e82d3f3817cc90bb` | clean |

These clones were provenance evidence only and remain untouched.

The extraction baseline was reviewed against historical Platform `7faa293` and
RockDB `373d06bc8606bf78a14d73565f13ba1c7a91fd57` commits. They are lineage
evidence, not production pins. Every release now requires full 40-character
deployed provider commits through `TOPOMARE_PLATFORM_CONTRACT_COMMIT` and
`ROCKDB_CONTRACT_COMMIT`; the executable verifier must find Platform browser
boundary V3, including review/operation projections, and RockDB proposal V1 at
those exact commits.

See `DIRTY_WORKTREE.md` for the newer uncommitted authority and explicit
preservation/exclusion decisions.
