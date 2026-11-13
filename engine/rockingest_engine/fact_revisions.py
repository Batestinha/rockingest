"""Immutable outgoing revisions, materialized before the human review surface.

Source identity and candidate identity are distinct. Only approved predecessors
form the delivery sequence; rejected/unreviewed native drafts do not create gaps
that would require delivery of an unapproved revision.
"""
from __future__ import annotations

import hashlib

import rfc8785
from psycopg.types.json import Jsonb

from .db import stable_id, digest

RECIPE = 'reviewed-source-revisions-v1'
REPLACED_SYSTEM_CHAIN = 'system_revision_chain_replaced'


def wire_digest(value):
    return hashlib.sha256(rfc8785.dumps(value)).hexdigest()


def bind_subject(db, source_id, entity, existing_source_id=None):
    binding = db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (entity['key'],)).fetchone()
    if binding:
        if existing_source_id and str(binding['source_subject_id']) != existing_source_id:
            raise ValueError('source_subject_binding_changed')
        return str(binding['source_subject_id'])
    if existing_source_id:
        found = db.execute('SELECT id FROM source_subject_identities WHERE id=%s AND source_id=%s',
                           (existing_source_id, source_id)).fetchone()
        if not found:
            raise ValueError('unknown_source_subject_identity')
        identifier = existing_source_id
    else:
        identifier = stable_id(source_id, 'source-subject', entity['key'])
        db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                   (identifier, source_id))
    db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s) ON CONFLICT DO NOTHING',
               (entity['key'], identifier))
    return identifier


def observation_id(db, source_id, subject_id, origin_key, existing_id=None):
    if existing_id:
        found = db.execute('SELECT * FROM source_observation_identities WHERE id=%s AND source_id=%s',
                           (existing_id, source_id)).fetchone()
        if not found or str(found['source_subject_id']) != subject_id:
            raise ValueError('source_observation_identity_mismatch')
        return existing_id
    identifier = stable_id(source_id, subject_id, 'observation', origin_key)
    db.execute('''INSERT INTO source_observation_identities(id,source_id,source_subject_id,origin_key)
        VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (identifier, source_id, subject_id, origin_key))
    return identifier


def latest_approved(db, identifier):
    return db.execute('''SELECT r.* FROM source_fact_revisions r WHERE r.observation_id=%s
        AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=r.fact_id AND d.fact_sha256=r.sha256
                   AND d.decision='approved' AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=d.request_id
                     AND old.state='revoked' AND old.error_code=%s))
        ORDER BY r.revision DESC,r.created_at DESC LIMIT 1''',
                      (identifier, REPLACED_SYSTEM_CHAIN)).fetchone()


def chain_system_facts(db, facts):
    """Seal only the selected final readings, following approved history.

    A maintenance pass can restate a fact and then withdraw it, or change a new
    position's subject kind before delivering it. Those intermediate drafts are
    not approvals. Chain the final facts here, when the exact outgoing set is
    known, without changing their values, citations or earlier revisions.
    """
    revisions = exact_revisions(db, facts)
    observations = sorted({str(r['observation_id']) for r in revisions.values()})
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('source-observation:'||o,0)) FROM unnest(%s::text[]) o", (observations,))
    current = {str(f['id']): f for f in db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id FOR UPDATE',
                                                ([str(f['id']) for f in facts],)).fetchall()}
    unchanged = ('version_id', 'subject_key', 'subject_kind', 'field', 'value', 'citation', 'evidence_sha256',
                 'uncertain', 'verification_note', 'recipe', 'removed', 'superseded')
    if any(str(f['id']) not in current or any(f[k] != current[str(f['id'])][k] for k in unchanged) for f in facts):
        raise ValueError('system_delivery_fact_changed')
    facts = [current[str(f['id'])] for f in facts]
    revisions = exact_revisions(db, facts)
    heads = {key: latest_approved(db, key) for key in observations}
    result = {}
    for fact in sorted(facts, key=lambda f: (str(revisions[str(f['id'])]['observation_id']),
                                            revisions[str(f['id'])]['revision'], str(f['id']))):
        revision = revisions[str(fact['id'])]
        key = str(revision['observation_id'])
        head = heads[key]
        approved = db.execute('''SELECT 1 FROM decisions d WHERE d.fact_id=%s AND d.fact_sha256=%s
            AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=d.request_id
                AND old.state='revoked' AND old.error_code=%s) LIMIT 1''',
            (fact['id'], revision['sha256'], REPLACED_SYSTEM_CHAIN)).fetchone()
        if approved:
            # An existing decision is immutable; replaying it does not move the head backwards.
            result[str(fact['id'])] = fact
            continue
        previous = str(head['id']) if head else None
        number = head['revision'] + 1 if head else 1
        if revision['payload']['previousRevisionId'] != previous or revision['revision'] != number:
            payload = {**revision['payload'], 'previousRevisionId': previous, 'revision': number,
                       'revisionId': stable_id(str(revision['id']), 'approved-system-chain-v1', previous)}
            sha = wire_digest(payload)
            db.execute('''INSERT INTO source_fact_revisions(id,fact_id,observation_id,revision,previous_revision_id,payload,sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                (payload['revisionId'], fact['id'], key, number, previous, Jsonb(payload), sha))
            current = db.execute('''UPDATE facts SET delivery_revision_id=%s,fact_sha256=%s
                WHERE id=%s AND delivery_revision_id=%s AND fact_sha256=%s RETURNING *''',
                (payload['revisionId'], sha, fact['id'], revision['id'], revision['sha256'])).fetchone()
            if current is None:
                raise ValueError('system_delivery_fact_changed')
            fact = current
            revision = exact_revision(db, fact)
        result[str(fact['id'])] = fact
        heads[key] = revision
    return [result[str(fact['id'])] for fact in facts]


