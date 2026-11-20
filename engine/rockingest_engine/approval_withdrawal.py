"""Approvals that brought back a reading a person had sent back, and their withdrawal (2026-11-20).

A person's rejection or correction answers a statement, whichever revision of it they saw. Until
auto_publish.sent_back, an automatic approval could still approve an earlier revision of that statement
once its own approval lapsed with a retired reviewer: on Cabo da Roca, protection readings a person
rejected on 11-13 ("preserve the separate column meanings") were approved again twice on 11-15 and once
in automatic mode (2026-11-20 17:45:58). The owner already held those values; what was wrong is that a
value a person rejected counted as approved again.

The census reads every source. A withdrawal touches only automatic (system) approvals: a person's own
approval after a rejection is that person's decision and is listed, never withdrawn. A withdrawn approval
is history (retired_reviewers.lapsed); the decision, its request and its delivery stay exactly as they
were, the withdrawal is audited, and the climbs depending on the statement are woken: they wait for the
corrected reading, saying so (climb_proposals.CORRECTION_PENDING).
"""
import json

from psycopg.types.json import Jsonb

from .db import audit
from .retired_reviewers import lapsed

WITHDRAWN = 'approval.withdrawn'

# A person's answer, then a current approval of the same statement made after it: at that revision or an earlier one,
# or restating the value the person answered (auto_publish.sent_back asks the same).
CENSUS = f'''WITH answers AS MATERIALIZED (
        SELECT answered.observation_id,answered.revision,answered.payload->'value' value,answer.decision answer,
            answer.created_at answered_at,answer.id answer_id
        FROM decisions answer JOIN decision_requests asked ON asked.id=answer.request_id AND NOT (asked.input ? 'system')
        JOIN source_fact_revisions answered ON answered.fact_id=answer.fact_id AND answered.sha256=answer.fact_sha256
        WHERE answer.decision IN ('rejected','corrected'))
    SELECT DISTINCT ON (d.id) d.id decision_id,d.fact_id,d.created_at approved_at,q.id request_id,q.input ? 'system' automatic,
        coalesce(q.input->>'system','') reason,f.version_id,v.source_id,s.display_name source,f.field,f.subject_key,
        left(r.payload->>'value',200) value,r.revision,r.observation_id,(r.payload->>'sourceSubjectId') subject_id,
        a.answer,a.answered_at,a.answer_id,a.revision answered_revision,(a.value=r.payload->'value') same_value,
        coalesce(sent.state,'') delivery_state,
        EXISTS(SELECT 1 FROM withdrawn_approvals w WHERE w.decision_id=d.id) withdrawn
    FROM answers a JOIN source_fact_revisions r ON r.observation_id=a.observation_id
        AND (r.revision<=a.revision OR r.payload->'value'=a.value)
    JOIN decisions d ON d.fact_id=r.fact_id AND d.fact_sha256=r.sha256 AND d.decision='approved' AND d.created_at>a.answered_at
    JOIN decision_requests q ON q.id=d.request_id
    JOIN facts f ON f.id=d.fact_id JOIN versions v ON v.id=f.version_id JOIN sources s ON s.id=v.source_id
    LEFT JOIN deliveries sent ON sent.id=q.id
    WHERE (NOT {lapsed('d')} OR EXISTS(SELECT 1 FROM withdrawn_approvals w WHERE w.decision_id=d.id))
    ORDER BY d.id,a.answered_at DESC'''


def census(db):
    """Read-only, every source: current approvals made after a person rejected or corrected the same statement."""
    rows = db.execute(CENSUS).fetchall()
    by_source = {}
    for row in rows:
        entry = by_source.setdefault(str(row['source_id']), {'source': row['source'], 'automatic': 0, 'human': 0,
                                                             'sameValue': 0, 'withdrawn': 0})
        entry['automatic' if row['automatic'] else 'human'] += 1
        entry['sameValue'] += bool(row['same_value'])
        entry['withdrawn'] += bool(row['withdrawn'])
    return rows, by_source


def withdraw(db, reason, request_id, *, apply=False):
    """Withdraw the automatic approvals the census finds; read-only unless apply. A person's approval is kept."""
    if not reason.strip() or not request_id.strip():
        raise ValueError('approval_withdrawal_incomplete')
    rows, by_source = census(db)
    chosen = [r for r in rows if r['automatic'] and not r['withdrawn']]
    result = {'requestId': request_id, 'reason': reason, 'applied': apply, 'bySource': by_source,
              'withdrawing': [{'decisionId': str(r['decision_id']), 'factId': str(r['fact_id']), 'source': r['source'],
                               'field': r['field'], 'value': r['value'], 'approvedAt': r['approved_at'].isoformat(),
                               'approvalReason': r['reason'], 'answer': r['answer'], 'answeredAt': r['answered_at'].isoformat(),
                               'sameValue': r['same_value']} for r in chosen],
              'keptHumanApprovals': sum(1 for r in rows if not r['automatic'])}
    if not apply or not chosen:
        return result
    from .climb_assembly import request as wake
    woken = {}
    for row in chosen:
        db.execute('''INSERT INTO withdrawn_approvals(decision_id,reason,evidence,request_id) VALUES(%s,%s,%s,%s)
            ON CONFLICT DO NOTHING''', (row['decision_id'], reason, Jsonb({
                'answerDecisionId': str(row['answer_id']), 'answer': row['answer'], 'answeredAt': row['answered_at'].isoformat(),
                'answeredRevision': row['answered_revision'], 'approvedRevision': row['revision'],
                'approvalRequestId': str(row['request_id']), 'sameValue': row['same_value']}), request_id))
        woken.setdefault(str(row['version_id']), set()).add(row['subject_id'])
    for version_id, subjects in woken.items():
        wake(db, version_id, subjects=sorted(s for s in subjects if s))
    audit(db, None, WITHDRAWN, None, {**{k: v for k, v in result.items() if k != 'bySource'}, 'humanApprovalCreated': False})
    return result


def main():
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=withdraw.__doc__)
    parser.add_argument('--census', action='store_true', help='only list what the census finds, per source')
    parser.add_argument('--reason', default='')
    parser.add_argument('--request-id', default='')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with connect() as db:
        if args.census:
            rows, by_source = census(db)
            print(json.dumps({'rows': len(rows), 'bySource': by_source,
                              'facts': [{k: str(v) if v is not None and not isinstance(v, (bool, int)) else v
                                         for k, v in r.items()} for r in rows]}, indent=2, ensure_ascii=False))
            return
        print(json.dumps(withdraw(db, args.reason, args.request_id, apply=args.apply), indent=2, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
