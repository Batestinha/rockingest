from collections import OrderedDict
from datetime import datetime, timezone, timedelta

from .db import digest
from .locations import locate
from .semantics import COMPATIBLE_RECIPES


def iso(value):
    return value.isoformat() if value is not None else None


def column_letter(index):
    result = ''
    while index >= 0:
        result = chr(97 + index % 26) + result
        index = index // 26 - 1
    return result


def source_row(db, source, version, *, review_page_progress=False):
    units = db.execute("SELECT kind,receipt,error_code,retry_at,completed_at,workflow_id,input->>'recipe' AS recipe FROM units WHERE version_id=%s", (version['id'],)).fetchall()
    counts = db.execute('''SELECT count(*) AS total,
        count(*) FILTER(WHERE d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked')) AS pending,
        count(*) FILTER(WHERE NOT f.ready) AS unverified,
        count(DISTINCT coalesce(p.container_page_id,p.id)) FILTER(WHERE f.ready AND
            (d.id IS NULL OR d.decision='corrected' OR (d.decision='approved' AND delivery.state='revoked'))) AS ready_pages
        FROM facts f JOIN pages p ON p.id=f.page_id
        LEFT JOIN LATERAL(SELECT * FROM decisions WHERE fact_id=f.id OR id=f.inherited_decision_id
            ORDER BY created_at DESC,id DESC LIMIT 1) d ON true
        LEFT JOIN deliveries delivery ON delivery.id=d.request_id
        WHERE f.version_id=%s AND NOT f.superseded''', (version['id'],)).fetchone()
    stages = page_status_rows(db, version['id'])
    pages = len(stages)
    presentation = db.execute('''SELECT count(*) AS total,count(*) FILTER(WHERE
        (u.kind<>'capture' OR p.web_evidence IS NOT NULL) AND (p.image_blob IS NULL OR p.geometry IS NOT NULL)) AS completed
        FROM pages p JOIN units u ON u.id=p.unit_id WHERE p.version_id=%s AND p.container_page_id IS NULL''',
        (version['id'],)).fetchone()
    capture = [unit for unit in units if unit['kind'] in ('page', 'capture')]
    errors = [unit for unit in units if unit['error_code']]
    pending_deliveries = db.execute("SELECT count(*) AS n FROM deliveries WHERE version_id=%s AND state NOT IN ('delivered','revoked')", (version['id'],)).fetchone()['n']
    awaiting_source = counts['pending'] if version['sha256'] is None else counts['unverified']
    counts['pending'] -= awaiting_source
    complete = version['complete_at'] is not None and pending_deliveries == 0
    activity = ('Automated processing complete' if complete else 'Delivering approved facts to RockDB' if pending_deliveries else
                'Some pages need further interpretation; automatic retry is scheduled' if any(u['error_code'] == 'interpretation_not_verified' for u in errors) else errors[0]['error_code'].replace('_', ' ') if errors else
                'Capturing source' if not version['capture_closed'] else 'Checking source meaning and relationships')
    progress = {
        'capture': {'state': 'complete' if version['capture_closed'] else 'capturing', 'pages': pages,
                    'totalPages': pages if version['capture_closed'] else len(capture) if source['kind'] == 'file' else None,
                    'discoveredPages': max(pages, len(capture)), 'bytesReceived': None},
        'extraction': {'completed': sum(bool(p['extracted']) and not p['extracting'] for p in stages),
                       'total': pages if version['capture_closed'] else None},
        'verification': {'completed': sum(bool(p['checked']) and not p['pending'] for p in stages),
                         'total': pages if version['capture_closed'] else None},
        'presentation': {'completed': presentation['completed'], 'total': presentation['total'] if version['capture_closed'] else None},
        'facts': {'ready': counts['pending'], 'awaitingVerification': awaiting_source, 'reviewed': counts['total'] - counts['pending'] - awaiting_source},
        'automatedComplete': complete, 'activity': activity, 'lastProgressAt': iso(version['updated_at']),
        'linkedSources': {'total': 0, 'complete': 0},
        'remaining': ([{'stage': 'capture' if not version['capture_closed'] else 'extraction',
                       'count': sum(unit['receipt'] is None for unit in units)}] if any(unit['receipt'] is None for unit in units) else [])
                      + ([{'stage': 'delivery', 'count': pending_deliveries}] if pending_deliveries else []),
        'issues': [{'kind': 'external' if any(x in unit['error_code'] for x in ('provider', 'auth', 'rate_limited', 'http_')) else 'defect',
                    'stage': unit['kind'], 'code': unit['error_code'], 'message': unit['error_code'].replace('_', ' '),
                    'count': 1, 'retryAt': iso(unit['retry_at'])} for unit in errors[:30]],
    }
    if review_page_progress:
        # Opt in so already-loaded clients with a strict schema keep working.
        progress['facts']['pagesWithReady'] = counts['ready_pages'] if version['sha256'] is not None else 0
    return {'sourceId': str(source['id']), 'documentId': str(version['id']), 'displayName': source['display_name'],
            'sourceKind': source['kind'], 'sourceUrl': source['url'], 'parentSourceId': str(source['parent_id']) if source['parent_id'] else None,
            'originPageUrl': source['origin_url'], 'status': 'ready_for_review' if counts['pending'] else 'approved' if complete else 'processing',
            'activity': activity, 'pendingFacts': counts['pending'], 'processing': not complete,
            'nextCheckAt': iso(source['next_check_at']) if source['monitor_minutes'] else None,
            'lastApprovedAt': None, 'progress': progress}