def materialize(db, fact, *, subject_id, observation, visibility='MEMBERS', source_key=None, successor=False, reason=None):
    """Publish an exact hash for the reviewer; never rewrite a human decision.

    A successor is a new revision after an approved one. The earlier decision and
    revision stay as they are, and the automatic delivery records its own decision.
    """
    protected = db.execute('''SELECT 1 FROM decisions WHERE fact_id=%s
        UNION ALL SELECT 1 FROM facts WHERE id=%s AND inherited_decision_id IS NOT NULL
        UNION ALL SELECT 1 FROM decision_requests r WHERE r.state='prepared'
            AND r.input->'body'->>'runId'=%s AND EXISTS(
                SELECT 1 FROM jsonb_array_elements(r.input->'body'->'decisions') d
                WHERE d->>'factSha256'=%s) LIMIT 1''',
                           (fact['id'], fact['id'], str(fact['version_id']), fact['fact_sha256'])).fetchone()
    if protected and not successor:
        return None
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('source-observation:'+observation,))
    predecessor = latest_approved(db, observation)
    if successor:
        # Several facts can state one observation (two readings of the same printed name). A pass that withdraws or
        # restates more than one of them must chain each revision on the one it made a moment ago, not on the last
        # approved one again: the deliveries' approvals are recorded only after the pass, and two revisions with one
        # number fork the owner's ledger (Penoita, 2026-11-10: 155 forked chains, its repair stuck on
        # fact_revision_conflict). Revisions this transaction made are what its deliveries will carry, in order.
        pending = db.execute('''SELECT r.* FROM source_fact_revisions r WHERE r.observation_id=%s AND r.created_at=now()
            AND r.revision>%s ORDER BY r.revision DESC LIMIT 1''', (observation, predecessor['revision'] if predecessor else 0)).fetchone()
        if pending:
            predecessor = pending
    prior_field = db.execute('SELECT payload->>\'field\' AS field FROM source_fact_revisions WHERE observation_id=%s LIMIT 1',
                            (observation,)).fetchone()
    if prior_field and prior_field['field'] != fact['field']:
        raise ValueError('source_observation_field_changed')
    number = predecessor['revision'] + 1 if predecessor else 1
    previous_id = str(predecessor['id']) if predecessor else None
    value = None if fact['removed'] else fact['value']
    unsigned = {
        'sourceSubjectId': subject_id, 'subjectKind': fact['subject_kind'], 'observationId': observation,
        # A reason tells apart two revisions that differ other than in value, such as a subject's kind.
        'revisionId': stable_id(observation, previous_id, str(fact['id']), visibility, digest(value), *([reason] if reason else [])),
        'revision': number, 'previousRevisionId': previous_id,
        'sourceVersionId': str(fact['version_id']), 'operation': 'retract' if fact['removed'] else 'upsert',
        'field': fact['field'], 'value': value,
        'retractionReason': (fact['verification_note'] or 'No longer stated in the complete comparable source version.') if fact['removed'] else None,
        'visibility': visibility, 'uncertain': fact['uncertain'], 'verificationNote': fact['verification_note'],
        'derivation': {'origin': 'SOURCE', 'recipe': fact['recipe'] + '/' + RECIPE,
                       'inputs': [], 'scannerDerived': False},
        'citation': fact['citation'],
    }
    fingerprint = wire_digest(unsigned)
    db.execute('''INSERT INTO source_fact_revisions(id,fact_id,observation_id,revision,previous_revision_id,payload,sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
               (unsigned['revisionId'], fact['id'], observation, number, previous_id, Jsonb(unsigned), fingerprint))
    db.execute('UPDATE facts SET delivery_revision_id=%s,fact_sha256=%s WHERE id=%s',
               (unsigned['revisionId'], fingerprint, fact['id']))
    return unsigned


def refresh_successors(db, observations):
    """Invalidate competing preparations, then rebase unapproved drafts automatically.

    The old prepared payload and immutable revision remain in the audit trail.
    A reviewer must see the new exact hash before making a new decision.
    Takes one observation or a list of them.
    """
    observations = [str(item) for item in observations] if isinstance(observations, (list, set, tuple)) else [str(observations)]
    db.execute('''UPDATE decision_requests SET state='stale' WHERE state='prepared'
        AND payload->>'schemaVersion'='2' AND EXISTS(
          SELECT 1 FROM jsonb_array_elements(payload->'facts') f WHERE f->>'observationId'=ANY(%s::text[]))''', (observations,))
    rows=db.execute('''SELECT f.*,o.id AS observation_key,o.source_subject_id,s.fact_visibility FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN source_observation_identities o ON o.id=r.observation_id
        JOIN sources s ON s.id=o.source_id WHERE o.id=ANY(%s::uuid[]) AND NOT f.superseded
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)''',(observations,)).fetchall()
    for fact in rows:
        materialize(db,fact,subject_id=str(fact['source_subject_id']),observation=str(fact['observation_key']),visibility=fact['fact_visibility'])


def exact_revision(db, fact):
    if not fact.get('delivery_revision_id'):
        return None
    row = db.execute('SELECT * FROM source_fact_revisions WHERE id=%s AND fact_id=%s',
                     (fact['delivery_revision_id'], fact['id'])).fetchone()
    if not row or row['sha256'] != fact['fact_sha256'] or wire_digest(row['payload']) != row['sha256']:
        raise ValueError('review_revision_binding_invalid')
    return row


def exact_revisions(db, facts):
    """exact_revision for many facts in one query, keyed by fact id."""
    rows = {str(row['fact_id']): row for row in db.execute('SELECT * FROM source_fact_revisions WHERE id=ANY(%s::uuid[])',
                                                           ([fact['delivery_revision_id'] for fact in facts],)).fetchall()}
    for fact in facts:
        row = rows.get(str(fact['id']))
        if not row or row['id'] != fact['delivery_revision_id'] or row['sha256'] != fact['fact_sha256'] or wire_digest(row['payload']) != row['sha256']:
            raise ValueError('review_revision_binding_invalid')
    return rows


def assert_all_current(db, revisions):
    """assert_current for many revisions in one query. Locks in a fixed order, so two reviews cannot deadlock."""
    observations = sorted({str(revision['observation_id']) for revision in revisions})
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('source-observation:'||o,0)) FROM unnest(%s::text[]) o", (observations,))
    prior = {str(row['observation_id']): str(row['id']) for row in db.execute('''SELECT DISTINCT ON(r.observation_id) r.observation_id,r.id
        FROM source_fact_revisions r WHERE r.observation_id=ANY(%s::uuid[]) AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=r.fact_id
            AND d.fact_sha256=r.sha256 AND d.decision='approved' AND NOT EXISTS(SELECT 1 FROM deliveries old
                WHERE old.id=d.request_id AND old.state='revoked' AND old.error_code=%s))
        ORDER BY r.observation_id,r.revision DESC,r.created_at DESC''', (observations, REPLACED_SYSTEM_CHAIN)).fetchall()}
    for revision in revisions:
        if prior.get(str(revision['observation_id'])) != revision['payload']['previousRevisionId']:
            raise ValueError('review_revision_predecessor_changed')


def assert_current(db, revision):
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('source-observation:'+str(revision['observation_id']),))
    prior = latest_approved(db, revision['observation_id'])
    if (str(prior['id']) if prior else None) != revision['payload']['previousRevisionId']:
        raise ValueError('review_revision_predecessor_changed')


def source_history(db, version_id):
    """Cited previous-capture identities for the native continuity decision."""
    subjects = db.execute('''SELECT DISTINCT ON (b.source_subject_id) b.source_subject_id,e.kind,e.name,e.source_label,
        e.citation,parent.source_subject_id AS parent_source_subject_id
        FROM source_entity_bindings b JOIN entities e ON e.key=b.entity_key JOIN versions v ON v.id=e.version_id
        JOIN versions current ON current.source_id=v.source_id AND current.id=%s
        LEFT JOIN source_entity_bindings parent ON parent.entity_key=e.parent_key
        WHERE v.number<current.number AND v.complete_at IS NOT NULL
        ORDER BY b.source_subject_id,v.number DESC LIMIT 512''', (version_id,)).fetchall()
    identities = [{'sourceSubjectId': str(s['source_subject_id']), 'kind': s['kind'], 'name': s['name'],
                   'label': s['source_label'], 'parentSourceSubjectId': str(s['parent_source_subject_id']) if s['parent_source_subject_id'] else None,
                   'citation': s['citation']} for s in subjects]
    observations = db.execute('''SELECT DISTINCT ON (r.observation_id) r.observation_id,r.payload FROM source_fact_revisions r
        JOIN source_observation_identities o ON o.id=r.observation_id JOIN facts f ON f.id=r.fact_id
        JOIN versions v ON v.id=f.version_id JOIN versions current ON current.source_id=v.source_id AND current.id=%s
        WHERE v.number<current.number AND v.complete_at IS NOT NULL AND NOT f.superseded
          AND o.source_subject_id=ANY(%s::uuid[])
        ORDER BY r.observation_id,v.number DESC,r.revision DESC LIMIT 2048''',
                              (version_id, [s['source_subject_id'] for s in subjects])).fetchall() if subjects else []
    return {'sourceIdentities': identities,
            'sourceObservations': [{'observationId': str(r['observation_id']),
                **{k: r['payload'][k] for k in ('sourceSubjectId', 'field', 'value', 'citation')}} for r in observations]}
