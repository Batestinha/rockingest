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
(or `auto_patch`). It downloads only exact official tarballs through npm, verifies
their actual digests, installs from the verified top-level tarballs and checks
actual installed platform files against their original tar archives in one
streaming pass. Claude's postinstall replaces its stub; the resulting binary
must equal a verified Linux platform artifact. The other declared entrypoints
must equal actual release tar bytes. All versions are independently executed
using an empty home. No account, provider grant or model call is used.

The fresh prefix contains the existing conventional `bin`, `lib/node_modules`
and `share/rockingest/native-client-build.json` paths. The final image reopens
the exact manifest and build receipt using the actual runtime identity and
network-disabled `node ... install.mjs verify ROLE PREFIX PINS`, checking
critical platform file hashes and all actual declared CLI versions. This
receipt is not an account or vision/schema commissioning. No activation until
the normal credential-isolation and independently commissioned model/route
checks, and all other release gates, pass.

Portable controls: `node --test ops/native-clients/install.test.mjs`.
The actual pinned Codex offline startup probe remains
`engine/tests/test_guide_native_startup.py` (set GUIDE_PINNED_CODEX to the actual
native executable, not the npm wrapper for the deliberately PATH-isolated
probe).
