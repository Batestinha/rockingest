# Review of captured climbing websites

`web-semantic-review-v1` derives review order and place relationships from the
retained, hash-checked normalized HTML, alternate-language links, and pagination
links. Original capture page numbers and evidence bytes remain unchanged.
Overview, detail, and continuation pages appear together, Portuguese first and
English alongside. Arbitrary query parameters are never treated as pagination.

Each printed route row retains its own sector cell. An index row without that
cell can use a detail row only when the enclosing section links to that page
family and its printed name and number establish one place identity. Unnamed
rows also require matching grade and first ascent. Otherwise the table heading
remains visible as source scope and the sector remains explicitly unresolved.
The Guincho fixture covers both Cinzentos routes and the Boulder Abano
continuation; a page heading must not replace those distinct row-level sectors.

Two source-bound passes independently classify every retained prose region.
They distinguish description, history, and narrative from concrete access or
safety guidance, including mixed sections and lower-level headings. Operational
notes require agreeing classifications and an exact, unique source span.
Different sentence grouping can agree only when the classified source coverage,
note kind, place, and temporal scope are identical; omitted qualifiers still fail.
Literal matching establishes provenance, not relevance. Before verification,
prose is visible as provisional context and cannot become an approvable note.

Verified groups become reviewable independently. Matching route identities
within proven language/page families combine their citations. Conflicting
values remain visible; ambiguous same-language identities and unnamed rows
remain separate. Index references do not silently create new route identities.

The context and model envelopes are recipe-versioned and source-hash-bound.
Older passes cannot satisfy the new checks. A successor job retains earlier
passes, records, decisions, and approvals. Presentation ordering does not alter
source evidence or approve facts. New provenance must receive its own exact
human approval; model agreement does not confer approval authority.

The topo export is V3 when semantic context is present. Approved-facts delivery
remains V1: supporting citations and source variants are included in the
extensible citation locator and therefore in the evidence and fact bindings.
Every supporting citation must belong to the same retained capture. PDF review
and retained V1/V2 exports keep their existing behavior.

Qualification includes the frozen Baía census (76 problems with sectors), all
121 retained Cabo pages, exact Guincho presentation order, mixed prose and
historical scope, index ambiguity, independent group readiness, stale-pass
rejection, provenance validation, and isolated PostgreSQL approval tests.

## Climb import proposals

With the engine setting `proposal_review` on (2026-11-19), people no longer decide on website facts one by one. They review each climb's import proposal: the climb as Rockingest would import it, with the facts shown as its evidence. See "Human review of import proposals" in `docs/rocksuite-climb-delivery.md`.
