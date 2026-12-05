from datetime import datetime, timezone, timedelta

from psycopg.types.json import Jsonb

from .db import digest, uid, stable_id, add_unit, enqueue, schedule_next, audit
from .intake import fail
from . import fact_revisions


def selected_facts(db, source_id, body):
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND id=%s AND current AND NOT EXISTS(SELECT 1 FROM sources s WHERE s.id=source_id AND s.retired_at IS NOT NULL) FOR UPDATE',
                         (source_id, body['runId'])).fetchone()
    if not version or not version['sha256']:
        fail('review_source_not_ready')
    decisions = body.get('decisions', [])
    if not 1 <= len(decisions) <= 500:
        fail('invalid_decisions', 400)
    if any(decision['decision'] not in ('approved', 'rejected', 'corrected') for decision in decisions):
        fail('invalid_decision', 400)
    # One query each, so a full batch does not cost a thousand round trips.
    candidates = {}
    for fact in db.execute('''SELECT * FROM facts WHERE version_id=%s AND fact_sha256=ANY(%s) AND ready AND NOT superseded ORDER BY id''',
                           (version['id'], [decision['factSha256'] for decision in decisions])).fetchall():
        candidates.setdefault((fact['subject_key'], fact['field'], fact['fact_sha256'], fact['evidence_sha256']), fact)
    chosen = []
    for decision in decisions:
        fact = candidates.get((decision['subjectKey'], decision['field'], decision['factSha256'], decision['evidenceSha256']))
        if not fact:
            fail('review_evidence_changed')
        chosen.append((fact, decision))
    priors = {row['fact_id']: row for row in db.execute('''SELECT f.id AS fact_id,latest.*,
        EXISTS(SELECT 1 FROM decisions approved LEFT JOIN deliveries sent ON sent.id=approved.request_id
            WHERE (approved.fact_id=f.id OR approved.id=f.inherited_decision_id)
            AND approved.decision='approved' AND sent.state IS DISTINCT FROM 'revoked') AS active_approval
        FROM facts f CROSS JOIN LATERAL(
        SELECT d.id,d.decision,delivery.state AS delivery_state FROM decisions d LEFT JOIN deliveries delivery ON delivery.id=d.request_id
        WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id ORDER BY d.created_at DESC,d.id DESC LIMIT 1) latest
        WHERE f.id=ANY(%s::uuid[])''', ([fact['id'] for fact, _ in chosen],)).fetchall()}
    selected = []
    for fact, decision in chosen:
        prior = priors.get(fact['id'])
        # A correction records feedback for a new reading; it neither rewrites
        # the approved fact nor authorizes a replacement delivery. Keep the old
        # approval sealed while allowing the reviewer to amend their request.
        if prior and prior['active_approval'] and decision['decision'] != 'corrected':
            fail('fact_already_approved')
        selected.append((fact, decision, str(prior['id']) if prior else None))
    if len({str(item[0]['id']) for item in selected}) != len(selected):
        fail('duplicate_fact_decision', 400)
    return version, selected


def reviewed_entry(version, actor, request_id, fact, revision):
    """One approved fact revision, as a reviewed-facts envelope carries it."""
    return {**revision['payload'], 'factSha256': revision['sha256'],
            'approval': {'id': stable_id(request_id, str(fact['id'])), 'actorUserId': actor, 'documentId': str(version['id']),
                         'factSha256': revision['sha256'], 'evidenceSha256': fact['evidence_sha256'], 'kind': 'fact_decision'}}


def record_decision(db, request_id, actor, fact, decision, value, note, source_id):
    """Insert one human decision and its learning signal."""
    decision_id = stable_id(request_id, str(fact['id']))
    db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
               (decision_id, request_id, fact['id'], actor, decision, fact['fact_sha256'], fact['evidence_sha256'], Jsonb(value), note))
    from .model_learning import human_decision
    human_decision(db, fact, decision, decision_id, source_id)
    return decision_id


def record_feedback(db, version, actor, request_id, fact, prompt):
    """Ask for a corrected reading of one fact with the person's words; returns the feedback id."""
    feedback_id = stable_id(request_id, str(fact['id']), 'feedback')
    db.execute('INSERT INTO feedback(id,version_id,actor_id,prompt,targets) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
               (feedback_id, version['id'], actor, prompt, Jsonb([str(fact['id'])])))
    from .interpretation import enabled
    if not enabled(db):
        context = db.execute('SELECT input FROM units WHERE id=%s', (fact['unit_id'],)).fetchone()['input']
        add_unit(db, version['id'], 'correct', feedback_id, {**context, 'pageId': str(fact['page_id']), 'feedbackId': feedback_id,
                                                          'feedback': prompt, 'targetIds': [str(fact['id'])]})
    return feedback_id


