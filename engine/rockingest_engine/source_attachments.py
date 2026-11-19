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
import json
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
                # Unreadable now (original_signals): the climbs waiting for it are judged again.
                from .original_signals import links_read
                links_read(db, version_id)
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


# The units that read the document itself. Only their failures make it unreadable on our side: other work on an
# attachment's version (a book-region reading, a QR or links pass) says nothing about whether it can be read
# (2026-11-19: a looping book reading held 16 Cabo climbs as original_linked_document_unreadable:worker_recovery).
CAPTURE_KINDS = ('download', 'file', 'page', 'capture')


def capture_recovered(db, unit, source):
    """Called when a unit commits: a capture unit of an attachment that had been failing wakes its parent."""
    if unit['kind'] not in CAPTURE_KINDS or not unit.get('error_code') or source.get('scope') != SCOPE:
        return False
    return wake_parent(db, source['id'])


def capture_failed(db, unit, code):
    """An attachment's capture that fails as it will keep failing (a refused or dead link, a bot challenge,
    or a fourth failure of any kind): the document now counts as unreadable (original_signals), so the
    parent's climbs that wait for it are judged again, once."""
    from .capture import website_answer
    from .original_signals import UNREADABLE_ATTEMPTS
    if not version_is_attachment(db, unit['version_id']):
        return False
    settles = website_answer(code) or unit['attempt'] + 1 >= UNREADABLE_ATTEMPTS
    # Once as it settles: a new answer, or the failure that reaches the count; the same answer again wakes nothing.
    if not settles or (unit.get('error_code') == code and unit['attempt'] + 1 != UNREADABLE_ATTEMPTS):
        return False
    row = db.execute('SELECT source_id FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
    return wake_parent(db, row['source_id'])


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


def current_versions(db, parent_version_id):
    """The current versions of a parent's attachments, whose pages the parent reads as its own."""
    return [str(r['id']) for r in db.execute('''SELECT v.id FROM versions parent
        JOIN sources s ON s.parent_id=parent.source_id AND s.scope=%s AND s.retired_at IS NULL
        JOIN versions v ON v.source_id=s.id AND v.current WHERE parent.id=%s ORDER BY v.id''',
        (SCOPE, str(parent_version_id))).fetchall()]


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
    if stale:
        # Climbs that used the superseded pages' facts are assembled again without them.
        subjects = [str(r['source_subject_id']) for r in db.execute('''SELECT DISTINCT b.source_subject_id
            FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE p.interpretation_id=ANY(%s::uuid[])''', ([str(r['id']) for r in stale],)).fetchall()]
        if subjects:
            from .climb_assembly import request
            request(db, parent_version_id, subjects=subjects)
    return len(stale)


REFETCH_SECONDS = (3600, 6 * 3600, 24 * 3600, 7 * 86400)  # 1 h, 6 h, 24 h, then weekly.


def refetch_unreadable(db, parent_version_id):
    """An own document WE could not read (a download no reader opened) is fetched again with backoff.

    Our failure is never the source's absence (review 2026-11-19), so the photo and line absences beside
    it are held, and this is the automatic work that ends the hold: a new attachment version, made the
    way a monitor re-capture makes one. A reader added for that type in the meantime reads it then."""
    from .db import add_unit, schedule_next, stable_id
    rows = db.execute('''SELECT s.id source_id,s.url,v.id version_id,u.receipt->'refused'->>'code' code,u.completed_at refused_at,
            (SELECT count(*) FROM audit a WHERE a.resource_id=s.id AND a.action='source.attachment_refetched') refetches,
            (SELECT max(a.created_at) FROM audit a WHERE a.resource_id=s.id AND a.action='source.attachment_refetched') last_refetch
        FROM versions parent JOIN sources s ON s.parent_id=parent.source_id AND s.scope=%s AND s.retired_at IS NULL AND s.url IS NOT NULL
        JOIN versions v ON v.source_id=s.id AND v.current
        JOIN units u ON u.version_id=v.id AND u.kind='download' AND u.receipt ? 'refused'
        WHERE parent.id=%s ORDER BY s.id''', (SCOPE, str(parent_version_id))).fetchall()
    fetched = 0
    for row in rows:
        wait = REFETCH_SECONDS[min(row['refetches'], len(REFETCH_SECONDS) - 1)]
        since = row['last_refetch'] or row['refused_at']
        if not since or not db.execute('SELECT %s::timestamptz+make_interval(secs=>%s)<=now() due', (since, wait)).fetchone()['due']:
            continue
        number = db.execute('SELECT max(number)+1 n FROM versions WHERE source_id=%s', (row['source_id'],)).fetchone()['n']
        version_id = stable_id(row['source_id'], 'version', number)
        db.execute('UPDATE versions SET current=false WHERE source_id=%s AND current', (row['source_id'],))
        db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,%s)', (version_id, row['source_id'], number))
        add_unit(db, version_id, 'download', row['url'], {'url': row['url']})
        schedule_next(db, version_id)
        audit(db, None, 'source.attachment_refetched', row['source_id'],
              {'versionId': str(version_id), 'after': row['code'], 'attempt': row['refetches'] + 1, 'policy': POLICY})
        fetched += 1
    return fetched


HELD_UNREADABLE = 'original_linked_document_unreadable:'