def overview(db, q='', offset=0, *, review_page_progress=False):
    rows = db.execute('''SELECT s.id FROM sources s WHERE retired_at IS NULL AND
        (display_name ILIKE %s OR EXISTS(SELECT 1 FROM versions v JOIN pages p ON p.version_id=v.id
          WHERE v.source_id=s.id AND v.current AND p.text ILIKE %s)) ORDER BY created_at DESC LIMIT 30 OFFSET %s''',
                      (f'%{q}%', f'%{q}%', offset)).fetchall()
    items = []
    for row in rows:
        source = db.execute('SELECT * FROM sources WHERE id=%s', (row['id'],)).fetchone()
        version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (row['id'],)).fetchone()
        items.append(source_row(db, source, version, review_page_progress=review_page_progress))
    total = db.execute('''SELECT count(*) AS n FROM sources s WHERE retired_at IS NULL AND
        (display_name ILIKE %s OR EXISTS(SELECT 1 FROM versions v JOIN pages p ON p.version_id=v.id
          WHERE v.source_id=s.id AND v.current AND p.text ILIKE %s))''', (f'%{q}%', f'%{q}%')).fetchone()['n']
    now = iso(datetime.now(timezone.utc))
    paused = (db.execute('SELECT paused FROM settings WHERE id=1').fetchone() or {}).get('paused')
    return {'schemaVersion': 2, 'observedAt': now, 'host': {'state': 'paused' if paused else 'busy' if any(item['processing'] for item in items) else 'idle',
            'observedAt': now}, 'items': items, 'total': total, 'pollAfterMs': 5000}


def fact_rows(db, version_id):
    return db.execute('''SELECT f.*, e.parent_key,e.source_label,e.name AS entity_name, d.id AS decision_id,
        CASE WHEN d.decision='approved' AND delivery.state='revoked' THEN NULL ELSE d.decision END AS decision,d.actor_id,d.value AS decision_value,
        original.version_id AS approval_version_id,d.fact_sha256 AS approved_fact_sha256,d.evidence_sha256 AS approved_evidence_sha256 FROM facts f
        LEFT JOIN entities e ON e.key=f.subject_key
        LEFT JOIN LATERAL(SELECT * FROM decisions WHERE fact_id=f.id OR id=f.inherited_decision_id ORDER BY created_at DESC,id DESC LIMIT 1) d ON true
        LEFT JOIN deliveries delivery ON delivery.id=d.request_id
        LEFT JOIN facts original ON original.id=d.fact_id
        WHERE f.version_id=%s AND NOT f.superseded ORDER BY f.created_at,f.subject_key,f.field,f.id''', (version_id,)).fetchall()


