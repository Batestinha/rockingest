"""Readiness of a climb's evidence, independent of unrelated source branches.

Native checks are consulted at their current dependency hashes. A completed
review on an earlier graph, or a human approval alone, cannot close newer work.
Optional characterisers may continue after import.
"""
import json

from . import blobs, knowledge
from .field_reconciliation import PROTOCOL as FIELD_RECONCILIATION

REQUIRED_FIELDS = frozenset(('name', 'source_name', 'parent', 'subject_relation',
    'spatial_observation', 'latitude', 'longitude', 'map_position', 'climbing_problem',
    'rock_photo', 'topo_line', 'topo_reference', 'subject_kind',
    'location_description', 'whereabouts', 'source_whereabouts', 'served_by_parking', 'approach_route'))
REQUIRED_FEATURES = frozenset(('rock_photo','route_line','topo_reference','map_marker','map_figure'))


def pending_climb_work(subjects, pending_work, asserted_parents):
    """Scheduling includes unresolved parent branches without choosing one.

    Assembly cannot select a direct parent while its competing ancestry is
    unresolved. Those parents' own missing native checks are still useful work
    for this climb. This closure changes no record, relationship or approval.
    """
    seen=set();todo=list(subjects);result={}
    while todo:
        subject=todo.pop()
        if subject in seen:continue
        seen.add(subject)
        for root,work in pending_work.get(subject,{}).items():
            entry=result.setdefault(root,{'revisionId':work['revisionId'],'targets':[]})
            entry['targets']=sorted(set(entry['targets'])|set(work['targets']))
        todo.extend(asserted_parents.get(subject,()))
    return result


def required_subject_targets(graph, packet, ref):
    """A reading owns its definitions and observations, not its context mentions.

    The native publisher makes the same distinction. A photo of a different
    climb cannot reopen a shared area simply by referring to it. Parent/feature
    verification still gates the child which actually uses that reference.
    """
    entity=next(e for e in graph['entities'] if e['id']==ref)
    targets=set(packet['targets'])
    claims=[c for c in graph['claims'] if c['subjectId']==ref and c['field'] in REQUIRED_FIELDS
        and knowledge.supports_definition(entity,set(c['evidence'])&targets,packet)]
    features=[f for f in graph['features'] if ref in f.get('subjectIds',[])
        and f['kind'] in REQUIRED_FEATURES and f['anchorId'] in targets]
    if not (claims or features or targets&set(knowledge.definition_evidence(entity,packet))):
        return set()
    required={'entity:'+ref,*('claim:'+c['id'] for c in claims),*('feature:'+f['id'] for f in features)}
    required.update('entity:'+c['targetId'] for c in claims if c.get('targetId'))
    required.update('feature:'+c['featureId'] for c in claims if c.get('featureId'))
    anchors={a for c in claims for a in c['evidence'] if a in targets}|{f['anchorId'] for f in features}
    required.update('coverage:'+a for a in anchors)
    return required


