# Publisher-linked PDF companions and route-development history

The ordinary website capture can register a separately retained publisher
PDF without altering its original edition/archive. Upload a bounded ZIP through
the normal source/submitter pipeline with manifest:

    {
      "schema":"rockingest.linked-pdf-supplement.v1",
      "sourceArchiveSha256":"<exact current archived parent SHA256>",
      "section":"<exact primary publisher sector URL>",
      "documents":[{
        "requestedUrl":"<publisher dataset's exact linked PDF URL>",
        "finalUrl":"<same HTTPS URL>",
        "sha256":"<actual immutable PDF bytes SHA256>",
        "sizeBytes":12345,"pages":6,
        "httpStatus":200,"capturedAt":"<actual timezone-aware read timestamp>"
      }]
    }

The package contains only manifest.json and sha256/<digest> for each PDF
(up to 12 documents, 8 MiB per original, 24 pages per document). The normal
existing operator/uploader must match exactly one current parent edition.
An actor change, unrecognized URL, different sector or ambiguous/repeated
capture is refused. The authenticated registration reopens both frozen
catalogue languages and their exact independently reconciled publisher
dataset row links (not a matching name alone), actual PDF size/hash and
bounded page layout. A redundant exact parent PDF is unchanged; a missing
member with the exact original digest may be supplied, but a corrupt or
different existing immutable original cannot be hidden.

Registration is a new immutable section component receipt and ordinary
scoped job input. Existing map and gallery companions are not removed.
On every actual read it verifies the component ZIP digest and retains the
same independent links/PDF receipt. Supplemental document page numbering is
appended without renumbering previous registered original PDF pages. The
original archive is never rewritten. Normal job/receipt recovery, approvals,
assembly, source/evidence seal and owner verification remain authoritative.
No synthetic source, direct facts/outbox writes by an operator, or upload
of a standalone owner contribution.

The normal linked-PDF reader recognizes an explicit Route development or
História da via heading only in a uniquely matched numbered chapter with a
direct two-language publisher row link, complete bounded single-page text
and next unambiguous chapter heading. It keeps its whole literal as
one source-cited record_information.history DEVELOPMENT event, not route
description, fabricated event date, first ascent, pitch line, current
equipment condition or geographic point. Ordinary source evidence and
owner contribution precedence remain intact; ambiguous or cross-page
extent and indirect binding retain precise source holds. This allows a
deterministic revision of previously incomplete history without marking
already independently accepted opening history as uncertain.

The current owner 2.15.1 public-marked rule marks an exact field or key,
not an individual history event. It forbids changing a previously nonempty
verified history key through marked publication, even when adding a literal
new event. Do not relabel its canonical structured history as an empty
description to bypass that rule, and do not manufacture an AI task when
deterministic source evidence is already sufficient. Genuine unresolved
AI facts stay held or use independently authorized compatible signed
proposal routes; this companion is not an AI public revision authorizer.

Private qualification should compare actual prior source/owner receipt,
new typed source history, ordinary acknowledgement replay and application
History views. A local no-send check of captured bytes/schema is not
a receipt or public audience test.
