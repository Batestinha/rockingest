# First engine native payload — hosted package preparation only

The dedicated Actions job `Native client hosted payload (engine)` is
limited to the exact branch
`qualification/native-client-hosted-payload-bba46bfd` in
Batestinha/rockingest and the same ref for manual runs. It mounts only the
two hash-pinned committed official package inputs into a disposable,
exact official Linux amd64 Node runtime. There is no production data,
registry credential, model account, API inference, source import or
BuildKit/image build. Workflow permissions are contents:read;
checkout discards credentials. All downloads happen through normal
stock installer integrity checks, including pinned optional platform and
runtime dependencies. The prior publicly representable compact stdout
digest is a precise reproducibility requirement, not a supplied receipt.
The actual stock installation runs afresh off-host.

The stock runtime verifier checks the actual executable and package
receipts. The workflow makes only the same eight canonical links and two
Git inputs as the initial engine payload. It tars those selected paths,
not the full runtime. A deterministic native-only gzip uses the normal
stream filter (no host pacing required on the hosted runner); the
ordinary verifier reopens the entire layer, its compressed digest,
uncompressed OCI diffID, file modes, ownership, links and complete
executable receipt. An exhaustive file/member inventory records SHA-256
for every regular file and actual link targets. The sole retained
Actions artifact (compression level zero, two-day retention) contains:

- native-client-payload.json, the bound run/commit/tree, official pins/
  installer/Node, actual stock receipt, full gzip digest, size and
  uncompressed diffID, complete index of ordered 8 MiB chunks;
- installer-stdout.json (raw compact line plus LF), stock-installer-receipt.json
  and stock-runtime-receipt.json, native-members.json;
- chunk-00000.bin … in exact offset order, tail may be shorter.

All named evidence is hashed. The receipt hash for compact stdout omits
only its single terminating LF. The role is **engine** only. Every
output file is actual hosted material, not a BuildKit cache result or
released image.

Before any on-host use, independently authenticate Actions source,
attempt, successful conclusion, artifact digest and member roster.
Require exact normal pinned source inputs, expected stock/whole image
ancestry/executable checks, verified compressed and uncompressed layer
bytes, actual guarded registry publication, nonroot role smoke,
isolation and commissioned canaries. Use normal release authority,
never activate based on this artifact alone.

Portable local controls: `python3 -B ops/native-clients/test_hosted_payload.py`.
No native install/download is performed in these tests.
