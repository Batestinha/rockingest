"""Choose one explicitly linked translation, preferring Portuguese.

Selection is deterministic capture policy, not an AI comparison or a successful
interpretation. Original captures, paid attempts and accepted checks are retained.
"""
from urllib.parse import urlsplit, urlunsplit

from psycopg.types.json import Jsonb

from . import blobs
from .db import audit, canonical, digest

RECIPE = 'website-prefer-portuguese-v1'


def language(value):
    return (value or '').lower().replace('_', '-').split('-')[0]


def url_key(value):
    url = urlsplit(value or '')
    return urlunsplit((url.scheme.lower(), url.netloc.lower(), url.path.rstrip('/') or '/', url.query, ''))


def choose(captures):
    """Only reciprocal hreflang links establish translated copies.

    A unique English article remains selected when no captured translation exists.
    Shared images, similar titles and URL prefixes never establish equivalence.
    """
    rows = {str(c['id']): c for c in captures}
    urls = {url_key(c['metadata'].get('url')): key for key, c in rows.items() if c['metadata'].get('url')}
    links = {}
    for key, row in rows.items():
        links[key] = {urls[url_key(a.get('url'))] for a in row['metadata'].get('alternates', [])
                      if a.get('language') != 'x-default' and url_key(a.get('url')) in urls
                      and language(a.get('language')) == language(rows[urls[url_key(a.get('url'))]]['language'])}
    groups = {key: {key} for key in rows}
    for key in rows:
        for other in links[key]:
            if key in links[other] and language(rows[key]['language']) != language(rows[other]['language']):
                group = groups[key] | groups[other]
                for member in group:
                    groups[member] = group
    excluded = {}
    for group in {frozenset(g) for g in groups.values()}:
        winner = min(group, key=lambda key: (
            0 if language(rows[key]['language']) == 'pt' else 1 if language(rows[key]['language']) == 'en' else 2,
            rows[key]['language'], url_key(rows[key]['metadata'].get('url')), key))
        excluded.update({key: winner for key in group if key != winner})
    return excluded


def inventory(db, version_id):
    captures = db.execute('SELECT * FROM captured_documents WHERE version_id=%s ORDER BY created_at,id', (version_id,)).fetchall()
    return captures, choose(captures)


def review_pages(db, version_id, captures=None, excluded=None):
    """None means no filtering; otherwise retain pages with selected content."""
    if captures is None:
        captures, excluded = inventory(db, version_id)
    if not excluded:
        return None
    selected = [str(c['id']) for c in captures if str(c['id']) not in excluded]
    # source_blocks is always a list of block IDs. Hash-joining its elements
    # replaced a per-page `?` probe over every selected block (1.6 s on Cabo,
    # polled by the progress and review views).
    rows = db.execute('''SELECT DISTINCT r.page_id FROM review_document_pages r
        JOIN review_documents d ON d.id=r.document_id
        CROSS JOIN LATERAL jsonb_array_elements_text(r.source_blocks) e(id)
        JOIN web_blocks b ON b.id::text=e.id
        WHERE d.version_id=%s AND b.document_id=ANY(%s::uuid[])''', (version_id, selected)).fetchall()
    return {str(row['page_id']) for row in rows}


