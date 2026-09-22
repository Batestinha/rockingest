# Local releases

The local bare Git repository is authoritative. GitHub is an optional mirror,
disabled by default; GitHub Actions, pull requests, GHCR, OIDC signing and
Cloudflare delivery are not prerequisites for new local releases.

The reviewed authority lives at `/usr/local/libexec/topomare-rockingest-release`.
Its root-owned configuration is `/etc/topomare/rockingest/local-release.json`.
Source, build inputs, registry storage, image archives, verification logs and
promotion journals live below the encrypted
`/srv/topomare-data/release-authority` directory. The private registry listens
only on the host-scoped `169.254.74.1:5055`, requires client certificates, and disables deletion.
Signing uses the existing host-profile SSH signer; signing keys never enter
candidate containers or the application.

## Parser promotion

1. The automation worker freezes the triggering fixtures before asking Codex
   to change parser code. It exports a single-parent Git bundle and an immutable
   request, then records `promotion_queued`.
2. The authority copies and validates the bundle, fixtures, exact parent/tree,
   file modes, size and parser-only allowlist. It rejects a stale base.
3. Independent containers reproduce the failure on the base and pass the
   candidate, protected tests, application checks and integration checks.
   All seven images carry source labels, SBOMs, provenance and vulnerability
   results. Missing, skipped or failed required checks prevent promotion.

Before building those images, the authority runs the JavaScript and ingestion
worker suites against the candidate source in a retained local automation image
when its dependency inputs and test runner are unchanged. This catches common
source failures in minutes. It then repeats every required check against the
newly built image; the early check never substitutes for release verification.
4. A database compare-and-set fences cancellation as `promotion_committing`.
   Git advances `main` by compare-and-set to the exact tested commit.
5. Signed Inventory V4 and the signed deployment bundle pass the restricted
   delivery consumer. The coordinated release changes Rockingest while
   retaining the other services' exact bindings. A backup precedes activation.
   Ten continuous healthy minutes precede the successful deployment receipt.

All eligible risk levels follow this machine gate. Operations displays the
eligibility decision, exact diff, checks, source and deployment/rollback
receipts. No human code-review approval is required. Human review and Final
Stamp still govern publishing climbing facts.

The durable journal resumes interrupted verification, Git promotion and
deployment. A health failure restores the previous runtime and creates a
forward revert commit; successful deployment records remain immutable.
Rollback refuses to overwrite a newer canonical commit or coordinated release.
An unrecoverable rollback writes `PAUSED.json`; repair the concrete failure and
verify the active release before removing that operational pause.

## Recovery and operation

The recovery executor receives a bounded Docker archive with a locally signed
manifest over pinned SSH. It verifies the signer, digest, archive bytes and
image configuration before import. It uses a dedicated Docker engine and
fixed tmpfs capacities. No registry credentials or online verification service
are required. Historical GHCR references may identify locally retained images;
the recovery manifest explicitly records that these are retained legacy bytes.

Invoke only the reviewed launcher:

```
sudo /usr/local/libexec/topomare-rockingest-release/ops/local-release/launcher consume
sudo /usr/local/libexec/topomare-rockingest-release/ops/local-release/launcher release EXACT_COMMIT
```

The timer shares the host heavy-work lock and defers under memory/load pressure.
Do not run a second release controller or prune Docker globally. Retain the
active and previous verified images and all signed source/receipt bindings.
Scanner database refresh is explicit and uses the pinned scanner with the
public ECR database source. Normal builds use retained, checksum-verified
Restic/Gosu/Caddy archives; their upstream URLs are provenance and refresh
inputs, not build-time network requests. Historical workflow files are under
`docs/retired-github` and are not runnable Actions workflows.

Before activation, `artifact-recovery.py` retains the candidate images and the
current Rockingest, Platform and RockDB images, then backs up that exact closure,
source history, build inputs, configuration and Rockingest backup repository to
the existing encrypted Restic repository on the recovery machine. It restores
the snapshot onto encrypted scratch storage and verifies its archive hashes
and Git history. `cold-images.py` loads and executes those restored image bytes
in an empty, bounded Docker engine in a network namespace with no routes.
The database restore rehearsal separately checks the actual application data.
Its temporary backup container needs `DAC_OVERRIDE` to remove restored scratch
directories whose application ownership and private modes Restic preserves.
The source evidence mount remains read-only; the grant does not change the
recovery executor, image signatures, or the application's runtime permissions.
Provider recovery binds Rockingest's current `runtime.env`, the literal RockDB
release environment link and its immutable target, and both source-evidence and
health-compatibility service drop-ins. The environment target is explicitly
included even when it belongs to an older coordinated release set. Restored
absolute links are checked within the restore directory and never followed into
the live host. Existing V1 provider receipts remain readable; new receipts use V2.
After the health gate, the signed deployment receipts and activated configuration
receive a second encrypted snapshot. The authority reads the receipt files back
and compares their exact bytes before marking activation complete.

The release authority preserves signed evidence and defers when the configured
128 GiB artifact budget or free-space reserve is reached. Retention requires at
least ten verified releases and thirty days; it never automatically removes
active or rollback images, source history or signed receipts. Restic storage
keeps its separately provisioned quota and retention policy.

Initial host admission still defers immediately when another heavy job, memory
pressure, or load prevents work. Between qualification stages, the authority
keeps the heavy-work lock and rechecks the same admission limits every fifteen
seconds for up to ten minutes. This lets load from image validation or the last
check subside without restarting completed stages. Persistent pressure still
returns temporary failure (exit 75); other errors fail immediately.

Hosts whose default Docker address pools are full can set the optional
`verificationNetworkSubnet` in the root-owned authority configuration to an
unused, aligned private `/28`, for example `10.253.92.0/28` after checking local
routes and Docker networks. The authority passes it to the sequential browser
and backup/restore checks. Their networks remain internal and ephemeral; Docker
rejects an overlap rather than reusing a production network. Direct invocations
of those two test scripts accept the same subnet as
`ROCKINGEST_TEST_NETWORK_SUBNET`. This setting does not change application
networking or weaken any release check.

The 10 GB upload acceptance test uses a disposable 12 GiB filesystem below its
release attempt for upload output, with a 512 MiB container memory limit. The
runner accepts only the exact local API image, disables networking, and removes
its labeled container and mounted test filesystem on completion or failure.
It reserves the output blocks only when the configured bulk-volume free-space
minimum remains available. The loop device uses 4 KiB sectors and direct I/O
to avoid duplicate backing-file page-cache accounting. Process temporary files
stay in a separate 32 MiB tmpfs. The test loop device gets a strict 64 MiB
write-back cache budget, restored before detaching it; host-wide policy is unchanged.
If container termination or unmounting cannot be confirmed, cleanup preserves
the named test filesystem and reports failure for operator recovery.

The recovery machine retains a dedicated encrypted key escrow under
`/srv/topomare-recovery/rockingest-authority-escrow`. Its age identity is sealed
to that machine's host key and TPM2 PCR7. The escrow contains the existing host
release signer and encrypted-backup access keys. Verification recovers them in
RAM, proves a signature and opens the backup repository without network access.
The storage class retains every key version, refuses more than ten versions or
16 MiB, and permits only root-owned encrypted files and verification receipts.
Its consumer is `ops/local-release/key-escrow.py`; it never prints key material.

Commissioning is complete only after full image and integration verification,
a signed recovery transfer and restore, encrypted artifact backup, a cold
recovery with GitHub unavailable, and a healthy production activation. Record
the resulting receipts; do not infer completion from unit tests or warm caches.
