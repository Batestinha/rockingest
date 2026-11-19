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


EXTENSION = 'attachment-evidence-v1'
UNIT_PREFIX = 'attachment:'


def unit_key(attachment_version, key):
    return f'{UNIT_PREFIX}{attachment_version}:{key}'


def settled(db, parent_version_id):
    """The parent's attachments whose current version is captured and settled, with the page that links each."""
    return db.execute('''SELECT s.id source_id,s.display_name,v.id version_id,
            (SELECT r.page_url FROM discovered_pdfs d JOIN pdf_referrers r ON r.pdf_id=d.id
             WHERE d.child_id=s.id ORDER BY r.page_url LIMIT 1) referrer,
            (SELECT d.label FROM discovered_pdfs d WHERE d.child_id=s.id ORDER BY d.url LIMIT 1) label
        FROM versions parent JOIN sources s ON s.parent_id=parent.source_id AND s.scope=%s AND s.retired_at IS NULL
        JOIN versions v ON v.source_id=s.id AND v.current AND v.capture_closed AND v.complete_at IS NOT NULL
        WHERE parent.id=%s ORDER BY s.id''', (SCOPE, parent_version_id)).fetchall()


def retire_stale(db, parent_version_id, current):
    """Units built on an attachment version that is no longer current stop projecting their facts."""
    stale = [row for row in db.execute('''SELECT * FROM interpretation_units WHERE version_id=%s
        AND source_key LIKE %s AND state<>'excluded' ''', (parent_version_id, UNIT_PREFIX + '%')).fetchall()
             if row['source_key'].split(':')[1] not in current]
    for row in stale:
        db.execute("UPDATE interpretation_units SET state='excluded',completed_at=coalesce(completed_at,now()) WHERE id=%s",
                   (row['id'],))
        if row['revision_id']:
            # A unit's projection head decides which of its facts are current: none, once its page is superseded.
            db.execute('''INSERT INTO interpretation_projection_heads(interpretation_id,revision_id,evidence_blob,policy,
                    active_fact_ids,pending_fact_ids,required_targets) VALUES(%s,%s,%s,%s,'[]','[]','[]')
                ON CONFLICT(interpretation_id) DO UPDATE SET active_fact_ids='[]',pending_fact_ids='[]',
                    required_targets='[]',policy=excluded.policy,updated_at=now()''',
                (row['id'], row['revision_id'], row['evidence_blob'], EXTENSION))
        audit(db, None, 'interpretation.attachment_retired', row['id'],
              {'sourceKey': row['source_key'], 'policy': EXTENSION})
    return len(stale)


def extend(db, parent_version):
    """The parent's run also reads its settled attachments' pages: once per attachment version.

    Only units built from attachment pages are added; the parent's own pages and units are never
    re-read or reset. A completed run re-opens only when something was added."""
    from .interpretation_evidence import RECIPE, pdf_bundles, placements, placement_index
    from .image_variants import ownership_anchors, primary_anchor, CANDIDATES
    from .db import canonical, digest, stable_id
    from . import blobs
    from psycopg.types.json import Jsonb
    parent = str(parent_version['id'])
    if not db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s', (parent,)).fetchone():
        return 0  # The parent's own manifest comes first.
    attachments = settled(db, parent)
    retired = retire_stale(db, parent, {str(a['version_id']) for a in attachments})
    added = 0
    for attachment in attachments:
        version = str(attachment['version_id'])
        if db.execute('SELECT 1 FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s LIMIT 1',
                      (parent, unit_key(version, '%'))).fetchone():
            continue
        base = db.execute('SELECT coalesce(max(ordinal),0) n FROM interpretation_units WHERE version_id=%s',
                          (parent,)).fetchone()['n']
        index = placement_index(db, version)
        context = {'sourceId': str(attachment['source_id']), 'title': attachment['display_name'],
                   'linkedFrom': attachment['referrer'], 'linkText': attachment['label']}
        for packet in pdf_bundles(db, version):
            packet = {**packet, 'sourceKey': unit_key(version, packet['sourceKey']), 'attachmentOf': context,
                      'ordinal': base + packet['ordinal']}
            identifier = stable_id(parent, RECIPE, packet['sourceKey'])
            page_ids = placements(db, version, ownership_anchors(packet), index)
            primary = primary_anchor(packet)
            inserted = db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id''',
                (identifier, parent, packet['sourceKey'], blobs.put(canonical(packet)), Jsonb(page_ids),
                 packet['ordinal'])).fetchone()
            if not inserted:
                continue
            added += 1
            if primary and primary.get(CANDIDATES):
                db.execute("UPDATE interpretation_units SET state='verifying' WHERE id=%s AND revision_id IS NULL", (identifier,))
            for anchor in packet['anchors']:
                db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                    (anchor['id'], identifier, anchor['pageId'], digest(anchor), anchor['kind'], Jsonb(anchor)))
        audit(db, None, 'interpretation.attachment_extended', parent,
              {'attachmentVersion': version, 'policy': EXTENSION})
    if added or retired:
        db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s AND state<>'active'",
                   (parent,))
        db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (parent,))
    announce_read(db, parent, attachments)
    return added


def announce_read(db, parent, attachments):
    """Once the parent has read an attachment version, wake the climbs whose absences waited for it (once)."""
    from .original_signals import links_read
    for attachment in attachments:
        version = str(attachment['version_id'])
        read = db.execute('''SELECT count(*) n, count(*) FILTER (WHERE state IN ('complete','excluded')) done
            FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s''', (parent, unit_key(version, '%'))).fetchone()
        if not read['n'] or read['done'] < read['n'] or db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
                AND action='interpretation.attachment_read' AND details->>'attachmentVersion'=%s LIMIT 1''',
                (parent, version)).fetchone():
            continue
        audit(db, None, 'interpretation.attachment_read', parent, {'attachmentVersion': version, 'policy': EXTENSION})
        links_read(db, parent)
