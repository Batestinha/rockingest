"""Repair a known failed application contract before buying semantic review."""
from . import blobs,knowledge as k
import json
from .db import audit,canonical

POLICY='native-repair-before-invalid-candidate-review-v1'
INSTRUCTIONS='''The current candidate fails the supplied application validation findings.
Propose a source-grounded patch that satisfies those findings and the other open
findings. Preserve supported records, literal source readings and their qualifiers.
Do not treat an invalid field as a reason to drop supported information. No
candidate is accepted here: independent semantic review still follows your patch.'''


def eligible(unit):
    data=unit['input']
    # Explicit re-ingestion instructions are still subject to the application
    # contract. Buying a review of a known-invalid graph only queues the same
    # correction behind another whole source rotation. Preserve that request
    # through correction and independently review the resulting candidate.
    # Scoped native plans keep their ordered evidence/inspection steps.
    return (unit['kind']=='review_interpretation' and not data.get('scope')
        and not data.get('repairPlan'))


def start(db,row,packet,graph,issues,previous):
    from .interpretation import save_findings,queue_repair
    save_findings(db,row,row['revision_id'],issues,'structural')
    db.execute('UPDATE interpretation_units SET evidence_blob=%s,completed_at=NULL WHERE id=%s',
               (blobs.put(canonical(packet)),row['id']))
    # A paid native patch which still fails its own validation has not repaired
    # that contract. Charge it once so omitting a redundant reviewer cannot
    # create an endless correction loop with no diagnosis or strategy change.
    native=db.execute('''SELECT r.validation,p.graph_blob AS parent_graph,u.kind,u.input FROM interpretation_revisions r
        LEFT JOIN interpretation_revisions p ON p.id=r.parent_id
        JOIN units u ON u.id=r.work_id WHERE r.id=%s''',(row['revision_id'],)).fetchone()
    key=lambda f:(f['target'],f['property'],f['code'])
    failed_patch=(native and native['input'].get('responseKind',native['kind'])=='repair_interpretation'
        and bool({key(f) for f in native['validation']}&{key(f) for f in issues}))
    mechanical_progress=(failed_patch and native['parent_graph'] and bool(
        {key(f) for f in k.validate(json.loads(blobs.read(native['parent_graph'])),packet)}
        -{key(f) for f in issues}))
    charged=db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
        AND action='interpretation.mechanical_review_preflight'
        AND details->>'revisionId'=%s AND details->>'chargedFailedPatch'='true' LIMIT 1''',
        (row['id'],str(row['revision_id']))).fetchone()
    if mechanical_progress:
        row={**row,'stagnant_rounds':0}
        db.execute('UPDATE interpretation_units SET stagnant_rounds=0 WHERE id=%s',(row['id'],))
    elif failed_patch and not charged:
        row={**row,'stagnant_rounds':row['stagnant_rounds']+1}
        db.execute('UPDATE interpretation_units SET stagnant_rounds=%s WHERE id=%s',
                   (row['stagnant_rounds'],row['id']))
    instructions=INSTRUCTIONS
    if previous['input'].get('instructions'):instructions+='\n'+previous['input']['instructions']
    requested=previous['input'].get('reviewInstructions') or previous['input'].get('instructions')
    work_id=queue_repair(db,row,packet,graph,cycle=POLICY+':'+str(row['revision_id']),
        instructions=instructions,lane=previous['input'].get('lane','recovery'),
        **({'reviewInstructions':requested} if requested else {}),
        handoffFrom=str(previous['id']),mechanicalPreflightPolicy=POLICY)
    from .interpretation_publish import reconcile
    reconcile(db,row,force=True)
    audit(db,None,'interpretation.mechanical_review_preflight',row['id'],{
        'policy':POLICY,'revisionId':str(row['revision_id']),
        'previousWorkId':str(previous['id']),'workId':str(work_id),
        'targets':sorted({f['target'] for f in issues}),
        'mechanicalProgress':bool(mechanical_progress),
        'chargedFailedPatch':bool(failed_patch and not mechanical_progress and not charged),
        'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
    return work_id
