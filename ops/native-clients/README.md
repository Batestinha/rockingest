# Native provider client pins

This file set belongs to the normal external-engineering/release path. All
carrying images use one immutable `pins.json`, with exact official stable npm
tarball URL, SHA-512 SRI, SHA-1, metadata digest and version. The applicable
Linux x64 platform package(s), including native aliased Codex, are separately
pinned. The automation role has the same three providers as before; the
engine additionally carries Grok. The Debian glibc profile explicitly does
not install the separately pinned Claude musl artifact. An unsupported
architecture fails instead of downloading an unpinned native executable.

Build with the existing guarded release tool, not an independent builder.
The same stock installer supports an empty private staging prefix:
`node ops/native-clients/install.mjs engine /absolute/staging/prefix ops/native-clients/pins.json`
(or `auto_patch`). It streams official HTTPS tarballs directly and checks SHA-512/SHA-1 before
extracting into the package prefix; no npm pack, repack, cache rewrite, or
unbounded install script. The default aggregate active I/O pacing is 4 MiB/s
(`ROCKINGEST_NATIVE_IO_MIB_PER_SECOND`, 1–16); an independently provisioned
read-only exact tarball directory can be supplied using
`ROCKINGEST_NATIVE_TARBALL_DIR` (files named <sha1>.tgz, always reverified).
One archive is downloaded and removed at a time. Streaming extraction avoids
a second full unpack/tree and does not fsync every small file.

Claude uses the official hard-link binary placement. Grok uses the official
portable sibling native executable link with streamed, verified Brotli
decompression; it does not duplicate the large binary into a transient HOME
or install user-specific config. Both claimed installed native binaries are
reopened by actual digest and version. Grok's exact regular @iarna/toml
dependency and Gemini's official optional @lydell/node-pty wrapper and Linux
artifact are separately pinned and checked. Gemini's other optional legacy
PTY and OS keychain packages are not part of this private isolated
tool-free native profile; no unpinned build scripts or system keychain
access are introduced. An upstream dependency/entrypoint change outside
these declared supported Linux shapes fails before an image can qualify.

## Guarded daily role package/release adapter

The daily maintenance coordinator consumes the trusted, root-owned
release-decision contract including the candidate clean isolated Git source,
the corresponding current direct-release Git source, exact candidate commit
and tree, stage path, current signed RockSuite release SHA, official metadata
receipt and native pin file SHA. The unattended candidate modifies only
ops/native-clients/pins.json; changes to the installer, Dockerfiles, schemas,
reader, verification or routing policy require their own ordinary release.
A clean locally prepared candidate is allowed before qualification. The
ordinary stock build expects its isolated local main ref to point to that
candidate; the remote main is not changed at this stage.

The stock adapter commands are:

    python3 -B ops/native-clients/release.py plan --plan <decision.json> --sha256 <decision-sha>
    python3 -B ops/native-clients/release.py build --plan <sealed-plan.json> --sha256 <plan-sha> --role engine
    python3 -B ops/native-clients/release.py build --plan <sealed-plan.json> --sha256 <plan-sha> --role automation
    python3 -B ops/native-clients/release.py qualify --plan <sealed-plan.json> --sha256 <plan-sha>
    python3 -B ops/native-clients/release.py promote --plan <sealed-plan.json> --sha256 <plan-sha> --qualification <qualification.json> --qualification-sha <sha> --approval <approval.json> --approval-sha <sha>
    python3 -B ops/native-clients/release.py verify --plan <sealed-plan.json> --sha256 <plan-sha> --qualification <qualification.json> --qualification-sha <sha>

The coordinator's actual route catalogue/canaries separately populate the
native-client release approval, binding exact immutable images, route, account,
model, reasoning settings and tasks. A preserved current assignment requires
successful current-route verification but no claim of an improved model.
Changing assignments requires a separately qualified independent paired result.
No task-supplied commands, model credentials or provider traffic enter role
packaging or offline image verification.

Each plan reads the actual current direct source and immutable engine and
automation identities. A source-only operations integration may retain an
earlier immutable engine image iff its exact ancestor changed only documented
operational (not package/installer or runtime) source paths. The package image
revision is kept distinct from the deployed source commit. A normal daily
candidate adds one verified fresh-prefix package layer over the exact active
engine base; all four canonical client command paths point to the newly
verified package bytes. The previous inherited package layers still exist
and are not represented as deleted. The automation image uses the stock
complete build for genuine dependency changes, with three applicable provider
clients (Grok currently engine-only). Both are independently probed in
networkless read-only containers as their actual unprivileged role UID,
including exact installed official artifact and CLI verification. No
automated compaction or base replacement occurs near the layer cap.

Deployment uses the stock direct-release command, after the coordinator
successfully publishes the checked fast-forward source commit to authenticated
remote main. The adapter re-reads remote main under the activation lease,
verifies the staged current release and private assignment/role evidence,
and uses --expected-current with exact immutable engine and automation refs.
The active native schema, settings, signed public app set, four retired
automatic units, six-role topology and other images stay unchanged.
Rollback uses the matching previous clean source and exact immutable prior
engine and automation refs through stock direct-release; an elapsed canary
cannot invalidate that existing rollback authority. If a prior automatic
role is not actually reconstructible/immutable, normal daily qualification
holds rather than pretending rollback readiness. The one-time disabled-role
migration from the historical missing tag is a separately evidenced operator
transition, not a daily default.

Use the same plan after a pressure deferral: exit 75 and the typed deferral
state give the next fresh nonstarving pressure witness trigger. Completed
role receipts are verified and reused; a known published exact manifest can
resume qualification after interruption without rebuilding. Unknown prior
publication, conflicting tag, nonidentical current source, cancelled build
without an authentic immutable result, altered role receipt, or no rollback
image remains an explicit hold. Never retry a cold build simply because
pressure refused it. Every heavy build uses the installed shared
topomare-guarded-build and a realistic independent expected growth. Watch
exact buildx child PID; at a protected pressure deferral or >8 kernel full
admit no next step. No direct owner or source writes and no source import
activation arise from the adapter.
