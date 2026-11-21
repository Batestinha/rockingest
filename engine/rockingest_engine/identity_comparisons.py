"""Ask native agents to compare competing source identities as evidence arrives.

A matching printed number and parent identify a comparison obligation, not a
merge. Original photographs/passages and the native review decide identity.
"""
from collections import defaultdict
import json

from . import blobs,knowledge as k,current_definitions
from .db import audit,digest
from .semantics import identity,normalize
from .db import reopen_version

POLICY='competing-source-identities-v1'
REFERENCE_BINDING_POLICY='compared-identity-uses-selected-key-v1'


def candidates(db,version_id):
    rows=db.execute('''SELECT DISTINCT e.key,e.kind,e.name,e.parent_key,f.value AS label,
        p.interpretation_id,p.target,i.ordinal,p.dependency_sha256,
        i.version_id,i.evidence_blob,r.graph_blob,
        f.citation->'locator'->>'anchorId' AS anchor
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        JOIN interpretation_revisions r ON r.id=i.revision_id
        JOIN entities e ON e.key=f.subject_key AND e.version_id=f.version_id
        WHERE f.version_id=%s AND f.field='source_label' AND f.ready
        AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded'
        AND p.target LIKE 'entity:%%' AND e.parent_key IS NOT NULL
        AND e.kind IN ('boulder','problem','route','pitch')
        ORDER BY i.ordinal,p.interpretation_id,p.target,e.key''',(version_id,)).fetchall()
    rows=current_definitions.publications(rows)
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
                'parentKey':first['parent_key'],'kind':first['kind'],'label':first['label'],
                'bindingPolicy':REFERENCE_BINDING_POLICY})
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
            'sourceRole':'definition','bindingPolicy':REFERENCE_BINDING_POLICY}
        obligations[str(reference['interpretation_id'])].setdefault(reference['target'],[]).append(candidate)
    for identifier,targets in rehomed(rehomed_rows(db,version_id)).items():
        for target,choices in targets.items():
            known={choice['key'] for choice in obligations[identifier].get(target,[])}
            obligations[identifier].setdefault(target,[]).extend(c for c in choices if c['key'] not in known)
    from .named_places import candidates as named_places
    for identifier,targets in named_places(db,version_id).items():
        for target,choices in targets.items():
            obligations[identifier].setdefault(target,[]).extend(choices)
    return obligations


def rehomed_rows(db,version_id):
    """Each reading's own view of its climbs: printed label and name, with the path it filed them under."""
    rows=db.execute('''SELECT DISTINCT e.key,e.kind,f.field,f.value AS token,
        f.citation->'locator'->'subject'->'path' AS path,
        p.interpretation_id,p.target,i.ordinal,p.dependency_sha256,
        i.version_id,i.evidence_blob,r.graph_blob,f.citation->'locator'->>'anchorId' AS anchor
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        JOIN interpretation_revisions r ON r.id=i.revision_id
        JOIN entities e ON e.key=f.subject_key AND e.version_id=f.version_id
        WHERE f.version_id=%s AND f.field IN ('source_label','name') AND jsonb_typeof(f.value)='string'
        AND f.ready AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded'
        AND p.target LIKE 'entity:%%' AND e.kind IN ('boulder','problem','route','pitch')
        AND jsonb_typeof(f.citation->'locator'->'subject'->'path')='array'
        ORDER BY i.ordinal,p.interpretation_id,p.target,e.key''',(version_id,)).fetchall()
    return current_definitions.publications(rows)


def _step(element):
    kind,_,rest=str(element).partition(':')
    return kind,identity(rest.split(':')[-1])