def settled_subjects(db, version_id, subjects=None, *, pending_work=None, obligations=None, approval_optional=False, why=None):
    """Subjects whose required evidence is ready, checked and approved.

    ``approval_optional`` answers whether a person's approval is all that is
    missing: an import proposal is shown for review only then. Every native
    check, capture and render obligation still holds the subject.

    A reading that could not finish (an exhausted budget, a review loop) is held (settlement mode 'hold', the
    default): what it did not verify holds the subject with 'held:<root>' (source_review_held:<root>), and 'withheld'
    too where an identity or structural finding rejected it (identity_unresolved:<subject>). Under 'settle' a reading
    settled at its current revision published its unaccepted records as uncertain, review questions rather than work,
    so only what it withheld holds a subject ('withheld'). ``why`` receives each held subject's reasons.
    """
    from .current_publications import active_sql, POLICY as PROJECTION_POLICY
    from .retired_reviewers import lapsed
    bindings = db.execute('''SELECT b.entity_key,b.source_subject_id FROM source_entity_bindings b
        JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s
        AND (%s::uuid[] IS NULL OR b.source_subject_id=ANY(%s::uuid[])) LIMIT 50001''',
        (version_id, subjects, subjects)).fetchall()
    if len(bindings)>50000:
        raise ValueError('climb_subject_bound')
    keys={r['entity_key']:str(r['source_subject_id']) for r in bindings}
    held=set()

    def because(subject,reason):
        if why is not None:why.setdefault(subject,set()).add(reason)
    facts=db.execute('''SELECT f.id,f.subject_key,f.page_id,f.ready,f.field,
        EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id
          WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved' AND q.state='committed'
          AND NOT '''+lapsed('d')+'''
          AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=q.id AND old.state='revoked')) approved
        FROM facts f WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND f.subject_key=ANY(%s)
        AND f.field=ANY(%s) AND '''+active_sql()+''' LIMIT 100001''', (version_id,list(keys),list(REQUIRED_FIELDS))).fetchall()
    if len(facts)>100000:
        raise ValueError('climb_readiness_bound')
    for fact in facts:
        if not fact['ready'] or not (fact['approved'] or approval_optional):
            held.add(keys[fact['subject_key']]);because(keys[fact['subject_key']],'facts')
    # The publication branch depends only on this fixed subject set. Build it
    # once instead of reevaluating the same facts for each interpretation root.
    units=db.execute('''WITH publication_roots AS MATERIALIZED (
        SELECT DISTINCT p.interpretation_id FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE NOT f.superseded AND NOT f.removed AND f.subject_key=ANY(%s) AND '''+active_sql()+'''
        )
        SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND NOT EXISTS(SELECT 1 FROM interpretation_reconciliations r WHERE r.interpretation_id=i.id
          AND r.protocol=%s AND NOT(r.field=ANY(%s))) AND (
        i.id IN (SELECT interpretation_id FROM publication_roots)
        OR (i.state<>'excluded' AND (
          EXISTS(SELECT 1 FROM interpretation_reconciliations r WHERE r.interpretation_id=i.id AND r.subject_key=ANY(%s))
          OR EXISTS(SELECT 1 FROM entities e JOIN evidence_anchors a
            ON a.id=COALESCE(e.citation->'locator'->>'anchorId',e.citation->>'anchorId')
            WHERE e.version_id=i.version_id AND e.key=ANY(%s) AND a.interpretation_id=i.id)
          OR i.page_ids ?| %s::text[]))) LIMIT 10001''',
        (list(keys),version_id,FIELD_RECONCILIATION,list(REQUIRED_FIELDS),list(keys),list(keys),
         list({str(f['page_id']) for f in facts}))).fetchall()
    if len(units)>10000:
        raise ValueError('climb_readiness_bound')
    # Registered identities can precede their first published fact. Their cited
    # originals locate unfinished defining readings too. The exact projected
    # key and primary definition checks below exclude context-only mentions.
    # Retired page inventories and comparisons remain provenance, not current
    # obligations. A retained live publication still requires its native checks
    # even when its former interpretation root has been excluded.
    # Native field comparisons publish only their indicated field. Their copied
    # subject/ancestor closure is read-only context, so an optional grade/date
    # comparison cannot reopen independently checked identity or parentage.
    # Any identity recheck it requests still holds through the original source.
    from .interpretation import graph_for,check_status
    from .interpretation_budget import held_reading,settlement_mode
    modes=[]
    def settling():
        if not modes:modes.append(settlement_mode(db))
        return modes[0]=='settle'
    from .interpretation_publish import projected_identities, verification_closure
    def pending(subject, unit, targets):
        if pending_work is not None:
            entry=pending_work.setdefault(subject, {}).setdefault(str(unit['id']), {
                'revisionId': str(unit['revision_id']) if unit['revision_id'] else None,
                'targets': []})
            entry['targets']=sorted(set(entry['targets'])|set(targets))
    # A removed requirement needs independently checked source coverage, even
    # when the new draft no longer mentions its former subject.
    heads=db.execute('''SELECT h.*,f.subject_key FROM interpretation_projection_heads h
        JOIN interpretation_units i ON i.id=h.interpretation_id
        CROSS JOIN LATERAL jsonb_array_elements_text(h.pending_fact_ids) AS pending(id)
        JOIN facts f ON f.id=pending.id::uuid
        WHERE i.version_id=%s AND f.version_id=%s AND f.subject_key=ANY(%s)
        AND h.policy=%s AND h.revision_id=i.revision_id AND h.evidence_blob=i.evidence_blob
        AND NOT f.superseded AND NOT f.removed LIMIT 100001''',
        (version_id,version_id,list(keys),PROJECTION_POLICY)).fetchall()
    if len(heads)>100000:raise ValueError('climb_readiness_bound')
    for head in heads:
        subject=keys[head['subject_key']]
        held.add(subject);because(subject,'projection')
        pending(subject,{'id':head['interpretation_id'],'revision_id':head['revision_id']},head['required_targets'])
    for unit in units:
        if not unit['revision_id']:
            # Until this page's native inventory exists, unfinished discovery
            # cannot be mistaken for absent photo, line or ancestry evidence.
            unknown={keys[f['subject_key']] for f in facts if str(f['page_id']) in unit['page_ids']}
            held.update(unknown)
            for subject in unknown:pending(subject,unit,[]);because(subject,'discovery')
            continue
        graph=graph_for(db,unit)
        packet=json.loads(blobs.read(unit['evidence_blob']))
        projected=projected_identities(unit,graph,packet)
        owners={ref:keys[p['key']] for ref,p in projected.items() if p['key'] in keys}
        required_by={ref:required_subject_targets(graph,packet,ref) for ref in owners}
        if not any(required_by.values()):continue
        hashes,checks=check_status(db,unit,graph,packet)
        settled=(unit['state']=='complete' and unit.get('settled_revision_id') is not None
                 and str(unit['settled_revision_id'])==str(unit['revision_id']))
        # A held reading, and under 'hold' a reading settled before it, holds what it did not verify, visibly.
        holding=held_reading(unit) or settled and not settling()
        guarded=set()
        if settled or holding:
            from .interpretation import findings as open_findings
            from .interpretation_budget import guarded_targets
            guarded={f['target'] for f in knowledge.validate(graph,packet)}|guarded_targets(open_findings(db,unit['id']))
        if settled and not holding:
            # Exactly what its settled publication emitted (interpretation_publish.publish with settled notes).
            from .interpretation import findings as open_findings
            from .interpretation_budget import disputed as disputed_notes, guarded_targets
            issues=open_findings(db,unit['id'])
            notes=disputed_notes(graph,hashes,checks,issues)
            withheld={f['target'] for f in knowledge.validate(graph,packet)}|guarded_targets(issues)
            def usable(target,checks=checks,notes=notes,withheld=withheld):
                return (checks.get(target)=='accepted' or target in notes) and target not in withheld and 'graph' not in withheld
        else:
            def usable(target,checks=checks):return checks.get(target)=='accepted'
        verified=verification_closure(graph,packet,usable)
        for ref,required in required_by.items():
            subject=owners[ref]
            from .climb_context_work import targets as context_targets
            closure=context_targets(graph,packet,{'targets':sorted(required)}) if required else set()
            if obligations is not None:
                proofs={r['target']:r for r in db.execute('''SELECT target,dependency_sha256,work_id,evidence
                    FROM interpretation_checks WHERE interpretation_id=%s AND target=ANY(%s)
                    AND status='accepted' ''',(unit['id'],sorted(closure))).fetchall()
                    if hashes.get(r['target'])==r['dependency_sha256']}
                obligations.setdefault(subject,{})[str(unit['id'])]={t:{
                    'sha256':hashes[t], 'verified':checks.get(t)=='accepted' and (
                        not t.startswith(('entity:','feature:')) or t in verified),
                    'proof':{'workId':str(proofs[t]['work_id']),'dependencySha256':hashes[t]}
                        if t in proofs else None} for t in closure if t in hashes}
            missing={target for target in required if not usable(target)
                     or target.startswith(('entity:','feature:')) and target not in verified}
            if missing:
                held.add(subject)
                if holding:
                    because(subject,'held:'+str(unit['id']))
                    if missing&guarded:because(subject,'withheld')
                else:because(subject,'withheld' if settled else 'open')
                # A checked child can still be held by an unchecked physical
                # ancestor. Expose that actual work, not only the blocked child.
                # This is a scheduling hint; the readiness gate above is unchanged.
                closure=context_targets(graph,packet,{'targets':sorted(missing)})
                missing.update(t for t in closure if not usable(t)
                               or t.startswith(('entity:','feature:')) and t not in verified)
                pending(subject,unit,missing)
    # Capture/render/extraction for these pages is a prerequisite. Native
    # interpretation jobs are checked above per target, not by whole-job state.
    pending=db.execute('''SELECT DISTINCT f.subject_key FROM units u JOIN facts f
        ON f.page_id::text=u.input->>'pageId' WHERE u.version_id=%s AND f.version_id=%s
        AND f.subject_key=ANY(%s) AND NOT f.superseded AND NOT f.removed AND u.receipt IS NULL
        AND '''+active_sql()+'''
        AND u.kind=ANY(%s)''',(version_id,version_id,list(keys),
        ['capture','render','render_web','extract','image_regions','map_calibration'])).fetchall()
    held.update(keys[r['subject_key']] for r in pending)
    for r in pending:because(keys[r['subject_key']],'capture')
    return frozenset(keys.values())-held
