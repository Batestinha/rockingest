"""A person's decisions on climb import proposals (climb_proposals; user decision 2026-11-19).

- Approving proposals is one request covering up to MAX_PROPOSALS climbs, so a whole
  sector can be approved at once. It records the person's decision on every open
  reading those proposals show and the reviewed content of every record they change.
  Platform signs its exact payload, as for any approval (AGENTS.md: an authenticated
  person approves exact values and evidence).
- Sending proposals back asks for a corrected reading in the person's own words;
  the existing correction path rereads the source.
- Editing writes the person's own reading of one fact. The climb then assembles a
  new proposal that shows it, which the person approves like any other. An edit is
  never approved by itself, and no automatic approval ever covers it.

Nothing here runs unless ``settings.proposal_review`` is on.
"""
import re

from psycopg.types.json import Jsonb

from . import fact_revisions
from .climb_proposals import REVIEWER_RECIPE, enabled
from .db import add_unit, audit, digest, stable_id
from .intake import fail

CONTRACT = 'rockingest.climb-proposal-approval.v1'
MAX_PROPOSALS = 50
MAX_FACTS = 500
MAX_EDITS = 50
MAX_EVIDENCE = 2000
UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
SHA = re.compile(r'^[a-f0-9]{64}$')


def _require_enabled(db):
    if not enabled(db):
        fail('proposal_review_disabled', 404)


def _retired(db):
    """Automatic delivery mode reviews in Rockdev. History stays readable."""
    from .operation_modes import approves_doubts
    if approves_doubts(db):
        fail('proposal_review_retired', 410)