def page_status_rows(db, version_id):
    # Jobs are attempts and image/text chunks, never document pages. Count each
    # review page once, including any captured components it owns.
    return db.execute('''SELECT p.id,
        count(u.id) FILTER(WHERE u.receipt IS NULL) AS pending,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind<>'verify') AS extracting,
        bool_or(u.receipt IS NOT NULL AND u.kind IN ('extract','correct')) AS extracted,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind='correct') AS repairing,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.kind='verify') AS verifying,
        count(u.id) FILTER(WHERE u.receipt IS NULL AND u.error_code IS NOT NULL) AS issues,
        min(u.retry_at) FILTER(WHERE u.receipt IS NULL) AS retry_at,
        bool_or(u.receipt->'assessment'->>'accepted'='true') AS checked
        FROM pages p JOIN pages component ON coalesce(component.container_page_id,component.id)=p.id
        LEFT JOIN units u ON u.version_id=p.version_id AND u.input->>'pageId'=component.id::text
          AND (u.input->>'recipe'=ANY(%s) OR u.kind IN ('transcribe','render_web','image_regions'))
          AND u.kind IN ('extract','correct','verify','transcribe','render_web','image_regions')
          AND NOT coalesce(u.receipt ?| array['replacedByRecipe','replacedByPhotoRecipe'],false)
        WHERE p.version_id=%s AND p.container_page_id IS NULL GROUP BY p.id''', (COMPATIBLE_RECIPES, version_id)).fetchall()


def page_interpretations(db, version_id):
    rows = page_status_rows(db, version_id)
    return {str(row['id']): {
        'state': 'waiting' if row['issues'] else 'repairing' if row['repairing'] else
                 'verifying' if row['verifying'] else 'processing' if row['pending'] else
                 'complete' if row['checked'] else 'pending',
        'pendingUnits': row['pending'], 'issueCount': row['issues'], 'retryAt': iso(row['retry_at'])}
        for row in rows}


def document_subject_order(subjects, entities, pages):
    """Order the hierarchy by its printed entries, not by incidental map facts."""
    from .semantics import normalize
    import re

    def position(subject):
        entity = entities.get(subject['key'], {})
        citations = [entity['citation']] if entity.get('citation') else []
        citations += [f['citation'] for f in subject['facts'] if f['field'] in ('name', 'source_label', 'parent')]
        # Historical flat candidates may lack an entity/identity claim.
        if not citations:
            citations = [f['citation'] for f in subject['facts']]
        text_positions, visual_positions = [], []
        for cite in citations:
            page = pages.get(cite['pageId'])
            if not page:
                continue
            locator = cite.get('locator', {})
            if locator.get('evidenceKind') == 'visual':
                region = locator.get('region')
                if region:
                    visual_positions.append((page['number'], region['y'], region['x']))
                continue
            quote = normalize(cite['sourceText'])
            texts = [page['text'], *[layer['text'] for layer in (page.get('geometry') or {}).get('layers', [])]]
            offsets = [normalize(text).find(quote) for text in texts] if quote else []
            offsets = [offset for offset in offsets if offset >= 0]
            if offsets:
                text_positions.append((page['number'], min(offsets), 0))
        # Never sort an unfound quote at -1, or use a UUID as reading order.
        anchor = min(text_positions or visual_positions or [(float('inf'), 0, 0)])
        label = subject.get('sourceLabel') or subject['name']
        natural = tuple((0, int(part)) if part.isdigit() else (1, normalize(part))
                        for part in re.split(r'(\d+)', label))
        return (*anchor, natural, subject['key'])

    children = {}
    for subject in subjects.values():
        children.setdefault(subject.get('parentKey'), []).append(subject)
    ordered, visited = [], set()

    def visit(subject):
        if subject['key'] in visited:
            return
        visited.add(subject['key'])
        ordered.append(subject)
        for child in sorted(children.get(subject['key'], []), key=position):
            visit(child)

    for subject in sorted(subjects.values(), key=position):
        if subject.get('parentKey') not in subjects:
            visit(subject)
    for subject in sorted(subjects.values(), key=position):
        visit(subject)  # Preserve malformed historical rows without looping.
    return ordered


