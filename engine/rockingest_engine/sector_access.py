"""What a guide says about reaching ONE sector, read from that sector's own evidence and verified.

access-reading-v1 read a whole guide's access text in one model call and published the answer
unchecked. On Cabo da Roca it gave Praia da Ursa the directions of Figueira do Guincho ("Partindo do
Karma Surf Retreat..."), and it re-read only when the whole guide changed, so a sector's new maps and
links were never read again (last reading 2026-11-13).

Here (design: plans/rockingest-sector-access-v2.md, approved 2026-11-19):
- a sector is read only from its own evidence: its own text facts with their pages, its page's map
  access and links, and candidate parkings. Another sector's words are never in the input;
- every claim quotes the guide, and the quote must occur in this sector's own originals
  (``quoted``, deterministic). A claim that fails is refused, never published, and the refusal is visible;
- what words alone cannot settle (which parking a worded approach starts from, a parking stated only in
  words matched to a map pin or a geocoded landmark) is verified independently before it counts;
- a sector is read again exactly when its own evidence changes (``sector_key``), whatever the state of
  the guide's interpretation run.
"""
import hashlib
import json
import re
import unicodedata

RECIPE = 'rockexplorer-access-v2'
STAGE = 'sector_access'
UNIT_VERSION = 'sector-access-v1'
MIN_QUOTE = 12  # Shorter than this, a "quote" proves nothing about where it came from.
ELLIPSIS = re.compile(r'\s*(?:\.\.\.|…|\[\.\.\.\]|\(\.\.\.\))\s*')
REFUSED_QUOTE = 'access_quote_not_in_sector'


def plain(text):
    """Comparable words: case, accents, quotes, dashes and spacing never decide whether a quote is the guide's."""
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(char for char in text if not unicodedata.combining(char)).casefold()
    text = text.translate(str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"', '«': '"', '»': '"', '–': '-', '—': '-'}))
    return ' '.join(re.sub(r'[^\w\'"\-.,;:!?()/%°]+', ' ', text).split())


def quoted(quote, originals):
    """Whether ``quote`` is the guide's own words in one of ``originals`` (this sector's texts).

    An elided quote ("Park at the fort ... follow the path") counts when its parts occur in order in
    one original. Every part must be long enough to identify where it came from."""
    parts = [plain(part) for part in ELLIPSIS.split(quote or '') if plain(part)]
    if not parts or sum(len(part) for part in parts) < MIN_QUOTE or any(len(part) < 4 for part in parts):
        return False
    for original in originals:
        text, at = plain(original), 0
        for part in parts:
            found = text.find(part, at)
            if found < 0:
                break
            at = found + len(part)
        else:
            return True
    return False


def checked(reading, originals):
    """(kept, refused): every quoted claim of a reading against this sector's own originals.

    A refused claim is kept in the receipt with its reason, so a refusal is visible and never published."""
    kept, refused = {}, []
    for kind in ('parkings', 'approaches', 'tide_sectors', 'climbs'):
        kept[kind] = []
        for claim in reading.get(kind) or []:
            quote = claim.get('quote') if 'quote' in claim else claim.get('evidence')
            if quoted(quote, originals):
                kept[kind].append(claim)
            else:
                refused.append({'kind': kind, 'claim': claim, 'reason': REFUSED_QUOTE})
    return kept, refused


def sector_key(sector_id, context):
    """A sector's reading is identified by its own evidence only: it changes when, and only when, that does."""
    digest = hashlib.sha256(json.dumps(context, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()[:24]
    return f'{UNIT_VERSION}:{sector_id}:{digest}'
