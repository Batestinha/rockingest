# Bounded compiler subprocess reuse

The website foreground assembly pass may issue many calls to the same Node assembler (in particular at each outbox Graph validation and scoped rebuild). Use a session only for this existing synchronous pass. The compiler starts a child lazily with a versioned binary-pipe handshake and keeps it for at most 16 admitted calls, 128 MiB cumulative input, or 45 seconds before admitting the next call. It is closed at unwind, on failure or on rotation. Startup is included in the existing 90-second operation timeout. Only stateless synchronous operations are eligible; network/routing operations remain isolated one-shot calls. A legacy bundle without the handshake can still use the ordinary CLI, but no request has been sent to that old process. The fallback is disabled for the remainder of that local session rather than repeatedly starting it. Once a complete or partial request has been dispatched, a child error, malformed response or timeout is a failed operation, never an implicit automatic retry.

There is **no snapshot/result cache in the child**. Each length-bounded request includes the same complete JSON bytes the one-shot compiler receives, including the exact caller-supplied snapshot and raw proof when present. The same validator and graph functions run against those bytes on every call separately. No change to graph/source/reference binding, source/owner receipts, candidate approval, settlement checks, DB writes or offer/send logic. The compiler continues to use the same Node heap cap, bounded input/output sizes and error classifications. Only import/startup and hot runtime code are shared. Session locality prevents concurrent independent workers from sharing a process. The existing Python owner capture cache, freshness and authoritative send validation are unchanged.

A real retained Espinhaço local cold comparison on 145 owner records (3,057,294 serialized snapshot bytes) and six actual historical envelopes gave these six-operation totals including startup:

| operation | one-shot | scoped session | byte-identical results |
| --- | ---: | ---: | ---: |
| validateGraph | 5.320 s | 2.534 s | 6/6 |
| validate | 2.138 s | 0.499 s | 6/6 |
| deliveryRulesVersion | 1.655 s | 0.232 s | 6/6 |

An intentional change to one actual referenced container's revision (7→8) was refused by both paths with `source_context_changed`; the following original request again returned byte-identical output. This is a controlled local benchmark, not a new owner delivery or guarantee of production throughput. No change to source rules was made. See `engine/tests/test_assembly_session.py` for transport, stale-source, timeout, compatibility and rotation controls; the optional real bundle test is enabled by `ROCKINGEST_ASSEMBLER_TEST_BUNDLE`.

### Source photograph occurrence accounting

Every attributed website appearance has its own assembly-photo or current
receipt-photo accounting result. A sealed original/Catalog registration or a
current, edition-bound cleanup preparation is necessary to connect a source
appearance to the exact root media. An authentic delivered envelope is not
itself a current public card check: the independent publication checker remains
the only authority for `public_verified`. Missing mappings, unavailable
source frames and repeated unscoped frames remain typed per-view holds even
on an already-received climb. These new fields are additive, not a replacement
for line or all-view verification. A dedicated SELECT-only observer database
role must include the existing Catalog registration/asset tables if it is
configured to reopen gallery projection proof.

An embedded historical printed key can identify a photograph independently of
a complete route stroke. The ordinary reader requires matching named catalogue
identity on both captured languages, the same local printed label, a read
original numeral, native original and crop-byte/pixel equality, and an existing
physical parent. Only the photo fact is staged: no grade, topology or location
is inferred. It uses regular whole-original Catalog registration, photo
approval and current media assembly. The pending-line statement additionally
requires the approved exact local listing and photograph evidence and the
assembled root's original image. Its scope is the publisher raw and Catalog
projected digests; the table label and local key label remain distinct. No
extra line is drawn, and no unavailable historical view becomes verified.

The retained Espinhaço control (current 102 rows, 210 appearances) demonstrates
ten correctly attributed originals on five accepted envelopes and one unmapped
historical occurrence: Cuba livre catalogue 15 / historical key 9. This
specific key and numeral reopen on the exact original and stored crops; the
existing photo and cleanup Catalog receipts are independently bound. A new
regular gallery frame registration and approved photograph fact are still
needed before an amended owner envelope may be attempted. This source-level
diagnosis is not a new owner receipt or independent public-card verification.
