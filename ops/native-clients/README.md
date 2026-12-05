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