def _version(db, source_id, run_id=None, *, lock=False):
    version = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.source_id=%s AND v.current AND s.retired_at IS NULL AND (%s::uuid IS NULL OR v.id=%s::uuid)'''
                         + (' FOR UPDATE OF v' if lock else ''), (source_id, run_id, run_id)).fetchone()
    if not version or not version['sha256']:
        fail('review_source_not_ready')
    return version


def _uuid(value):
    return isinstance(value, str) and bool(UUID.match(value))


def _checked(body):
    if not isinstance(body, dict) or not _uuid(body.get('requestId')) or not _uuid(body.get('runId')):
        fail('invalid_proposal_decision', 400)
    if body.get('decision') not in ('approved', 'sent_back'):
        fail('invalid_proposal_decision', 400)
    items = body.get('proposals')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PROPOSALS:
        fail('invalid_proposal_decision', 400)
    for item in items:
        if not isinstance(item, dict) or set(item) != {'proposalId', 'reviewSha256'} or not _uuid(item['proposalId']) \
                or not isinstance(item['reviewSha256'], str) or not SHA.match(item['reviewSha256']):
            fail('invalid_proposal_decision', 400)
    if len({i['proposalId'] for i in items}) != len(items):
        fail('duplicate_proposal_decision', 400)
    prompt = (body.get('feedback') or {}).get('prompt', '') if isinstance(body.get('feedback'), dict) else ''
    if body['decision'] == 'sent_back' and not (isinstance(prompt, str) and 0 < len(prompt.strip()) <= 4000):
        fail('send_back_reason_required', 400)
    return items


def _proposals(db, version, items):
    """The selected proposals, locked, exactly as the person saw them."""
    rows = {str(r['id']): r for r in db.execute('''SELECT * FROM climb_proposals WHERE id=ANY(%s::uuid[])
        ORDER BY id FOR UPDATE''', ([i['proposalId'] for i in items],)).fetchall()}
    chosen = []
    for item in items:
        row = rows.get(item['proposalId'])
        if not row or str(row['version_id']) != str(version['id']) or row['state'] != 'awaiting_review' \
                or row['review_sha256'] != item['reviewSha256']:
            fail('proposal_changed')
        chosen.append(row)
    return chosen


def _open_facts(db, version, proposals):
    """The open readings of these proposals, unchanged since they were offered."""
    from .retired_reviewers import lapsed
    expected = {}
    for row in proposals:
        for item in row['summary']['openFacts']:
            expected[item['factId']] = item['revisionId']
    if not expected:
        return [], {}
    facts = db.execute(f'''SELECT f.* FROM facts f WHERE f.id=ANY(%s::uuid[]) AND f.version_id=%s AND f.ready
        AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND NOT {lapsed('d')}) ORDER BY f.id''',
                       (sorted(expected), version['id'])).fetchall()
    if len(facts) != len(expected) or any(str(f['delivery_revision_id']) != expected[str(f['id'])] for f in facts):
        fail('proposal_changed')
    try:
        revisions = fact_revisions.exact_revisions(db, facts)
    except ValueError:
        fail('proposal_changed')
    if len({str(r['observation_id']) for r in revisions.values()}) != len(facts):
        fail('competing_observation_revisions')
    try:
        fact_revisions.assert_all_current(db, list(revisions.values()))
    except ValueError:
        fail('review_revision_predecessor_changed')
    return facts, revisions


def _coverage(row):
    return [{'id': r['id'], 'reviewSha256': r['reviewSha256']} for r in row['summary']['records'] if not r['reference']]


def validate_envelope(payload):
    """The shared reviewed-fact rules for its facts, plus the proposals it covers."""
    from .reviewed_contract import validate_envelope as validate_facts
    if set(payload) != {'schemaVersion', 'contract', 'sourceSystem', 'sourceId', 'sourceDocumentId', 'ingestionRunId',
                        'sourceSha256', 'idempotencyKey', 'submittedByUserId', 'facts', 'proposals'} \
            or payload['schemaVersion'] != 2 or payload['contract'] != CONTRACT:
        raise ValueError('invalid_proposal_envelope')
    if payload['facts']:
        validate_facts({**{k: v for k, v in payload.items() if k != 'proposals'}, 'contract': 'rockingest.approved-facts.v2'})
    proposals = payload['proposals']
    if not 1 <= len(proposals) <= MAX_PROPOSALS or len({p['proposalId'] for p in proposals}) != len(proposals):
        raise ValueError('invalid_proposal_envelope')
    for proposal in proposals:
        if set(proposal) != {'proposalId', 'climbId', 'reviewSha256', 'records'} or not SHA.match(proposal['reviewSha256']) \
                or len(proposal['records']) > 4096 or any(set(r) != {'id', 'reviewSha256'} or not SHA.match(r['reviewSha256'])
                                                          for r in proposal['records']):
            raise ValueError('invalid_proposal_envelope')


def prepare(db, actor, source_id, body):
    """Bind the person's decision to exactly what they reviewed; Platform signs an approval."""
    _retired(db)
    _require_enabled(db)
    items = _checked(body)
    request_id = body['requestId']
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (request_id,))
    prior = db.execute('SELECT * FROM decision_requests WHERE id=%s', (request_id,)).fetchone()
    if prior:
        if prior['state'] == 'stale':
            fail('proposal_changed')
        if str(prior['actor_id']) != actor or str(prior['source_id']) != source_id or prior['input_sha256'] != digest(body):
            fail('idempotency_conflict')
        return {'id': request_id, 'payload': prior['payload'], 'payloadSha256': prior['payload_sha256'], 'state': prior['state']}
    version = _version(db, source_id, body['runId'], lock=True)
    proposals = _proposals(db, version, items)
    payload = sha = None
    facts = []
    if body['decision'] == 'approved':
        from .review import reviewed_entry
        facts, revisions = _open_facts(db, version, proposals)
        if len(facts) > MAX_FACTS:
            # The shared envelope bounds one approval; the page approves a sector in parts.
            fail('proposal_batch_too_large', 400)
        payload = {'schemaVersion': 2, 'contract': CONTRACT, 'sourceSystem': 'CLIMBING_INGEST', 'sourceId': source_id,
                   'sourceDocumentId': str(version['id']), 'ingestionRunId': str(version['id']), 'sourceSha256': version['sha256'],
                   'idempotencyKey': request_id, 'submittedByUserId': actor,
                   'facts': [reviewed_entry(version, actor, request_id, f, revisions[str(f['id'])]) for f in facts],
                   'proposals': [{'proposalId': str(p['id']), 'climbId': p['climb_id'], 'reviewSha256': p['review_sha256'],
                                  'records': _coverage(p)} for p in proposals]}
        try:
            validate_envelope(payload)
        except ValueError as error:
            fail(str(error))
        sha = fact_revisions.wire_digest(payload)
    # 'body.runId' and 'body.decisions' let protected_sql and materialize see the
    # facts this prepared request binds, as for a fact decision.
    db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s)''',
               (request_id, source_id, actor, digest(body),
                Jsonb({'kind': 'proposal', 'request': body,
                       'body': {'runId': str(version['id']), 'decisions': [{'factSha256': f['fact_sha256']} for f in facts]}}),
                Jsonb(payload), sha))
    return {'id': request_id, 'payload': payload, 'payloadSha256': sha, 'state': 'prepared'}