def prepare(db, actor, source_id, body):
    from .operation_modes import approves_doubts
    if approves_doubts(db):
        # Automatic mode delivers to Rockdev. A fact decision is no longer the human gate.
        fail('fact_review_retired', 410)
    from .climb_proposals import enabled as proposal_review
    if proposal_review(db):
        # People review climb import proposals instead (climb_proposal_review).
        fail('fact_review_retired', 410)
    request_id = body['requestId']
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (request_id,))
    prior = db.execute('SELECT * FROM decision_requests WHERE id=%s', (request_id,)).fetchone()
    if prior:
        if prior['state']=='stale': fail('review_evidence_changed')
        if str(prior['actor_id']) != actor or str(prior['source_id']) != source_id or prior['input_sha256'] != digest(body):
            fail('idempotency_conflict')
        return {'id': request_id, 'payload': prior['payload'], 'payloadSha256': prior['payload_sha256'], 'state': prior['state']}
    version, selected = selected_facts(db, source_id, body)
    approved_facts=[fact for fact,decision,_ in selected if decision['decision']=='approved']
    revision_flags={bool(fact.get('delivery_revision_id')) for fact in approved_facts}
    if len(revision_flags)>1:
        fail('review_contract_changed')
    v2=revision_flags=={True}
    payload_facts = []
    revisions = fact_revisions.exact_revisions(db, approved_facts) if v2 else {}
    if v2 and len({str(revision['observation_id']) for revision in revisions.values()})!=len(approved_facts):
        fail('competing_observation_revisions')
    if v2:
        try: fact_revisions.assert_all_current(db,list(revisions.values()))
        except ValueError: fail('review_revision_predecessor_changed')
    preconditions = {}
    for fact, decision, prior_id in selected:
        preconditions[str(fact['id'])] = prior_id
        if decision['decision'] != 'approved':
            continue
        approval_id = stable_id(request_id, str(fact['id']))
        if v2:
            payload_facts.append(reviewed_entry(version, actor, request_id, fact, revisions[str(fact['id'])]))
            continue
        payload_facts.append({'subjectKey': fact['subject_key'], 'subjectKind': fact['subject_kind'], 'field': fact['field'],
                              'value': fact['value'], 'removed': fact['removed'], 'uncertain': fact['uncertain'],
                              'verificationNote': fact['verification_note'], 'factSha256': fact['fact_sha256'], 'citation': fact['citation'],
                              'approval': {'id': approval_id, 'actorUserId': actor, 'documentId': str(version['id']),
                                           'factSha256': fact['fact_sha256'], 'evidenceSha256': fact['evidence_sha256'], 'kind': 'fact_decision'}})
    payload = {'schemaVersion': 2 if v2 else 1, 'contract': 'rockingest.approved-facts.v2' if v2 else 'rockingest.approved-facts.v1', 'sourceSystem': 'CLIMBING_INGEST',
               'sourceId': source_id, 'sourceDocumentId': str(version['id']), 'ingestionRunId': str(version['id']),
               'sourceSha256': version['sha256'], 'idempotencyKey': request_id, 'submittedByUserId': actor,
               'facts': payload_facts} if payload_facts else None
    if v2:
        from .reviewed_contract import validate_envelope
        validate_envelope(payload)
    sha = (fact_revisions.wire_digest(payload) if v2 else digest(payload)) if payload else None
    db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s)''',
               (request_id, source_id, actor, digest(body), Jsonb({'body': body, 'preconditions': preconditions}), Jsonb(payload), sha))
    return {'id': request_id, 'payload': payload, 'payloadSha256': sha, 'state': 'prepared'}


def commit(db, actor, source_id, request_id, authorization):
    row = db.execute('SELECT * FROM decision_requests WHERE id=%s FOR UPDATE', (request_id,)).fetchone()
    if not row or str(row['actor_id']) != actor or str(row['source_id']) != source_id:
        fail('decision_request_not_found', 404)
    if row['state'] == 'committed':
        return decision_receipt(db, request_id)
    if row['state']!='prepared':
        fail('review_evidence_changed')
    body = row['input']['body']
    version, selected = selected_facts(db, source_id, body)
    v2=bool(row['payload'] and row['payload'].get('schemaVersion')==2)
    approved_facts=[fact for fact,decision,_ in selected if decision['decision']=='approved']
    revisions=fact_revisions.exact_revisions(db,approved_facts) if v2 else {}
    if v2:
        try: fact_revisions.assert_all_current(db,list(revisions.values()))
        except ValueError: fail('review_revision_predecessor_changed')
    if row['payload']:
        required = {'schemaVersion': 1, 'contract': 'platform.approved-delivery.v1', 'payloadSha256': row['payload_sha256'],
                    'idempotencyKey': request_id, 'approvingUserId': actor, 'destination': 'rockdb', 'applicationKey': 'climbing-ingest'}
        if not authorization or any(authorization.get(key) != value for key, value in required.items()):
            fail('approval_authorization_mismatch', 403)
        db.execute('''INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id,workflow_id,state)
            VALUES(%s,%s,%s,%s,%s,%s,'reviewed')''', (request_id, version['id'], Jsonb(row['payload']), row['payload_sha256'], authorization['id'], f'deliver:{request_id}:0'))

    for fact, decision, prior_id in selected:
        if row['input']['preconditions'][str(fact['id'])] != prior_id:
            fail('review_decision_changed')
        value = decision.get('value') if decision['decision'] == 'corrected' else fact['value']
        if v2 and decision['decision']=='approved' and fact['removed']:
            value=None
        if decision['decision'] == 'corrected' and 'value' not in decision:
            fail('correction_value_required', 400)
        record_decision(db, request_id, actor, fact, decision['decision'], value, decision.get('note', ''), source_id)
        prompt = body.get('feedback', {}).get('prompt', '') or decision.get('note', '')
        if decision['decision'] == 'corrected':
            prompt = f"Requested correction of {fact['subject_name']} {fact['field']} to {value}. {prompt}"
        if decision['decision'] != 'approved' and prompt:
            record_feedback(db, version, actor, request_id, fact, prompt)
    db.execute("UPDATE decision_requests SET state='committed',authorization_id=%s WHERE id=%s",
               (authorization['id'] if authorization else None, request_id))
    if v2 and revisions:
        fact_revisions.refresh_successors(db,[str(revision['observation_id']) for revision in revisions.values()])
    # An approval creates no work, and planning a large source takes many seconds
    # while holding its lock. Rejections and corrections do create work.
    if len(approved_facts)!=len(selected):
        schedule_next(db, version['id'])
    from .climb_assembly import request as request_assembly
    subjects=[str(r['source_subject_id']) for r in db.execute('''SELECT DISTINCT source_subject_id
        FROM source_entity_bindings WHERE entity_key=ANY(%s)''',([f['subject_key'] for f,_,_ in selected],))]
    request_assembly(db, version['id'],subjects=subjects)
    audit(db, actor, 'facts.decided', source_id, {'requestId': request_id, 'count': len(selected), 'payloadSha256': row['payload_sha256']})
    return decision_receipt(db, request_id)


def decision_receipt(db, request_id):
    return {'decisionIds': [str(row['id']) for row in db.execute('SELECT id FROM decisions WHERE request_id=%s ORDER BY id', (request_id,)).fetchall()],
            'deliveryIds': [str(row['id']) for row in db.execute('SELECT id FROM deliveries WHERE id=%s', (request_id,)).fetchall()]}


def proof(db, body):
    row = db.execute('''SELECT * FROM deliveries WHERE id=%s AND payload_sha256=%s AND authorization_id=%s''',
                     (body['idempotencyKey'], body['payloadSha256'], body['authorizationId'])).fetchone()
    schema_version = row['payload'].get('schemaVersion', 1) if row else 1
    revised = schema_version in (2,3)
    machine = schema_version == 3
    fingerprint=fact_revisions.wire_digest if revised else digest
    if not row or row['state'] == 'revoked' or fingerprint(row['payload']) != row['payload_sha256']:
        fail('approval_seal_unavailable')
    if body.get('schemaVersion') not in (None,schema_version) or body.get('contract') not in (
            None,f'rockingest.approval-seal.request.v{schema_version}'):
        fail('approval_seal_version_mismatch',400)
    payload = row['payload']
    version = db.execute('SELECT * FROM versions WHERE id=%s', (payload['sourceDocumentId'],)).fetchone()
    if not version or version['sha256'] != payload['sourceSha256']:
        fail('approval_seal_invalid')
    if db.execute('SELECT 1 FROM sources WHERE id=%s AND retired_at IS NOT NULL', (version['source_id'],)).fetchone():
        fail('approval_source_retired')
    actor = payload['submittedByPrincipalId' if machine else 'submittedByUserId']
    system = revised and bool(payload['facts']) and all(fact['approval']['kind'] == 'system_derivation' for fact in payload['facts'])
    if machine and not system:
        fail('approval_seal_invalid')
    if system:
        # Historical v2 system decisions retain their original compatibility actor.
        # Current decisions bind the Platform service grant to the exact payload.
        request = db.execute('SELECT * FROM decision_requests WHERE id=%s', (row['id'],)).fetchone()
        if not request or request['state'] != 'committed' or not isinstance(request['input'].get('system'), str) or \
                request['payload'] != payload or request['payload_sha256'] != row['payload_sha256'] or \
                request['authorization_id'] != row['authorization_id']:
            fail('approval_seal_invalid')
        if machine:
            from . import system_submitter
            if request['input'].get('issuer') != 'PLATFORM' or request['input'].get('principalId') != actor:
                fail('approval_seal_invalid')
            system_submitter.authorize(payload, row['payload_sha256'], row['authorization_id'])
    # One read per table, not three per fact: a climb seal checks every approval
    # it cites, and a batch approval can hold hundreds of facts (Cabo, 2026-11-15:
    # 24 approvals took 9 s of a seal the owner allows 10 s).
    facts = payload['facts']
    decisions = {str(r['id']): r for r in db.execute('SELECT * FROM decisions WHERE id=ANY(%s::uuid[])',
                                                       (sorted({f['approval']['id'] for f in facts}),)).fetchall()}
    revisions = {str(r['id']): r for r in db.execute('SELECT * FROM source_fact_revisions WHERE id=ANY(%s::uuid[])',
                                                       (sorted({f['revisionId'] for f in facts}),)).fetchall()} if revised else {}
    pages = {str(r['id']): r for r in db.execute('SELECT id,version_id FROM pages WHERE id=ANY(%s::uuid[])',
                                                   (sorted({f['citation']['pageId'] for f in facts}),)).fetchall()}
    from .pending_delivery import marked_literal
    for fact in facts:
        approved = decisions.get(str(fact['approval']['id']))
        # Old automatic withdrawal receipts retained the previous candidate's
        # value. The exact immutable revision below still has to prove the null
        # retraction, hash and citation, bound to this same machine request.
        retained_withdrawal = bool(schema_version == 2 and system and approved and fact['operation'] == 'retract' and fact['value'] is None and
                                   approved['request_id'] == row['id'] and approved['note'].startswith('Automatic:'))
        if not approved or approved['decision'] != 'approved' or str(approved['actor_id']) != actor or \
                (machine and (approved['request_id'] != row['id'] or fact['approval']['actorPrincipalId'] != actor)) or \
                approved['fact_sha256'] != fact['factSha256'] or (approved['value'] != fact['value'] and not retained_withdrawal) or \
                approved['evidence_sha256'] != fact['citation']['evidenceSha256']:
            fail('approval_seal_invalid')
        if revised:
            revision=revisions.get(str(fact['revisionId']))
            if not revision or revision['fact_id']!=approved['fact_id'] or revision['sha256']!=fact['factSha256'] or revision['payload']!={
                    key:value for key,value in fact.items() if key not in ('approval','factSha256')}:
                fail('approval_seal_invalid')
        page = pages.get(str(fact['citation']['pageId']))
        if not page or str(page['version_id']) != fact['citation']['sourceDocumentId']:
            fail('approval_seal_invalid')
        if revised and marked_literal(fact):
            from .guide_marked_delivery import check_approval
            check_approval(db,version,fact)
        if revised:
            from .guide_cliff_admission import RECIPE as CLIFF_RECIPE, check_approval as check_cliff_approval
            if fact['derivation']['recipe']==CLIFF_RECIPE:
                check_cliff_approval(db,version,fact)
            from .guide_legend_cliff import RECIPE as LEGEND_CLIFF_RECIPE,check_approval as check_legend_cliff
            if fact['derivation']['recipe']==LEGEND_CLIFF_RECIPE:
                check_legend_cliff(db,version,fact)
    ids = {payload['sourceDocumentId'], *[fact['citation']['sourceDocumentId'] for fact in payload['facts']]}
    if revised:
        ids.update(fact['sourceVersionId'] for fact in payload['facts'])
        ids.update(fact['approval']['documentId'] for fact in payload['facts'])
    sources = db.execute('SELECT id,sha256 FROM versions WHERE id=ANY(%s::uuid[]) ORDER BY id', (list(ids),)).fetchall()
    if len(sources) != len(ids):
        fail('approval_seal_invalid')
    now = datetime.now(timezone.utc)
    unsigned = {'schemaVersion': schema_version, 'contract': f'rockingest.approval-seal.v{schema_version}',
                'idempotencyKey': body['idempotencyKey'], 'payloadSha256': row['payload_sha256'],
                'authorizationId': body['authorizationId'], 'sourceDocumentId': str(version['id']),
                'sourceSha256': version['sha256'], ('approvingPrincipalId' if machine else 'approvingUserId'): actor,
                'factCount': len(payload['facts']), 'sources': [{'sourceDocumentId': str(item['id']), 'sha256': item['sha256']} for item in sources],
                'generatedAt': now.isoformat(), 'expiresAt': (now + timedelta(seconds=120)).isoformat()}
    return {**unsigned, 'evidenceSha256': fingerprint(unsigned)}