def rehomed(rows):
    """Climbs one reading files under a container of another kind with the same name.

    A later reading may re-home a wall's routes from the sector it was first read as to a cliff of the
    same name (Cabo da Roca, 2026-11-13: the 11-12 roped re-review read "Parede do Arpão" as a cliff
    while topo photos read earlier kept it a sector, so 39 routes existed twice). The parent's technical
    key differs, so the same-parent comparison never asks. Same printed number or name, same parent
    name, parent of another kind and no contradicting ancestry make a comparison obligation, never a
    merge: the native review decides from the originals.
    """
    from .semantics import placeholder
    groups=defaultdict(list)
    for row in rows:
        path=[_step(element) for element in row['path']]
        if len(path)<2:continue
        parent_kind,parent=path[-2]
        token=identity(str(row['token']))
        if not parent or not token or placeholder(parent) or placeholder(token):continue
        groups[(row['kind'],row['field'],parent,token)].append(
            {**row,'parent_kind':parent_kind,'ancestry':{name for _,name in path[:-2] if name}})
    result=defaultdict(dict)
    for group in groups.values():
        group.sort(key=lambda r:(r['ordinal'],str(r['interpretation_id']),r['target'],r['key']))
        for position,later in enumerate(group):
            prior=[row for row in group[:position] if row['key']!=later['key']
                   and row['interpretation_id']!=later['interpretation_id']
                   and row['parent_kind']!=later['parent_kind']
                   and (not row['ancestry'] or not later['ancestry'] or row['ancestry']&later['ancestry'])]
            # A later view already using an earlier key must not be asked to adopt a competing one.
            if any(row['key']==later['key'] for row in group[:position]):continue
            for earlier in {row['key']:row for row in reversed(prior)}.values():
                choices=result[str(later['interpretation_id'])].setdefault(later['target'],[])
                if any(choice['key']==earlier['key'] for choice in choices):continue
                choices.append({'key':earlier['key'],'rootId':str(earlier['interpretation_id']),
                    'target':earlier['target'],'anchorId':earlier['anchor'],
                    'kind':earlier['kind'],'sourceAnchors':[earlier['anchor']] if earlier['anchor'] else [],
                    'sourceRole':'definition','comparisonKind':'rehomed_parent',
                    'parentPath':list(earlier['path'][:-1]),'bindingPolicy':REFERENCE_BINDING_POLICY})
    return result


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


def pin_bindings(packet):
    comparisons=packet.get('identityComparisons',{})
    if comparisons.get('policy')!=POLICY:return packet
    questions=[{**q,'candidates':[{**c,'bindingPolicy':REFERENCE_BINDING_POLICY}
                               for c in q['candidates']]} for q in comparisons.get('questions',[])]
    updated={**comparisons,'questions':questions}
    return packet if updated==comparisons else {**packet,'identityComparisons':updated}


