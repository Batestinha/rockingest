"""Share one reread for identical objections in one human review request."""
from .db import stable_id


def batches(db, version_id, feedbacks):
    """Only unbound feedback with the same original request and reading set joins.

    The deterministic feedback identifier proves its decision-request origin;
    timestamps and matching prose alone do not. Standalone feedback stays separate.
    Existing bindings and running calls are handled by the scheduler unchanged.
    Publications are authoritative; otherwise a derived fact's immutable native
    producer identifies its reading. Page overlap is only a legacy fallback.
    """
    if not feedbacks:
        return []
    fact_ids = sorted({str(target) for feedback in feedbacks for target in feedback['targets']})
    origins = {}
    for decision in db.execute('''SELECT d.request_id,d.fact_id,d.actor_id FROM decisions d
        JOIN decision_requests r ON r.id=d.request_id AND r.state='committed' AND r.actor_id=d.actor_id
        WHERE d.fact_id=ANY(%s::uuid[]) AND d.decision IN ('rejected','corrected')
          AND r.source_id=(SELECT source_id FROM versions WHERE id=%s)''', (fact_ids, version_id)).fetchall():
        identifier = stable_id(str(decision['request_id']), str(decision['fact_id']), 'feedback')
        origins[identifier] = (str(decision['request_id']), str(decision['fact_id']), str(decision['actor_id']))

    grouped = {}
    for feedback in feedbacks:
        affected = db.execute('''SELECT DISTINCT i.* FROM interpretation_units i JOIN facts f ON f.version_id=i.version_id
            LEFT JOIN interpretation_publications p ON p.fact_id=f.id
            LEFT JOIN units producer ON producer.id=f.unit_id AND producer.version_id=f.version_id
            LEFT JOIN interpretation_units origin ON origin.version_id=f.version_id
                AND origin.id::text=producer.input->>'interpretationId'
            WHERE i.version_id=%s AND f.id=ANY(%s::uuid[])
              AND (p.interpretation_id=i.id OR p.fact_id IS NULL AND
                (origin.id=i.id OR origin.id IS NULL AND i.page_ids ? f.page_id::text))
            ORDER BY i.id''', (version_id, feedback['targets'])).fetchall()
        if not affected:
            continue
        origin = origins.get(str(feedback['id']))
        verified = (origin and feedback['targets'] == [origin[1]]
                    and str(feedback['actor_id']) == origin[2])
        owner = ('request', origin[0]) if verified else ('feedback', str(feedback['id']))
        key = (owner, str(feedback['actor_id']), feedback['prompt'], tuple(str(row['id']) for row in affected))
        group = grouped.setdefault(key, {'feedbacks': [], 'affected': affected})
        group['feedbacks'].append(feedback)
    return list(grouped.values())