def _feedback_targets(db, version, row):
    """Facts a send-back asks to reread: its open readings, else the climb's own facts."""
    ids = [f['factId'] for f in row['summary']['openFacts']]
    if ids:
        return db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', (ids,)).fetchall()
    return db.execute('''SELECT f.* FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND b.source_subject_id=%s AND NOT f.superseded AND NOT f.removed AND f.ready
        ORDER BY f.id LIMIT 100''', (version['id'], row['summary']['climb']['subjectId'])).fetchall()


def commit(db, actor, source_id, request_id, authorization):
    _retired(db)
    _require_enabled(db)
    row = db.execute('SELECT * FROM decision_requests WHERE id=%s FOR UPDATE', (request_id,)).fetchone()
    if not row or str(row['actor_id']) != actor or str(row['source_id']) != source_id or row['input'].get('kind') != 'proposal':
        fail('decision_request_not_found', 404)
    if row['state'] == 'committed':
        return receipt(db, request_id)
    if row['state'] != 'prepared':
        fail('proposal_changed')
    body = row['input']['request']
    version = _version(db, source_id, body['runId'], lock=True)
    proposals = _proposals(db, version, body['proposals'])
    from .review import record_decision, record_feedback
    subjects = {p['summary']['climb']['subjectId'] for p in proposals}
    if body['decision'] == 'approved':
        facts, revisions = _open_facts(db, version, proposals)
        if sorted(str(revisions[str(f['id'])]['id']) for f in facts) != sorted(f['revisionId'] for f in row['payload']['facts']):
            fail('proposal_changed')
        required = {'schemaVersion': 1, 'contract': 'platform.approved-delivery.v1', 'payloadSha256': row['payload_sha256'],
                    'idempotencyKey': request_id, 'approvingUserId': actor, 'destination': 'rockdb', 'applicationKey': 'climbing-ingest'}
        if not authorization or any(authorization.get(key) != value for key, value in required.items()):
            fail('approval_authorization_mismatch', 403)
        # The seal (review.proof) reads the signed payload from here, as for any approval.
        db.execute('''INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id,workflow_id,state)
            VALUES(%s,%s,%s,%s,%s,%s,'reviewed')''', (request_id, version['id'], Jsonb(row['payload']), row['payload_sha256'],
                                                      authorization['id'], f'deliver:{request_id}:0'))
        for fact in facts:
            record_decision(db, request_id, actor, fact, 'approved', fact['value'], 'Approved in climb import proposal', source_id)
            subjects.add(revisions[str(fact['id'])]['payload']['sourceSubjectId'])
        for proposal in proposals:
            for record in _coverage(proposal):
                db.execute('''INSERT INTO climb_record_reviews(source_id,record_id,review_sha256,request_id,proposal_id)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                           (proposal['source_id'], record['id'], record['reviewSha256'], request_id, proposal['id']))
        db.execute('''UPDATE climb_proposals SET state='approved',request_id=%s,updated_at=now() WHERE id=ANY(%s::uuid[])''',
                   (request_id, [p['id'] for p in proposals]))
        if revisions:
            fact_revisions.refresh_successors(db, [str(r['observation_id']) for r in revisions.values()])
    else:
        prompt = body['feedback']['prompt'].strip()
        for proposal in proposals:
            feedback_ids = []
            name = proposal['summary']['climb'].get('name') or 'this climb'
            targets = _feedback_targets(db, version, proposal)
            if not targets:
                # Nothing to reread would only offer the same proposal again at once.
                fail('send_back_without_readings')
            for fact in targets:
                feedback_ids.append(record_feedback(db, version, actor, request_id, fact,
                                                    f'Reviewer sent back the import proposal for {name}: {prompt}'))
            db.execute('''UPDATE climb_proposals SET state='sent_back',request_id=%s,
                summary=summary||jsonb_build_object('feedbackIds',%s::jsonb,'sentBackWith',%s::text),updated_at=now() WHERE id=%s''',
                       (request_id, Jsonb(feedback_ids), prompt, proposal['id']))
    db.execute("UPDATE decision_requests SET state='committed',authorization_id=%s WHERE id=%s",
               (authorization['id'] if authorization and body['decision'] == 'approved' else None, request_id))
    from .climb_assembly import request as request_assembly
    request_assembly(db, version['id'], subjects=sorted(subjects))
    audit(db, actor, 'climb_proposals.decided', source_id, {'requestId': request_id, 'decision': body['decision'],
          'proposalIds': [str(p['id']) for p in proposals], 'payloadSha256': row['payload_sha256'],
          'humanApprovalCreated': body['decision'] == 'approved'})
    return receipt(db, request_id)


def receipt(db, request_id):
    return {'requestId': str(request_id),
            'decisionIds': [str(r['id']) for r in db.execute('SELECT id FROM decisions WHERE request_id=%s ORDER BY id', (request_id,))],
            'proposalIds': [str(r['id']) for r in db.execute('SELECT id FROM climb_proposals WHERE request_id=%s ORDER BY id', (request_id,))]}


def _valid_value(fact, value):
    from .climbing_core import validate_claim
    from .reviewed_contract import validate_schema, validate_spatial, validate_value
    try:
        validate_value(value)
        validate_claim(fact['subject_kind'], fact['field'], value)
        if fact['field'] == 'spatial_observation':
            validate_spatial(value)
        if fact['field'] == 'subject_relation':
            validate_schema('source.subject-relation.v1', value)
    except ValueError as error:
        problem = str(error)[:120]
    except Exception:  # a JSON schema failure
        problem = 'schema'
    else:
        return
    fail('invalid_reviewer_value:' + problem, 400)


def edit(db, actor, source_id, proposal_id, body):
    """Write the person's own reading of facts shown in a proposal; the climb re-assembles."""
    _retired(db)
    _require_enabled(db)
    if not isinstance(body, dict) or not _uuid(body.get('requestId')) or not isinstance(body.get('reviewSha256'), str) \
            or not isinstance(body.get('edits'), list) or not 1 <= len(body['edits']) <= MAX_EDITS:
        fail('invalid_proposal_edit', 400)
    request_id = body['requestId']
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (request_id,))
    done = db.execute("SELECT details FROM audit WHERE action='climb_proposal.edited' AND resource_id=%s", (request_id,)).fetchone()
    if done:
        return done['details']['receipt']
    proposal = db.execute('SELECT * FROM climb_proposals WHERE id=%s FOR UPDATE', (proposal_id,)).fetchone()
    if not proposal or str(proposal['source_id']) != source_id or proposal['state'] != 'awaiting_review' \
            or proposal['review_sha256'] != body['reviewSha256']:
        fail('proposal_changed')
    version = _version(db, source_id, str(proposal['version_id']), lock=True)
    assembly = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s', (proposal['assembly_id'],)).fetchone()
    if not assembly:
        fail('proposal_changed')
    dependencies = set(assembly['candidate'].get('dependencies') or [])
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (source_id,)).fetchone()['fact_visibility']
    edited, subjects = [], {proposal['summary']['climb']['subjectId']}
    for item in body['edits']:
        if not isinstance(item, dict) or set(item) - {'factId', 'value', 'note'} or not _uuid(item.get('factId')) or 'value' not in item:
            fail('invalid_proposal_edit', 400)
        note = item.get('note') or ''
        if not isinstance(note, str) or len(note) > 2000:
            fail('invalid_proposal_edit', 400)
        fact = db.execute('''SELECT f.*,b.source_subject_id FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE f.id=%s AND f.version_id=%s AND NOT f.superseded AND NOT f.removed FOR UPDATE OF f''',
                          (item['factId'], version['id'])).fetchone()
        if not fact or str(fact['source_subject_id']) not in dependencies:
            fail('proposal_changed')
        if item['value'] == fact['value']:
            continue
        _valid_value(fact, item['value'])
        revision = fact_revisions.exact_revision(db, fact)
        if not revision:
            fail('review_contract_changed')
        unit = add_unit(db, version['id'], 'reviewer_edit', stable_id(request_id, str(fact['id'])),
                        {'factId': str(fact['id']), 'proposalId': str(proposal['id']), 'requestId': request_id, 'actorId': actor})
        db.execute("UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL",
                   (Jsonb({'reviewerEdit': True, 'actorId': actor}), unit))
        identifier = stable_id(request_id, str(fact['id']), REVIEWER_RECIPE)
        reason = 'Reviewer edit' + (': ' + note.strip() if note.strip() else '')
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
            fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
                   (identifier, version['id'], fact['page_id'], unit, fact['subject_key'], fact['subject_kind'], fact['subject_name'],
                    fact['field'], Jsonb(item['value']), Jsonb(fact['citation']), digest(item['value']), fact['evidence_sha256'],
                    reason, REVIEWER_RECIPE))
        # The person's reading replaces the automatic one for this observation; the
        # replaced fact and any approval of it remain history.
        db.execute('UPDATE facts SET superseded=true WHERE id=%s', (fact['id'],))
        created = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, created, subject_id=str(fact['source_subject_id']), observation=str(revision['observation_id']),
                                   visibility=visibility, successor=True, reason=REVIEWER_RECIPE)
        edited.append({'factId': str(identifier), 'replacedFactId': str(fact['id']), 'field': fact['field']})
        subjects.add(str(fact['source_subject_id']))
    result = {'proposalId': str(proposal['id']), 'edited': edited, 'state': 'reassembling' if edited else 'unchanged'}
    if edited:
        db.execute("UPDATE climb_proposals SET state='superseded',updated_at=now() WHERE id=%s", (proposal['id'],))
        from .climb_assembly import request as request_assembly
        request_assembly(db, version['id'], subjects=sorted(subjects))
    audit(db, actor, 'climb_proposal.edited', request_id, {'proposalId': str(proposal['id']), 'receipt': result,
          'humanApprovalCreated': False})
    return result


def listing(db, source_id, *, state='awaiting_review', sector=None, offset=0, limit=50):
    """Proposals of a source's current version, grouped by sector; never the full records."""
    _require_enabled(db)
    if state not in ('awaiting_review', 'approved', 'sent_back'):
        fail('invalid_proposal_state', 400)
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    version = _version(db, source_id)
    from .climb_proposals import mode
    sectors = db.execute('''SELECT sector_id,max(summary#>>'{sector,name}') sector_name,
        count(*) FILTER(WHERE state='awaiting_review') awaiting,count(*) FILTER(WHERE state='approved') approved,
        count(*) FILTER(WHERE state='sent_back') sent_back
        FROM climb_proposals WHERE version_id=%s AND state<>'superseded' GROUP BY sector_id
        ORDER BY max(summary#>>'{sector,name}') NULLS LAST,sector_id NULLS LAST''', (version['id'],)).fetchall()
    rows = db.execute('''SELECT id,climb_id,sector_id,review_sha256,state,updated_at,summary->'climb' climb,
        summary#>>'{sector,name}' sector_name,jsonb_array_length(summary->'openFacts') open_facts,
        jsonb_array_length(summary->'unreviewedRecordIds') unreviewed_records,summary->'update' "update",
        count(*) OVER() total FROM climb_proposals WHERE version_id=%s AND state=%s
        AND (%s::text IS NULL OR sector_id IS NOT DISTINCT FROM %s::text)
        ORDER BY summary#>>'{sector,name}' NULLS LAST,summary#>>'{climb,name}' NULLS LAST,id
        OFFSET %s LIMIT %s''', (version['id'], state, sector, None if sector in ('', '__unassigned__') else sector, offset, limit)).fetchall()
    return {'sourceId': source_id, 'runId': str(version['id']), 'mode': mode(db, version['id']),
            'sectors': [{'id': r['sector_id'], 'name': r['sector_name'], 'awaiting': r['awaiting'], 'approved': r['approved'],
                         'sentBack': r['sent_back']} for r in sectors],
            'items': [{'id': str(r['id']), 'climbId': r['climb_id'], 'sectorId': r['sector_id'], 'sectorName': r['sector_name'],
                       'reviewSha256': r['review_sha256'], 'state': r['state'], 'updatedAt': r['updated_at'].isoformat(),
                       'climb': r['climb'], 'openFacts': r['open_facts'], 'unreviewedRecords': r['unreviewed_records'],
                       'update': r['update']} for r in rows],
            'total': rows[0]['total'] if rows else 0, 'offset': offset}


def detail(db, proposal_id):
    """One proposal: its records as they would be imported, and the evidence behind them."""
    _require_enabled(db)
    row = db.execute('SELECT * FROM climb_proposals WHERE id=%s', (proposal_id,)).fetchone()
    if not row:
        fail('proposal_not_found', 404)
    assembly = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s', (row['assembly_id'],)).fetchone()
    records = assembly['candidate'].get('records') if assembly else None
    revisions = sorted({e for r in (records or []) for e in (r.get('evidenceIds') or ())}
                       | {f['revisionId'] for f in row['summary']['openFacts']})[:MAX_EVIDENCE]
    evidence = db.execute('''SELECT r.id revision_id,f.id fact_id,f.field,f.value,f.page_id,f.subject_name,f.recipe,
        f.uncertain,f.verification_note,f.citation->'locator' locator,p.number page_number,p.title page_title,
        p.image_blob IS NOT NULL has_image,
        EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id WHERE d.fact_id=f.id
            AND d.decision='approved' AND NOT (q.input ? 'system')) human_approved,
        EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id WHERE d.fact_id=f.id
            AND d.decision='approved' AND q.input ? 'system') automatic_approved
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id JOIN pages p ON p.id=f.page_id
        WHERE r.id=ANY(%s::uuid[]) ORDER BY p.number,f.field,r.id''', (revisions,)).fetchall()
    from .climb_proposals import bounded
    return {'proposal': {'id': str(row['id']), 'sourceId': str(row['source_id']), 'runId': str(row['version_id']),
                         'climbId': row['climb_id'], 'sectorId': row['sector_id'], 'state': row['state'],
                         'reviewSha256': row['review_sha256'], 'updatedAt': row['updated_at'].isoformat(), **row['summary']},
            'records': records,
            'evidence': [{'revisionId': str(e['revision_id']), 'factId': str(e['fact_id']), 'field': e['field'],
                          'value': bounded(e['value']), 'subjectName': e['subject_name'],
                          'reviewerEdit': e['recipe'] == REVIEWER_RECIPE, 'uncertain': e['uncertain'],
                          'verificationNote': e['verification_note'], 'pageId': str(e['page_id']),
                          'pageNumber': e['page_number'], 'pageTitle': e['page_title'],
                          'imageUrl': f"/api/workspace/v1/pages/{e['page_id']}/image" if e['has_image'] else None,
                          'approval': 'human' if e['human_approved'] else 'automatic' if e['automatic_approved'] else 'open'}
                         for e in evidence]}
