"""Reviewers whose review authority ended: their approvals become history.

Platform verifies a delivered human approval against the approver's current
review permission (``fresh: true``). A temporary machine-path cohort account
acting as reviewer loses it when its cohort retires, and every climb citing its
approvals is then refused (Cabo da Roca, 2026-11-15: 21,091 of 24,108 approved
facts were approved only by six cohorts retired on 11-13).

An operator registers such a reviewer with the evidence of its retirement. Its
approvals are then not current approvals: a climb waits instead of citing one,
and a fact whose only decisions are such approvals is again a candidate for the
source's own automatic review, which approves it as a system derivation only if
it passes the automatic checks (user decision 2026-11-15). The original human
decisions, requests and deliveries are retained unchanged; no human approval is
created, and rejections and corrections keep their effect.
"""
import json

from psycopg.types.json import Jsonb

from .db import audit, connect


def lapsed(decision='d'):
    """SQL: this approval is history, not a current approval: it came from a person whose review authority ended,
    or it was withdrawn because it brought back a reading a person had rejected (approval_withdrawal)."""
    return (f"({decision}.decision='approved' AND (EXISTS(SELECT 1 FROM retired_reviewers rr "
            f"JOIN decision_requests lapsed_request ON lapsed_request.id={decision}.request_id "
            f"WHERE rr.user_id={decision}.actor_id AND NOT (lapsed_request.input ? 'system')) "
            f"OR EXISTS(SELECT 1 FROM withdrawn_approvals withdrawn WHERE withdrawn.decision_id={decision}.id)))")


# The same, for a query that names the retired reviewers and the people's requests once (lapsed_sets): the EXISTS
# join above re-read each decision's request input per row, 1.4 GB a call on Cabo da Roca (ingestion speed,
# 2026-11-20). Identical: retired user ids and request ids are never NULL, and coalesce keeps a NULL actor not lapsed.
LAPSED_SETS = '''lapsed_retired AS MATERIALIZED (SELECT user_id FROM retired_reviewers),
        lapsed_human AS MATERIALIZED (SELECT id FROM decision_requests WHERE NOT (input ? 'system')),
        lapsed_withdrawn AS MATERIALIZED (SELECT decision_id FROM withdrawn_approvals)'''


def lapsed_local(decision='d'):
    """SQL: lapsed(decision), for a query WITH LAPSED_SETS."""
    return (f"({decision}.decision='approved' AND ((coalesce({decision}.actor_id IN (SELECT user_id FROM lapsed_retired),false) "
            f"AND coalesce({decision}.request_id IN (SELECT id FROM lapsed_human),false)) "
            f"OR {decision}.id IN (SELECT decision_id FROM lapsed_withdrawn)))")


def change(db, users, reason, evidence, request_id, *, apply=False):
    """Register retired reviewers; read-only unless apply."""
    users = sorted({str(u) for u in users})
    if not users or not reason.strip() or not request_id.strip():
        raise ValueError('retired_reviewer_request_incomplete')
    affected = db.execute('''SELECT f.version_id,count(*) facts FROM decisions d JOIN decision_requests q ON q.id=d.request_id
        JOIN facts f ON f.id=d.fact_id WHERE d.actor_id=ANY(%s::uuid[]) AND d.decision='approved' AND NOT (q.input ? 'system')
        AND NOT f.superseded AND NOT f.removed GROUP BY f.version_id''', (users,)).fetchall()
    existing = {str(r['user_id']) for r in db.execute('SELECT user_id FROM retired_reviewers WHERE user_id=ANY(%s::uuid[])',
                                                       (users,)).fetchall()}
    result = {'requestId': request_id, 'users': users, 'alreadyRegistered': sorted(existing), 'reason': reason,
              'affected': [{'versionId': str(r['version_id']), 'facts': r['facts']} for r in affected], 'applied': apply}
    if apply:
        for user in users:
            db.execute('''INSERT INTO retired_reviewers(user_id,reason,evidence,request_id) VALUES(%s,%s,%s,%s)
                ON CONFLICT(user_id) DO NOTHING''', (user, reason, Jsonb(evidence), request_id))
        versions = [r['version_id'] for r in affected]
        # Climbs citing these approvals assemble again; the source's automatic review runs on its next pass.
        db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=ANY(%s::uuid[])
            AND state NOT IN ('imported','withdrawn','superseded')''', (versions,))
        audit(db, None, 'reviewers.retired', None, {**result, 'humanApprovalCreated': False})
    return result


def main():
    import argparse
    from uuid import UUID
    parser = argparse.ArgumentParser(description=change.__doc__)
    parser.add_argument('--user', action='append', required=True, type=UUID)
    parser.add_argument('--reason', required=True)
    parser.add_argument('--evidence', required=True, help='JSON object describing the retirement')
    parser.add_argument('--request', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with connect() as db:
        print(json.dumps(change(db, args.user, args.reason, json.loads(args.evidence), args.request, apply=args.apply), default=str))


if __name__ == '__main__':
    main()
