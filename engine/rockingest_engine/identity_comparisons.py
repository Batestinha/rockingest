"""Ask native agents to compare competing source identities as evidence arrives.

A matching printed number and parent identify a comparison obligation, not a
merge. Original photographs/passages and the native review decide identity.
"""
from collections import defaultdict
import json

from . import blobs,knowledge as k
from .db import audit,digest
from .semantics import normalize

POLICY='competing-source-identities-v1'


def candidates(db,version_id):
    rows=db.execute('''SELECT DISTINCT e.key,e.kind,e.parent_key,f.value AS label,
        p.interpretation_id,p.target,i.ordinal,
        f.citation->'locator'->>'anchorId' AS anchor
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        JOIN entities e ON e.key=f.subject_key AND e.version_id=f.version_id
        WHERE f.version_id=%s AND f.field='source_label' AND f.ready
        AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded'
        AND p.target LIKE 'entity:%%' AND e.parent_key IS NOT NULL
        AND e.kind IN ('boulder','problem','route','pitch')
        ORDER BY i.ordinal,p.interpretation_id,p.target,e.key''',(version_id,)).fetchall()
    groups=defaultdict(list)
    for row in rows:
        label=normalize(str(row['label'])).casefold()
        if label:groups[(row['parent_key'],row['kind'],label)].append(row)
    obligations=defaultdict(dict)
    for group in groups.values():
        if len({row['key'] for row in group})<2:continue
        # Stable comparison ownership prevents two simultaneous readings from
        # each being asked to adopt the other's key. Earlier does not mean true.
        first=group[0]
        for later in group[1:]:
            if later['key']==first['key']:continue
            obligations[str(later['interpretation_id'])].setdefault(later['target'],[]).append({
                'key':first['key'],'rootId':str(first['interpretation_id']),
                'target':first['target'],'anchorId':first['anchor'],
                'parentKey':first['parent_key'],'kind':first['kind'],'label':first['label']})
    return obligations


def refresh(db,version_id):
    from .interpretation import graph_for,save_findings,next_review
    queued=0
    for identifier,targets in candidates(db,version_id).items():
        if queued>=8:break
        row=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.id=%s AND i.state='complete'
            AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL)
            FOR UPDATE OF i SKIP LOCKED''',(identifier,)).fetchone()
        if not row:continue
        graph=graph_for(db,row);index=k.index_graph(graph)
        packet=json.loads(blobs.read(row['evidence_blob']))
        pending={}
        for target,comparisons in targets.items():
            item=index['entities'].get(target.removeprefix('entity:'))
            if not item:continue
            # Original, version-scoped evidence and keys identify the question.
            # A candidate revision or refreshed queue input cannot restart it.
            signature=digest({'policy':POLICY,'target':target,'comparisons':comparisons,
                              'definitionEvidence':k.definition_evidence(item,packet)})
            if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
                AND action='interpretation.identity_comparison_queued'
                AND details->>'signature'=%s''',(identifier,signature)).fetchone():continue
            pending[target]=(comparisons,signature)
        if not pending:continue
        issues=[]
        for target,(comparisons,signature) in pending.items():
            item=index['entities'][target.removeprefix('entity:')]
            refs=list(dict.fromkeys([*item['evidence'],
                *(c['anchorId'] for c in comparisons if c['anchorId'])]))
            issues.append(k.finding(target,'record','identity',
                'Another independently interpreted source region supplies a different technical identity '
                'with the same printed identifier under the same supported physical parent. Compare '
                'the original source regions before treating them as separate climbs or rocks. '
                'This is a comparison obligation, not proof of a duplicate. Candidate references: '+
                json.dumps(comparisons,ensure_ascii=False),refs,
                resolution='Inspect the actual source photographs/passages for both readings. If they '
                'identify the same physical subject, retain its supported existingKey and preserve '
                'every original view, line geometry and source-qualified value. If they identify '
                'different subjects, retain the distinction and resolve this finding with the source '
                'evidence establishing it. Equal numbers, grades or names alone do not prove identity. '
                'Do not redraw context photographs or discard a supported reading.'))
        save_findings(db,row,row['revision_id'],issues,'source_identity_comparison')
        packet={**packet,'identityComparisons':{'policy':POLICY,'questions':[
            {'target':target,'candidates':comparisons,'signature':signature}
            for target,(comparisons,signature) in pending.items()]}}
        next_review(db,row,packet,graph,cycle=POLICY,
            instructions='Compare the competing identity readings against their supplied originals. '
            'Earlier publication is only stable key/reference ordering, not greater source authority. '
            'Preserve compatible alternative views and genuine source distinctions; repair only '
            'source-supported identities and relationships.')
        db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
        db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        for target,(comparisons,signature) in pending.items():
            audit(db,None,'interpretation.identity_comparison_queued',row['id'],{
                'policy':POLICY,'signature':signature,'target':target,'comparisons':comparisons,
                'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
        queued+=1
    return queued