def workspace(db, source_id, version_id=None):
    source = db.execute('SELECT * FROM sources WHERE id=%s', (source_id,)).fetchone()
    if not source:
        return None
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND ' + ('id=%s' if version_id else 'current'),
                         (source_id, version_id) if version_id else (source_id,)).fetchone()
    if not version:
        return None
    base = source_row(db, source, version)
    interpretations = page_interpretations(db, version['id'])
    subjects = OrderedDict()
    facts = fact_rows(db, version['id'])
    entities = {row['key']: row for row in db.execute('SELECT * FROM entities WHERE version_id=%s', (version['id'],)).fetchall()}
    cited_ids = {str(fact['page_id']) for fact in facts}
    cited_ids.update(c['pageId'] for fact in facts for c in fact['citation']['locator'].get('contextCitations', []))
    cited_ids.update(e['citation']['pageId'] for e in entities.values())
    pages = db.execute('SELECT id,number,title,text,image_blob,url,width,height,geometry,container_page_id,web_evidence FROM pages WHERE version_id=%s OR id=ANY(%s::uuid[]) ORDER BY number',
                       (version['id'], list(cited_ids))).fetchall()
    missing_containers={p['container_page_id'] for p in pages if p['container_page_id']} - {p['id'] for p in pages}
    if missing_containers:
        pages+=db.execute('SELECT id,number,title,text,image_blob,url,width,height,geometry,container_page_id,web_evidence FROM pages WHERE id=ANY(%s::uuid[])',
                          (list(missing_containers),)).fetchall()
        pages.sort(key=lambda p:p['number'])
    by_id = {str(page['id']): page for page in pages}
    for fact in facts:
        key = fact['subject_key']
        subject = subjects.setdefault(key, {'key': key, 'kind': fact['subject_kind'], 'name': fact['entity_name'] or fact['subject_name'],
                                           'section': fact['subject_kind'], 'facts': [], 'ready': True, 'waitingReason': None})
        if fact['entity_name'] is not None:
            subject.update(parentKey=fact['parent_key'], sourceLabel=fact['source_label'])
        approval = {'id': str(fact['decision_id']), 'actorUserId': str(fact['actor_id']), 'documentId': str(fact['approval_version_id']),
                    'factSha256': fact['approved_fact_sha256'], 'evidenceSha256': fact['approved_evidence_sha256'], 'kind': 'fact_decision'} if fact['decision'] == 'approved' else None
        subject['facts'].append({'key': str(fact['id']), 'field': fact['field'], 'value': fact['value'],
                                'factSha256': fact['fact_sha256'], 'citation': fact['citation'], 'decision': fact['decision'] or 'pending',
                                'sourceLocations': [locate(cite, by_id[cite['pageId']]) for cite in
                                    [fact['citation'], *fact['citation']['locator'].get('contextCitations', [])]
                                    if cite['pageId'] in by_id and (cite is fact['citation'] or fact['field'] == 'parent')],
                                'supportingCitations': fact['citation']['locator'].get('contextCitations', []),
                                'reviewerUserId': str(fact['actor_id']) if fact['actor_id'] else None, 'approval': approval,
                                'removed': fact['removed'], 'verificationNote': fact['verification_note'], 'uncertain': fact['uncertain'],
                                'ready': fact['ready'] and version['sha256'] is not None})
    for key in list(subjects):
        ancestor = subjects[key].get('parentKey')
        while ancestor and ancestor not in subjects:
            entity = entities[ancestor]
            subjects[ancestor] = {'key': ancestor, 'kind': entity['kind'], 'name': entity['name'], 'section': entity['kind'],
                                 'parentKey': entity['parent_key'], 'sourceLabel': entity['source_label'], 'facts': [],
                                 'ready': True, 'waitingReason': None}
            ancestor = entity['parent_key']
    versions = db.execute('SELECT * FROM versions WHERE source_id=%s ORDER BY number DESC', (source_id,)).fetchall()
    feedback = db.execute('SELECT * FROM feedback WHERE version_id=%s ORDER BY created_at DESC', (version['id'],)).fetchall()
    deliveries = db.execute('SELECT * FROM deliveries WHERE version_id=%s ORDER BY id', (version['id'],)).fetchall()
    ordered_subjects = document_subject_order(subjects, entities, by_id)
    for number, subject in enumerate(ordered_subjects, 1):
        subject['rowNumber'] = number
    fields = sorted({row['field'] for row in facts})
    preferred = ['name', 'source_label', 'parent', 'grade', 'description', 'height', 'latitude', 'longitude', 'access', 'hazard']
    fields = ['$subject', *[field for field in preferred if field in fields], *[field for field in fields if field not in preferred]]
    source_labels = {row['field']: row['citation']['locator']['sourceField'] for row in facts
                     if row['citation']['locator'].get('sourceField')}
    groups = {}
    if source['kind'] == 'web':
        groups = {str(page['id']): {'key': str(page['id']), 'title': page['title'], 'pageIds': [str(page['id'])], 'order': page['number']}
                  for page in pages if page['container_page_id'] is None}
        for subject in ordered_subjects:
            locations = sorted(subject['facts'], key=lambda fact: fact['citation']['pageNumber'])
            if not locations:
                continue
            origin=by_id[locations[0]['citation']['pageId']]
            subject['groupKey'] = str(origin['container_page_id'] or origin['id'])
            group = groups[subject['groupKey']]
            group['pageIds'] = list(dict.fromkeys([*group['pageIds'], *[fact['citation']['pageId'] for fact in locations]]))
    return {**{key: base[key] for key in ('sourceId', 'documentId', 'displayName', 'status', 'activity', 'processing', 'pendingFacts', 'nextCheckAt')},
            'runId': str(version['id']), 'reviewRevision': digest([(str(row['id']), row['fact_sha256'], str(row['decision_id'])) for row in facts]),
            'columns': [{'letter': column_letter(i), 'field': name, **({'label': source_labels[name]} if name in source_labels else {})}
                        for i, name in enumerate(fields)],
            'subjects': ordered_subjects, 'context': [], **({'reviewGroups': list(groups.values())} if groups else {}),
            'pages': [{'id': str(page['id']), 'pageNumber': page['number'], 'title': page['title'], 'text': page['text'],
                       'imageUrl': f"/api/workspace/v1/pages/{page['id']}/image" if page['image_blob'] else None,
                       'sourceUrl': page['url'], 'width': page['width'], 'height': page['height'],
                       'presentation': (page['geometry'] or {}).get('presentation'),
                       **({'interpretation': interpretations[str(page['id'])]} if str(page['id']) in interpretations else {})} for page in pages],
            'versions': [{'documentId': str(row['id']), 'capturedAt': iso(row['captured_at']), 'current': row['current'],
                          'approvedFacts': db.execute("SELECT count(*) AS n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s AND d.decision='approved'", (row['id'],)).fetchone()['n']} for row in versions],
            'feedback': [{'id': str(row['id']), 'prompt': row['prompt'], 'state': row['state'], 'summary': row['summary'],
                          'createdAt': iso(row['created_at']), 'targetKeys': row['targets']} for row in feedback],
            'deliveries': [{'id': str(row['id']), 'state': row['state'], 'errorCode': row['error_code'], 'receipt': row['receipt']} for row in deliveries]}
