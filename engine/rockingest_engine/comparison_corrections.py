"""A native correction and independent review answer new place comparisons."""
from .db import audit,canonical
from . import blobs

POLICY='named-place-correction-before-independent-review-v1'
INSTRUCTIONS='''Inspect the supplied original source regions and their place-identity comparison.
A comparison is not proof of a duplicate. If the originals establish the same
physical subject, propose its supported existingKey and any source-supported
relationship corrections in the affected dependency cluster. Preserve local IDs,
all original geometry, source-qualified values and unrelated records. Do not
redraw context images or infer identity from equal names alone. Earlier
publication supplies stable reference ordering, not greater source authority. If the sources
establish distinct subjects, retain the candidate unchanged; an empty patch is
valid, and the independent reviewer can mark the comparison not_applicable.
Your patch is a candidate. A separate native review must verify it and dispose
of the source comparison before any affected facts become ready.'''


def targets(packet,graph,issues):
    if not issues:return []
    valid={'entity:'+e['id'] for e in graph['entities']}
    questions={q['target']:q for q in packet.get('identityComparisons',{}).get('questions',[])}
    selected=set()
    for issue in issues:
        target=issue['target'];question=questions.get(target,{})
        candidates=question.get('candidates',[])
        if (target not in valid or issue.get('origin')!='source_identity_comparison'
                or issue['code']!='identity' or not candidates
                or any(c.get('comparisonKind')!='named_place' for c in candidates)):
            return []
        selected.add(target)
    return sorted(selected)


def eligible(unit,packet,graph,issues):
    from .identity_comparisons import POLICY as COMPARISON_POLICY
    data=unit['input']
    return (unit['kind']=='review_interpretation' and data.get('cycle')==COMPARISON_POLICY
        and not data.get('scope') and not data.get('repairPlan')
        and all(t.startswith(('entity:','coverage:')) for t in data.get('targets',[]))
        and bool(targets(packet,graph,issues)))


def start(db,row,packet,graph,*,prepared=None,previous=None):
    from .interpretation import findings,work
    issues=findings(db,row['id']);selected=targets(prepared or packet,graph,issues)
    if not selected:return None
    if prepared is None:
        from .source_retrieval import from_source
        packet=from_source(db,row['version_id'],packet,graph=graph,
            maximum=max(36000,sum(len(a.get('text','')) for a in packet['anchors'] if a['id'] not in packet['targets'])))
    db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
               (blobs.put(canonical(prepared or packet)),row['id']))
    extra={'cycle':POLICY,'instructions':INSTRUCTIONS,'findings':issues,
           'comparisonCorrectionPolicy':POLICY}
    if previous:
        extra.update(handoffFrom=str(previous['id']),lane=previous['input'].get('lane','recovery'))
    queued=work(db,row,'repair_interpretation',packet,_prepared_handoff=prepared,**extra)
    db.execute('''UPDATE interpretation_units SET completed_at=NULL,stagnant_rounds=0,
        state=CASE WHEN EXISTS(SELECT 1 FROM units WHERE id=%s AND kind='diagnose_interpretation')
            THEN 'diagnosing' ELSE 'repairing' END WHERE id=%s''',(queued,row['id']))
    from .interpretation_publish import reconcile
    reconcile(db,row,force=True)
    audit(db,None,'interpretation.comparison_correction_started',row['id'],{
        'policy':POLICY,'workId':str(queued),'targets':selected,
        'previousWorkId':str(previous['id']) if previous else None,
        'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
    return queued