def reconcile_unreadable(db, parent_version_id):
    """A climb held beside a document we could not read is judged again once no document is unreadable for
    that reason any more, whatever ended it (a capture read at last, a reading that stopped failing).

    Only climbs not already waiting to be judged are woken, so this never wakes the same climb twice."""
    held = {row['code'][len(HELD_UNREADABLE):] for row in db.execute('''SELECT DISTINCT code FROM climb_work w
        CROSS JOIN LATERAL jsonb_array_elements_text(CASE WHEN jsonb_typeof(w.blocker)='array' THEN w.blocker ELSE '[]'::jsonb END) code
        WHERE w.version_id=%s AND code LIKE %s''', (str(parent_version_id), HELD_UNREADABLE + '%')).fetchall()}
    if not held:
        return 0
    from .original_signals import linked_documents
    version = db.execute('SELECT * FROM versions WHERE id=%s', (str(parent_version_id),)).fetchone()
    current = {d.get('reason') for documents in linked_documents(db, dict(version)).values() for d in documents if d['state'] == 'unreadable'}
    stale = sorted(HELD_UNREADABLE + code for code in held - current)
    if not stale:
        return 0
    woken = db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
        AND coalesce(completed_generation,0)>=generation
        AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) code WHERE code=ANY(%s))''',
        (str(parent_version_id), stale)).rowcount
    if woken:
        audit(db, None, 'source.attachment_unreadable_reconciled', parent_version_id, {'codes': stale, 'woken': woken, 'policy': POLICY})
    return woken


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
    refetch_unreadable(db, parent)
    reconcile_unreadable(db, parent)
    attachments = settled(db, parent)
    # Retired only once replaced: a current version that is briefly unsettled keeps what was read from it.
    retire_stale(db, parent, set(current_versions(db, parent)))
    added = 0
    for attachment in attachments:
        version = str(attachment['version_id'])
        # Once per attachment version, even one with no page to read (its audit says it was read).
        if extended(db, parent, version) or db.execute('SELECT 1 FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s LIMIT 1',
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
    # A completed run re-opens only when there is something new for it to read.
    if added:
        db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s AND state<>'active'",
                   (parent,))
        db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (parent,))
    announce_read(db, parent, attachments)
    announce_accounted(db, parent, attachments)
    return added


def announce_read(db, parent, attachments):
    """Once the parent has read an attachment version, wake the climbs whose absences waited for it (once)."""
    from .original_signals import links_read
    for attachment in attachments:
        version = str(attachment['version_id'])
        read = db.execute('''SELECT count(*) n, count(*) FILTER (WHERE state IN ('complete','excluded')) done
            FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s''', (parent, unit_key(version, '%'))).fetchone()
        # A version with nothing to read (no page, or a download no reader opens) is read once extended.
        if read['done'] < read['n'] or not extended(db, parent, version) or db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
                AND action='interpretation.attachment_read' AND details->>'attachmentVersion'=%s LIMIT 1''',
                (parent, version)).fetchone():
            continue
        audit(db, None, 'interpretation.attachment_read', parent, {'attachmentVersion': version, 'units': read['n'], 'policy': EXTENSION})
        links_read(db, parent)
        if read['n']:
            reopen_absences(db, parent, attachment['source_id'])


def announce_accounted(db, parent, attachments):
    """When a read attachment's untied lines change (tied by identity work, or re-checked and reviewed:
    original_signals.loose_state), the climbs held as original_linked_document_unbound are judged again,
    once per change."""
    import hashlib
    from .original_signals import loose_lines, links_read
    loose = loose_lines(db, parent)
    for attachment in attachments:
        version = str(attachment['version_id'])
        if not extended(db, parent, version):
            continue
        from .topo_cleanup_recovery import escalation_route
        lines = sorted((f['feature_key'], f['revision'] or '', f['state']) for f in loose.get(version, []))
        lines = lines and [*lines, ('escalation-route', str(escalation_route(db)), '')]
        state = hashlib.sha256(json.dumps(lines).encode()).hexdigest()[:16] if lines else ''
        last = db.execute('''SELECT details->>'state' state FROM audit WHERE resource_id=%s
            AND action='interpretation.attachment_accounted' AND details->>'attachmentVersion'=%s
            ORDER BY id DESC LIMIT 1''', (parent, version)).fetchone()
        if (last['state'] if last else '') == state:
            continue
        audit(db, None, 'interpretation.attachment_accounted', parent,
              {'attachmentVersion': version, 'loose': len(lines), 'state': state, 'policy': EXTENSION})
        links_read(db, parent)


def extended(db, parent, attachment_version):
    return bool(db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.attachment_extended'
        AND details->>'attachmentVersion'=%s LIMIT 1''', (str(parent), str(attachment_version))).fetchone())


def reopen_absences(db, parent, attachment_source):
    """Climbs whose photo or line absence was accepted while this document could not be read are asked
    again now that it is read: the absence was a visible gap, never a permanent one."""
    urls = [r['url'] for r in db.execute('''SELECT url FROM sources WHERE id=%s AND url IS NOT NULL
        UNION SELECT url FROM discovered_pdfs WHERE child_id=%s''', (str(attachment_source), str(attachment_source))).fetchall()]
    if not urls:
        return 0
    climbs = sorted({r['climb'] for r in db.execute('''SELECT a.details->>'climbId' climb FROM audit a
        WHERE a.resource_id=%s AND a.action='climb.absence_beside_unreadable_document'
        AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(a.details->'documents') d WHERE d=ANY(%s))''',
        (str(parent), urls)).fetchall() if r['climb']})
    if climbs:
        # A climb is named by its climb id, or by its work row when it has none (climb_work).
        db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
            AND (climb_id=ANY(%s) OR id::text=ANY(%s))''', (str(parent), climbs, climbs))
    return len(climbs)