def apply(db, version_id, captures, excluded):
    """Adopt preference forward under source arbitration, after active calls drain."""
    policy = {'recipe': RECIPE, 'selectedCaptures': sorted(str(c['id']) for c in captures if str(c['id']) not in excluded),
              'excludedCaptures': excluded}
    fingerprint = digest(policy)
    if db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='website.language_selected' AND details->>'fingerprint'=%s",
                  (version_id, fingerprint)).fetchone():
        return True
    if db.execute('''SELECT 1 FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.version_id=%s AND a.state='running' AND u.receipt IS NULL''', (version_id,)).fetchone():
        return False
    receipt = {'excludedByLanguageSelection': RECIPE, 'selectionFingerprint': fingerprint,
               'meaning': 'Translated copy excluded from processing; not accepted coverage.'}
    selected_languages = sorted({c['language'] for c in captures if str(c['id']) not in excluded})
    if excluded:
        from .interpretation_evidence import website_bundles, placements, placement_index
        units=db.execute('SELECT * FROM interpretation_units WHERE version_id=%s',(version_id,)).fetchall()
        # Language selection cannot silently retire a distinct rendered image.
        # Native image-variant qualification owns that separate transition.
        packets=list(website_bundles(db,version_id,canonical_images=False)) if units else []
        selected_keys={p['sourceKey'] for p in packets}
        db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
            WHERE version_id=%s AND receipt IS NULL AND (
                kind IN ('plan_web','verify_web_plan') AND input->>'captureId'=ANY(%s)
                OR kind IN ('outline_web','verify_web_outline','render_document') AND NOT(input->>'language'=ANY(%s)))''',
            (Jsonb(receipt), version_id, list(excluded), selected_languages))
        excluded_units = [u for u in units if u['source_key'].startswith(('text:','image:')) and u['source_key'] not in selected_keys]
        ids = [str(u['id']) for u in excluded_units]
        for unit in excluded_units:
            audit(db, None, 'interpretation.language_excluded', unit['id'],
                  {**receipt, 'previousState': unit['state'], 'evidenceBlob': unit['evidence_blob'],
                   'revisionId': str(unit['revision_id']) if unit['revision_id'] else None})
        db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=ANY(%s::uuid[])", (ids,))
        db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
            WHERE version_id=%s AND input->>'interpretationId'=ANY(%s) AND receipt IS NULL''', (Jsonb(receipt), version_id, ids))
        from .interpretation_publish import protected_sql
        db.execute(f'''UPDATE facts f SET ready=false,superseded=true WHERE version_id=%s AND NOT superseded
            AND EXISTS(SELECT 1 FROM interpretation_publications p WHERE p.fact_id=f.id AND p.interpretation_id=ANY(%s::uuid[]))
            AND NOT EXISTS(SELECT 1 FROM interpretation_publications p WHERE p.fact_id=f.id AND NOT(p.interpretation_id=ANY(%s::uuid[])))
            AND NOT ({protected_sql()})''', (version_id, ids, ids))
        # Unstarted image work keeps the same image/unit identity and uses only
        # selected-language context. Already interpreted images keep exact checks.
        pending = {u['source_key']: u for u in units if u['state']=='pending' and not u['activated_at'] and not u['revision_id']}
        index = placement_index(db, version_id)
        for packet in packets:
            unit = pending.get(packet['sourceKey'])
            if not unit:
                continue
            original = unit['evidence_blob']; blob = blobs.put(canonical(packet))
            pages = placements(db, version_id, [a for a in packet['anchors'] if a['id'] in packet['targets']], index)
            db.execute('UPDATE interpretation_units SET evidence_blob=%s,page_ids=%s,ordinal=%s WHERE id=%s', (blob, Jsonb(pages), packet['ordinal'], unit['id']))
            db.execute('DELETE FROM evidence_anchors WHERE interpretation_id=%s', (unit['id'],))
            for anchor in packet['anchors']:
                db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                    VALUES(%s,%s,%s,%s,%s,%s)''', (anchor['id'], unit['id'], anchor['pageId'], digest(anchor), anchor['kind'], Jsonb(anchor)))
            if blob != original:
                audit(db, None, 'interpretation.language_context_selected', unit['id'],
                      {'recipe': RECIPE, 'priorEvidenceBlob': original, 'evidenceBlob': blob, 'acceptedChecksChanged': False})
    audit(db, None, 'website.language_selected', version_id, {**policy, 'fingerprint': fingerprint,
          'summary': 'Extract one explicitly linked language version, preferring Portuguese. Originals and prior work are retained.'})
    return True
