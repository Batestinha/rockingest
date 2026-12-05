"""Attach only separately measured checker artifacts to the real run evidence."""
import argparse
from pathlib import Path
import sys

import engineering_full_replay as replay
import engineering_gate as gate


def seal(root,plan,trust,case_id,unscored,checks):
    need=replay.require
    need(gate.digest(trust)==plan['independentRosterSha256'],'independent_physical_trust_changed')
    [case]=[v for v in plan['cases'] if v['caseId']==case_id]
    data=replay.load_checked(root,unscored)
    need(data.get('caseId')==case_id and data.get('runnerId')==plan['runnerId'] and
         data.get('independentChecksRequired') is True,'independent_physical_real_run_missing')
    summary=replay.load_checked(root,data['pureObserver'])
    need(summary.get('complete') is True and summary['providerDispatch']==summary['ownerWritesByObserver']==0 and
         set((row['source'],row['edition']) for row in summary['sections'])=={(case['sourceId'],case['editionId'])},
         'independent_physical_pure_observer_not_complete')
    common={k:case[k] for k in ('sourceId','editionId','originalSha256','commit','tree')}
    hashes={k+'Sha256':data[k]['sha256'] for k in ('ledger','owner','receipts')}
    by_scope={s['id']:s for s in trust['sectors']}
    need(set(checks)==set(case['scopes']),'independent_physical_reference_checks_missing')
    for key in case['scopes']:
        check=replay.load_checked(root,checks[key])
        expected={'scope':key,'section':by_scope[key]['section'],**common,
                  'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],
                  'referenceSha256':trust['reference']['sha256'],**hashes}
        need(check.get('bind')==expected,'independent_physical_reference_check_binding_differs')
    measured={k:data[k] for k in ('caseId','runnerId','startedAt','finishedAt','fork','intake','readback','ledger','owner','receipts')}
    measured.update(contract=replay.RESULT,checks=checks)
    return replay.put(root,'physical-scored-case-'+case_id,measured)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('root','plan','trust','unscored','checks'):p.add_argument('--'+arg,type=Path,required=True)
    p.add_argument('--case-id',required=True);a=p.parse_args()
    try:
        root=replay.review.checked_directory(a.root.absolute())
        def load(path):return replay.load_checked(root,replay.descriptor(root,path))
        print(gate.canonical({'caseId':a.case_id,'result':seal(root,load(a.plan),load(a.trust),a.case_id,
              replay.descriptor(root,a.unscored),load(a.checks))}).decode())
        return 0
    except Exception:
        print(gate.canonical({'error':'independent_physical_case_not_sealed'}).decode(),file=sys.stderr)
        return 2


if __name__=='__main__':raise SystemExit(main())
