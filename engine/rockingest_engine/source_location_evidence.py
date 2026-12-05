"""Reject stale producer hints whose evidence IDs name unrelated Raw Facts.

Owner references and withdrawals are not rebuilt here. The ordinary assembler
selects exact source statements; this early seal check also catches pending
envelopes queued by the legacy overbroad source-location adapter.
"""
from uuid import UUID

FIELDS = frozenset(('location_description','whereabouts','source_whereabouts',
                    'subject_relation','spatial_observation','name','source_name'))


def hints(payload):
    for record in payload.get('records',()):
        if 'referenceRevision' in record:
            continue
        fields=record.get('fields',{})
        for kind in ('climb','rock'):
            if hint:=(fields.get(kind) or {}).get('locationHint'):
                yield record,hint


def evidence_ids(payload):
    ids=set()
    for record,hint in hints(payload):
        evidence=hint.get('evidenceIds')
        if (not isinstance(evidence,list) or not evidence or
                any(not isinstance(value,str) for value in evidence) or len(set(evidence))!=len(evidence) or
                not set(evidence)<=set(record.get('evidenceIds',()))):
            raise ValueError('location_hint_evidence_binding')
        try:
            ids.update(str(UUID(value)) for value in evidence)
        except (TypeError,ValueError) as error:
            raise ValueError('location_hint_evidence_binding') from error
    return ids


def check(db, row):
    ids=evidence_ids(row['payload'])
    if not ids:
        return True
    if len(ids)>4096:
        return False
    facts=db.execute("""SELECT r.id,r.payload->>'field' AS field,r.payload->>'operation' AS operation
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        WHERE r.id=ANY(%s::uuid[]) AND f.version_id=%s
          AND r.payload->>'sourceVersionId'=%s""",(sorted(ids),row['version_id'],str(row['version_id']))).fetchall()
    return (len(facts)==len(ids) and {str(r['id']) for r in facts}==ids and
            all(r['operation']=='upsert' and r['field'] in FIELDS for r in facts))
