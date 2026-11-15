"""Audited workflow rollout; no recapture, acceptance, budget or provider edits.

Run inside the qualified engine image. A cohort limits new work admission, not
the completion of paid calls. Omit --apply to inspect the exact transition.
"""
import argparse
import json
from uuid import UUID

from .db import audit,connect
from .climb_work import POLICY,discover


def change(db,source_id,version_id,subjects,request_id,*,apply=False):
    if not request_id.strip():raise ValueError('rollout_request_required')
    cohort=sorted({str(UUID(str(s))) for s in subjects}) if subjects is not None else None
    if cohort==[]:raise ValueError('rollout_cohort_empty')
    version=db.execute('SELECT * FROM versions WHERE id=%s AND source_id=%s AND current',
        (version_id,source_id)).fetchone()
    source=db.execute('SELECT * FROM sources WHERE id=%s AND retired_at IS NULL',(source_id,)).fetchone()
    if not version or not source:raise ValueError('rollout_current_source_required')
    if cohort:
        known={str(r['id']) for r in db.execute('''SELECT id FROM source_subject_identities
            WHERE source_id=%s AND id=ANY(%s::uuid[]) UNION SELECT subject_id FROM climb_work
            WHERE version_id=%s AND subject_id=ANY(%s::uuid[])''',(source_id,cohort,version_id,cohort))}
        if known!=set(cohort):raise ValueError('rollout_unknown_subject')
    before={'policy':source['climb_workflow'],'subjects':
        sorted(str(s) for s in source['climb_rollout_subjects']) if source['climb_rollout_subjects'] is not None else None}
    after={'policy':POLICY,'subjects':cohort}
    result={'requestId':request_id,'sourceId':str(source_id),'versionId':str(version_id),
        'before':before,'after':after,'changed':before!=after,'applied':apply}
    if apply and before!=after:
        db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(version_id,))
        if not db.execute('''UPDATE sources s SET climb_workflow=%s,climb_rollout_subjects=%s
            WHERE s.id=%s AND s.climb_workflow=%s AND s.climb_rollout_subjects IS NOT DISTINCT FROM %s::uuid[]
            AND EXISTS(SELECT 1 FROM versions v WHERE v.id=%s AND v.current) RETURNING s.id''',
            (POLICY,cohort,source_id,before['policy'],before['subjects'],version_id)).fetchone():
            raise ValueError('rollout_source_changed')
        discover(db,version_id)
        # Wake previously deferred jobs when the qualification cohort expands.
        db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now()
            WHERE version_id=%s AND (%s::uuid[] IS NULL OR subject_id=ANY(%s::uuid[]))
            AND state NOT IN ('imported','withdrawn','superseded')''',(version_id,cohort,cohort))
        from .climb_assembly import request
        request(db,version_id)
        audit(db,None,'rocksuite.climb_workflow_changed',source_id,result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True,type=UUID)
    parser.add_argument('--version',required=True,type=UUID)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--subjects',nargs='+',type=UUID)
    group.add_argument('--all',action='store_true')
    parser.add_argument('--request',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    with connect() as db:
        if not args.apply:db.execute('SET TRANSACTION READ ONLY')
        db.execute("SET LOCAL lock_timeout='5s'")
        result=change(db,args.source,args.version,args.subjects,args.request,apply=args.apply)
    print(json.dumps(result))


if __name__=='__main__':main()
