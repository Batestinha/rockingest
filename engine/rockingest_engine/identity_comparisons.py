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
    rows=db.execute('''SELECT DISTINCT e.key,e.kind,e.name,e.parent_key,f.value AS label,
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
    # A map/summary can correctly refrain from defining a climb and still
    # refer to an obsolete technical key. Such references have no source_label
    # publication of their own and their display index may have no parent.
    # Compare their actual graph ancestry against a defining source reading.
    definitions=defaultdict(list)
    for row in rows:
        for token in identity_tokens(row):
            definitions[(row['parent_key'],row['kind'],token)].append(row)
    from .interpretation import graph_for
    cache={}
    for reference in referenced_entities(db,version_id,{row['key'] for row in rows}):
        matches={}
        for token in identity_tokens(reference):
            for row in definitions[(reference['parent_key'],reference['kind'],token)]:
                if row['interpretation_id']!=reference['interpretation_id']:
                    matches.setdefault(row['key'],row)
        if not matches or reference['key'] in matches:continue
        defining=min(matches.values(),key=lambda row:(row['ordinal'],str(row['interpretation_id']),row['target']))
        identifier=str(defining['interpretation_id'])
        if identifier not in cache:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            cache[identifier]=(graph_for(db,root),json.loads(blobs.read(root['evidence_blob'])))
        graph,packet=cache[identifier]
        item=k.index_graph(graph)['entities'].get(defining['target'].removeprefix('entity:'))
        anchors=k.definition_evidence(item,packet) if item else []
        candidate={'key':defining['key'],'rootId':identifier,'target':defining['target'],
            'anchorId':defining['anchor'],'parentKey':defining['parent_key'],
            'kind':defining['kind'],'label':defining['label'],
            'sourceAnchors':sorted(set(anchors)|({defining['anchor']} if defining['anchor'] else set())),
            'sourceRole':'definition'}
        obligations[str(reference['interpretation_id'])].setdefault(reference['target'],[]).append(candidate)
    return obligations


def identity_tokens(row):
    label=normalize(str(row['label'])).casefold()
    name=normalize(row.get('name') or '').casefold()
    if label:yield ('label',label)
    if name and not k.placeholder(name):yield ('name',name)


def referenced_entities(db,version_id,defined_keys):
    """Read source graph references actually used by current ready proposals."""
    rows=db.execute('''WITH used AS (
        SELECT t.interpretation_id,jsonb_array_elements_text(t.relationships->'subjectKeys') AS key
        FROM topo_features t JOIN interpretation_units i ON i.id=t.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND t.ready AND NOT t.superseded
        UNION SELECT p.interpretation_id,f.value->>'subjectKey' FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE f.version_id=%s AND f.ready AND NOT f.superseded AND NOT f.removed
        AND f.field='climb_reference'
        UNION SELECT p.interpretation_id,b.entity_key FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN source_entity_bindings b ON b.source_subject_id::text=f.value->>'targetSourceSubjectId'
        WHERE f.version_id=%s AND f.ready AND NOT f.superseded AND NOT f.removed
        AND f.field='subject_relation' AND f.value->>'relation'='climb_reference')
        SELECT DISTINCT u.interpretation_id,u.key FROM used u JOIN entities e ON e.key=u.key
        WHERE e.version_id=%s AND e.kind IN ('boulder','problem','route','pitch')
        AND NOT(u.key=ANY(%s)) ORDER BY u.interpretation_id,u.key''',
        (version_id,version_id,version_id,version_id,sorted(defined_keys))).fetchall()
    roots=defaultdict(set)
    for row in rows:roots[str(row['interpretation_id'])].add(row['key'])
    from .interpretation import graph_for
    from .interpretation_publish import projected_identities
    result=[]
    for identifier,keys in roots.items():
        root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
        graph=graph_for(db,root);packet=json.loads(blobs.read(root['evidence_blob']))
        projections=projected_identities(root,graph,packet)
        targets=set(packet['targets'])
        for item in graph['entities']:
            projection=projections.get(item['id'])
            if not projection or projection['key'] not in keys or not projection['parentKey']:continue
            # Defining records temporarily withheld by their own review are
            # not reference-only readings to be compared a second time.
            if set(k.definition_evidence(item,packet))&targets:continue
            result.append({'key':projection['key'],'kind':item['kind'],'name':item['name'],
                'label':item['label'],'parent_key':projection['parentKey'],
                'interpretation_id':root['id'],'target':'entity:'+item['id'],'ordinal':root['ordinal']})
    return result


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
                *(ref for c in comparisons for ref in c.get('sourceAnchors',[c['anchorId']]) if ref)]))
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