def inherit_questions(db,row,packet):
    """Carry registered source questions across handoffs, never alter paid input.

    A comparison can arrive while a retained native call is still running. Its
    result remains attributable to the original request; the next request must
    also receive the questions now registered in the canonical source packet.
    """
    if not row.get('revision_id'):return packet
    current=db.execute('SELECT evidence_blob FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
    if not current:return packet
    canonical=json.loads(blobs.read(current['evidence_blob']))
    registered=canonical.get('identityComparisons',{})
    if registered.get('policy')!=POLICY:return packet
    previous=packet.get('identityComparisons',{})
    questions={q['target']:q for q in previous.get('questions',[])}
    questions.update({q['target']:q for q in registered.get('questions',[])})
    combined={'policy':POLICY,'questions':[questions[key] for key in sorted(questions)]}
    return packet if previous==combined else {**packet,'identityComparisons':combined}


def resolution_issues(packet,graph,assessment,findings,projections=None):
    """A resolved reference obligation must have its actual wire binding fixed.

    Native reviewers still decide source equivalence. A not_applicable decision
    can preserve distinct or genuinely undecidable readings. It does not by
    itself assert physical distinctness. This check prevents calling a required
    reference-key change resolved while asking another graph to do it instead.
    """
    prior={f['id']:f for f in findings}
    questions={q['target']:q for q in packet.get('identityComparisons',{}).get('questions',[])}
    index=k.index_graph(graph)['entities'];issues=[]
    for disposition in assessment['dispositions']:
        if disposition['status']!='resolved':continue
        finding=prior.get(disposition['id'])
        if not finding:continue
        if finding.get('code','identity')!='identity' or finding.get('property','record')!='record':continue
        question=questions.get(finding['target'])
        if not question:continue
        candidates=[c for c in question['candidates'] if c.get('bindingPolicy')==REFERENCE_BINDING_POLICY]
        if not candidates:continue
        item=index.get(finding['target'].removeprefix('entity:'))
        # The native correction may remove an unsupported identity; normal
        # structural/coverage checks still reject dangling or lost records.
        if item is None:continue
        required={c['key'] for c in candidates}
        projected=(projections or {}).get(finding['target'].removeprefix('entity:'),{})
        if item and (projected.get('key') or item.get('existingKey')) in required:continue
        refs=sorted({ref for c in candidates for ref in c.get('sourceAnchors',[c.get('anchorId')]) if ref}
                    |set(item.get('evidence',[])))
        issues.append(k.finding(finding['target'],'record','identity',
            'The source identity finding cannot be resolved while this graph still binds '
            'a different key. Asking the defining interpretation to change does not update this '
            'reference. Its supplied definition keys are: '+', '.join(sorted(required))+'.',refs,
            resolution='If the originals prove the same subject, reject this unchanged reference '
            'binding and correct its existingKey to the matching supplied defining identity. '
            'Preserve the defining graph, all map geometry and source values. Mark resolved only '
            'after the reference actually uses that key. If the sources establish distinct '
            'subjects, use not_applicable with their source evidence. If the inspected originals '
            'cannot establish same or different, preserve the source-qualified uncertainty in the '
            'candidate and use not_applicable for deterministic matching; do not assert a physical '
            'distinction. Missing evidence or unfinished interpretation remains unresolved.'))
    return issues


def reviewed_distinction(db,row,target,dependency):
    """Reuse an actual native non-merge answer for the current source reading.

    Registration signatures can predate a native correction to definitionEvidence.
    They are queue bookkeeping, not another source question. Never infer a
    distinction from a closed finding alone or manufacture a replacement check.
    """
    proof=db.execute('''SELECT c.evidence,u.receipt,f.id AS finding_id
        FROM interpretation_findings f JOIN interpretation_checks c
        ON c.interpretation_id=f.interpretation_id AND c.target=f.target
        JOIN units u ON u.id=c.work_id
        WHERE f.interpretation_id=%s AND f.target=%s AND f.property='record'
        AND f.code='identity' AND f.state='not_applicable'
        AND f.resolved_revision_id=%s AND c.revision_id=%s
        AND c.dependency_sha256=%s AND c.status='accepted'
        AND u.kind='review_interpretation' AND u.input->>'rootId'=%s
        AND u.input->>'revisionId'=%s AND u.receipt ? 'assessment' ''',
        (row['id'],target,row['revision_id'],row['revision_id'],dependency,
         str(row['id']),str(row['revision_id']))).fetchone()
    if not proof:return False
    assessment=proof['receipt']['assessment']
    return (proof['evidence'].get('target')==target and proof['evidence'].get('status')=='accepted'
            and proof['evidence'] in assessment.get('checks',[])
            and any(d.get('id')==str(proof['finding_id']) and d.get('status')=='not_applicable'
                    for d in assessment.get('dispositions',[])))


def refresh(db,version_id):
    from .interpretation import graph_for,save_findings,next_review
    queued=0
    for identifier,targets in candidates(db,version_id).items():
        if queued>=8:break
        row=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.id=%s
            AND i.revision_id IS NOT NULL AND i.state NOT IN ('pending','excluded')
            FOR UPDATE OF i SKIP LOCKED''',(identifier,)).fetchone()
        if not row:continue
        graph=graph_for(db,row);index=k.index_graph(graph)
        packet=json.loads(blobs.read(row['evidence_blob']))
        questions={q['target']:q for q in packet.get('identityComparisons',{}).get('questions',[])}
        pending={};dependencies=None
        for target,comparisons in targets.items():
            item=index['entities'].get(target.removeprefix('entity:'))
            if not item:continue
            # Original, version-scoped evidence and keys identify the question.
            # A candidate revision or refreshed queue input cannot restart it.
            signature=digest({'policy':POLICY,'target':target,'comparisons':comparisons,
                              'definitionEvidence':k.definition_evidence(item,packet)})
            if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
                AND action='interpretation.identity_comparison_queued'
                AND details->>'signature'=%s''',(identifier,signature)).fetchone() \
                    and questions.get(target,{}).get('candidates')==comparisons:continue
            if questions.get(target,{}).get('candidates')==comparisons:
                if dependencies is None:dependencies=k.dependencies(graph,packet)
                if reviewed_distinction(db,row,target,dependencies.get(target)):continue
            # A prior source-proven distinction is unaffected by this new
            # mechanical requirement for same-identity resolutions.
            legacy=[{key:value for key,value in c.items() if key!='bindingPolicy'} for c in comparisons]
            old_signature=digest({'policy':POLICY,'target':target,'comparisons':legacy,
                                  'definitionEvidence':k.definition_evidence(item,packet)})
            if db.execute('''SELECT 1 FROM audit a JOIN interpretation_findings f
                ON f.interpretation_id=a.resource_id WHERE a.resource_id=%s
                AND a.action='interpretation.identity_comparison_queued'
                AND a.details->>'signature'=%s AND f.target=%s AND f.property='record'
                AND f.code='identity' AND f.state='not_applicable' ''',
                (identifier,old_signature,target)).fetchone():continue
            pending[target]=(comparisons,signature)
        if not pending:continue
        from .interpretation import held_marker
        held=held_marker(db,row['id'])
        if held:
            # A held root is asked nothing until a reopening or a new revision releases it (interpretation.stays_held). Its
            # question was never stored, so it matched no earlier signature and was queued again on every pass: Cabo root
            # 8a67096d, 31 audits 15:03-15:31 on 2026-11-21, each with findings rewritten and the version reopened, no AI.
            # It waits, said once per signature; released, it is asked as usual.
            for target,(comparisons,signature) in pending.items():
                if not db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.identity_comparison_held'
                    AND details->>'signature'=%s''',(identifier,signature)).fetchone():
                    audit(db,None,'interpretation.identity_comparison_held',row['id'],{
                        'policy':POLICY,'signature':signature,'target':target,'reason':held.get('reason')})
            continue
        issues=[]
        for target,(comparisons,signature) in pending.items():
            item=index['entities'][target.removeprefix('entity:')]
            refs=list(dict.fromkeys([*item['evidence'],
                *(ref for c in comparisons for ref in c.get('sourceAnchors',[c['anchorId']]) if ref)]))
            issues.append(k.finding(target,'record','identity',
                'Another independently interpreted source region supplies a different technical identity '
                'with the same printed identifier or place name in compatible physical context. Compare '
                'the original source regions before treating them as separate physical subjects. '
                'This is a comparison obligation, not proof of a duplicate. Candidate references: '+
                json.dumps(comparisons,ensure_ascii=False),refs,
                resolution='Inspect the actual source photographs/passages for both readings. If they '
                'identify the same physical subject, retain its supported existingKey and preserve '
                'every original view, line geometry and source-qualified value. If they identify '
                'different subjects, retain the distinction and resolve this finding with the source '
                'evidence establishing it. Equal numbers, grades or names alone do not prove identity. '
                'Do not redraw context photographs or discard a supported reading. '
                'For a candidate with a bindingPolicy, a same-subject '
                'reading must use its matching supplied comparison key before this finding can be '
                'resolved. A reviewer cannot keep the reference key and ask the other graph to '
                'change instead. Source-proven distinct subjects may remain not_applicable. '
                'If all required originals have been inspected but do not establish equivalence or '
                'physical distinction, retain both documentary readings, their supported attributes '
                'and explicit source uncertainty. Accept a correct representation and mark this '
                'comparison not_applicable to deterministic matching, rather than repeatedly '
                'seeking a universal decision. This does not assert physical distinctness. '
                'Keep unresolved only for missing evidence, unfinished inspection/correction or '
                'uncertainty not yet correctly represented.'))
        save_findings(db,row,row['revision_id'],issues,'source_identity_comparison')
        questions={q['target']:q for q in packet.get('identityComparisons',{}).get('questions',[])}
        questions.update({target:{'target':target,'candidates':comparisons,'signature':signature}
                          for target,(comparisons,signature) in pending.items()})
        packet={**packet,'identityComparisons':{'policy':POLICY,'questions':[questions[t] for t in sorted(questions)]}}
        waiting=db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL LIMIT 1",(identifier,)).fetchone()
        if waiting:
            from .db import canonical
            db.execute('''UPDATE interpretation_units SET evidence_blob=%s,completed_at=NULL,
                state=CASE WHEN state='complete' THEN 'verifying' ELSE state END WHERE id=%s''',
                (blobs.put(canonical(packet)),row['id']))
            from .interpretation_publish import reconcile
            reconcile(db,row,force=True)
        else:
            from .comparison_corrections import start as start_correction
            if not start_correction(db,row,packet,graph):
                next_review(db,row,packet,graph,cycle=POLICY,
                    instructions='Compare the competing identity readings against their supplied originals. '
                    'Earlier publication is only stable key/reference ordering, not greater source authority. '
                    'Preserve compatible alternative views and genuine source distinctions; repair only '
                    'source-supported identities and relationships.')
        reopen_version(db, version_id)
        for target,(comparisons,signature) in pending.items():
            audit(db,None,'interpretation.identity_comparison_queued',row['id'],{
                'policy':POLICY,'signature':signature,'target':target,'comparisons':comparisons,
                'pendingWorkPreserved':bool(waiting),
                'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
        queued+=1
    return queued
