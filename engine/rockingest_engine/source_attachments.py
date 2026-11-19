"""Documents a source links from its own site or file host are ATTACHMENTS of that source.

User decision (2026-11-19): Rockingest captures them automatically instead of offering
them as a manual ingest-or-ignore choice. On Cabo da Roca every sector's own topo PDFs sat
undecided since capture, so photo and line questions would have been judged without them.

Contract decision (2026-11-19): an attachment is the same work and the same scope as its
source. It is captured and read, and its facts are kept, but it never assembles or delivers
climbs of its own; its evidence serves the parent's climbs. Parts of a guide series
(source_guides) are different: separate scopes, read-only context for each other.

"Own" is established from the source itself, never from a list of domains:
- the document is on the source's own site; or
- its file name carries the upload-account prefix of media the site itself embeds or serves
  (a site builder's per-site storage, e.g. Wix "d3d205_<id>" on usrfiles.com or wixstatic.com).
Only documents count (a PDF, or a linked JPEG/PNG/WebP). Third-party documents, map services,
embeds, trackers and video stay outside the source.
"""
import re
from urllib.parse import unquote, urlsplit

from .db import audit

POLICY = 'source-attachments-v1'
SCOPE = 'attachment'
DOCUMENT = re.compile(r'\.(pdf|jpe?g|png|webp)$', re.I)
ACCOUNT = re.compile(r'^([0-9a-f]{6})_[0-9a-f]{16,}')
SECOND_LEVEL = frozenset(('com', 'org', 'net', 'gov', 'edu', 'co', 'ac'))
_attachments = {}


def site(url):
    """The registrable part of an address's host: www.cabodaroca.pt and cabodaroca.pt are one site."""
    host = (urlsplit(url).hostname or '').lower().removeprefix('www.')
    labels = host.split('.')
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL else 2
    return '.'.join(labels[-keep:])


def file_name(url):
    return unquote(urlsplit(url).path.rsplit('/', 1)[-1])


def document(url):
    """Only a document a person opens: a PDF or a picture file, never a page, map, embed or tracker."""
    parts = urlsplit(url)
    return parts.scheme in ('http', 'https') and not parts.query and bool(DOCUMENT.search(parts.path))


def account(url):
    found = ACCOUNT.match(file_name(url))
    return found[1] if found else None


def accounts(db, version_id, source_url):
    """Upload-account prefixes of what the site itself shows or serves."""
    rows = db.execute('''SELECT url FROM pages WHERE version_id=%s AND url IS NOT NULL
        AND (image_blob IS NOT NULL OR container_page_id IS NOT NULL)''', (version_id,)).fetchall()
    found = {account(row['url']) for row in rows}
    served = db.execute('''SELECT d.url FROM discovered_pdfs d JOIN versions v ON v.source_id=d.source_id
        WHERE v.id=%s''', (version_id,)).fetchall()
    found |= {account(row['url']) for row in served if site(row['url']) == site(source_url)}
    return found - {None}


def own(url, source_url, known):
    """Whether a linked document belongs to the source itself."""
    return document(url) and (site(url) == site(source_url) or account(url) in known)


def is_attachment(db, source_id):
    key = str(source_id)
    if key not in _attachments:
        row = db.execute('SELECT scope FROM sources WHERE id=%s', (key,)).fetchone()
        if len(_attachments) > 4096:
            _attachments.clear()
        _attachments[key] = bool(row and row['scope'] == SCOPE)
    return _attachments[key]


def version_is_attachment(db, version_id):
    row = db.execute('SELECT source_id FROM versions WHERE id=%s', (version_id,)).fetchone()
    return bool(row) and is_attachment(db, row['source_id'])


def linked_documents(db, version_id):
    """(address, label, referring page) of every document the original's pages link to.

    From the one reader of an original's links (source_map_links): a linked picture, such
    as a sector topo .jpg, never reaches discovered_pdfs."""
    try:
        from .source_map_links import receipt
    except ImportError:  # Until the links reader ships, discovered_pdfs is the only list.
        return []
    found = receipt(db, version_id)
    return [(link['href'], link.get('text') or '', page.get('url')) for page in (found or {}).get('pages') or []
            for link in page.get('links') or [] if link.get('kind') == 'document' and link.get('href')]


def adopt(db, version_id):
    """Ingest the source's own undecided linked documents as attachments; at most once per file."""
    # An attachment serves its parent's climbs: a source without climbs (a gym's page) has none to serve.
    source = db.execute('''SELECT s.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND s.retired_at IS NULL AND s.scope<>%s
        AND EXISTS(SELECT 1 FROM climb_work w WHERE w.source_id=s.id)''', (version_id, SCOPE)).fetchone()
    if not source or not source['url']:
        return 0
    known = accounts(db, version_id, source['url'])
    from .workflows import pdf_link
    for address, label, referrer in linked_documents(db, version_id):
        if referrer and own(address, source['url'], known):
            pdf_link(db, source['id'], version_id, address, label or file_name(address), referrer)
    pending = db.execute('''SELECT * FROM discovered_pdfs WHERE source_id=%s AND coalesce(decision,'pending')='pending'
        ORDER BY url''', (source['id'],)).fetchall()
    if not pending:
        return 0
    chosen = [row for row in pending if own(row['url'], source['url'], known)]
    if not chosen:
        return 0
    taken = {file_name(row['url']): row['child_id'] for row in db.execute(
        "SELECT url,child_id FROM discovered_pdfs WHERE source_id=%s AND decision='ingest' AND child_id IS NOT NULL",
        (source['id'],)).fetchall()}
    # The site's own address first: the same file is often also served by its upload host.
    adopted = 0
    for row in sorted(chosen, key=lambda r: (site(r['url']) != site(source['url']), r['url'])):
        try:
            with db.transaction():
                adopted += _adopt_one(db, source, row, taken)
        except Exception as error:
            # One document that cannot be ingested never stops its source's preparation.
            code = type(error).__name__ + ':' + str(error)[:200]
            if not db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='source.attachment_failed'
                    AND details->>'error'=%s LIMIT 1''', (row['id'], code)).fetchone():
                audit(db, None, 'source.attachment_failed', row['id'], {'url': row['url'], 'error': code, 'policy': POLICY})
    return adopted


def _adopt_one(db, source, row, taken):
    from .intake import choose_pdf
    name = file_name(row['url'])
    if name in taken:
        db.execute('''UPDATE discovered_pdfs SET decision='ingest',decided_at=now(),child_id=%s
            WHERE id=%s AND coalesce(decision,'pending')='pending' ''', (taken[name], row['id']))
        audit(db, None, 'pdf.ingest', row['id'], {'url': row['url'], 'automatic': True, 'policy': POLICY,
                                                  'sameFileAs': str(taken[name])})
    else:
        decided = choose_pdf(db, None, row['id'], 'ingest', scope=SCOPE)
        taken[name] = decided['child_id']
        audit(db, None, 'source.attachment_adopted', decided['child_id'],
              {'parentId': str(source['id']), 'url': row['url'], 'policy': POLICY})
    return 1


def wake_parent(db, source_id):
    """An attachment that settled, read or unreadable: the parent's climbs waiting for it are judged again."""
    if not is_attachment(db, source_id):
        return False
    parent = db.execute('''SELECT v.id FROM sources s JOIN versions v ON v.source_id=s.parent_id AND v.current
        WHERE s.id=%s''', (str(source_id),)).fetchone()
    if not parent:
        return False
    from .original_signals import links_read
    links_read(db, parent['id'])
    return True
