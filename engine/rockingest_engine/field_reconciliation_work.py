"""Bounded execution and atomic publication of focused field comparisons."""
import json

import jsonschema
from psycopg.types.json import Jsonb

from . import blobs, knowledge as k, field_reconciliation as contract
from .db import audit, canonical, connect, digest, stable_id
from .completion_policy import await_inputs, block


def context(db,unit):
    row=db.execute('SELECT * FROM interpretation_units WHERE id=%s', (unit['input']['rootId'],)).fetchone()
    comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
    packet=json.loads(blobs.read(unit['input']['evidenceBlob']))
    proposal=db.execute('SELECT * FROM reconciliation_proposals WHERE id=%s',
                        (unit['input'].get('proposalId'),)).fetchone()
    return row,comparison,packet,proposal


def statuses(db,row,proposal):
    return {c['target']:c['status'] for c in db.execute('''SELECT target,dependency_sha256,status
        FROM interpretation_checks WHERE interpretation_id=%s''',(row['id'],)).fetchall()
        if proposal['dependencies'].get(c['target'])==c['dependency_sha256']}


def native_request(unit,packet,proposal=None,graph=None):
    """Freeze the same scoped contract for live execution and paired benchmarks."""
    data=unit['input'];review=unit['kind']=='review_interpretation' or data.get('responseKind')=='review_interpretation'
    schema=contract.REVIEW if review else contract.PROPOSAL_OUTPUT
    payload={'source':packet,'candidate':graph or k.empty_graph(),
             'proposal':proposal,
             'requiredChecks':data.get('targets',[]),'findings':data.get('findings',[]),
             'instructions':data.get('instructions')}
    # Storage locations are controller metadata, not evidence for the model.
    payload['source']={**packet,'reconciliation':{key:value for key,value in packet['reconciliation'].items()
                                             if key!='contextSources'}}
    if review:
        payload['proposalDigest']=digest(payload['proposal'])
        instructions='''Independently check this one-field reconciliation against the original source evidence.
Return inputDigest and proposalDigest exactly, with a check for every requiredChecks target.
The decision must account for every competing reading, preserve genuine qualifiers and conflicts,
and never discard a supported or protected reading to obtain agreement. A reading check validates
its disposition and referenced output claims. Entity/claim/feature checks validate only this field's
dependency closure; whole-source coverage belongs to the already checked original interpretations.
Supplied identityClaims preserve an unnamed rock or climb's defining whereabouts as read-only context.
Check them and their cited coverage when requested; a field comparison cannot rewrite or republish them.
Reject unsupported identity changes, omitted qualifications, incorrect fields, and invented values.
An identity_review or evidence_required decision is a request for automatic dependent work, not
a factual resolution. No result grants human approval.'''
        task='topo_verification'
    else:
        instructions='''Compare only the indicated field and subject. Return a focused proposal, not a new source graph.
Copy inputDigest exactly and provide one disposition for every reading ID. Output claims must use
the supplied subject IDs, the indicated field, and original evidence anchor IDs. Reuse supplied
identity and feature references; do not create new entities or unrelated claims. Represent genuine
source disagreements explicitly as uncertain claims with supported alternatives. Preserve qualifications.
Supplied identityClaims are read-only whereabouts evidence for unnamed identities, not output claims.
Every retained/replaced reading must name its output claim IDs; an unsupported reading needs a
source-grounded reason. Protected human facts cannot be removed or rewritten. If identities need
correction, return identity_review with no claims. If necessary original context is missing, return
evidence_required with exact availableContext IDs and no claims. Never invent a value or turn a
technical failure into source ambiguity. Return only the required structured proposal.'''
        task='topo_extraction' if unit['kind']=='understand' else 'fact_correction'
    if unit['kind']=='repair_interpretation' and data.get('rawResponseBlob'):
        payload['previousResponse']=json.loads(blobs.read(data['rawResponseBlob']))
        instructions=('Your previous proposal is attached as previousResponse. Its content failed the listed '
            'structural findings; correct those defects from the original evidence and return a complete proposal.\n'
            +instructions)
    if unit['kind']=='format_interpretation':
        payload['retainedResponse']=blobs.read(data['rawResponseBlob']).decode()
        instructions='Repair only the structure of the retained response to the supplied schema. Preserve its contents; never invent missing evidence or decisions.\n'+instructions
        task='fact_correction'
    from .image_sources import original
    images=list(dict.fromkeys(original(a) for a in packet['anchors'] if a['kind']=='image'))
    return {'task':task,'schema':schema,'prompt':instructions+'\nINPUT:\n'+canonical(payload).decode(),
            'images':images,'structuredInput':payload}


def perform(unit,settings):
    from . import provider
    from .interpretation_budget import exhausted
    result=provider.retained_response(str(unit['id']),unit['attempt'])
    with connect() as db:
        row,comparison,packet,proposal=context(db,unit)
        # Re-ingestion can reopen the original readings while this comparison
        # waits. A new model call cannot resolve an obsolete input snapshot.
        # Retained paid results still follow their immutable commit path.
        if result is None and not inputs_current(db,comparison):
            return {'fieldReconciliation':True,'inputsChanged':True}
        spent=exhausted(db,row,packet)
    data=unit['input'];review=unit['kind']=='review_interpretation' or data.get('responseKind')=='review_interpretation'
    request=native_request(unit,packet,json.loads(blobs.read(proposal['payload_blob'])) if proposal else None,
                           json.loads(blobs.read(proposal['graph_blob'])) if proposal else None)
    payload=request['structuredInput'];schema=request['schema']
    try:
        if result is None:
            if spent:return {'fieldReconciliation':True,'budgetExceeded':spent}
            result=provider.invoke(request['task'],request['prompt'],schema,str(unit['id']),
                unit['attempt'],settings,image_blobs=request['images'],quality_first=True,structured_input=payload)
        value=result['output'];jsonschema.validate(value,schema)
        graph=None;ignored=[]
        if review:
            if value['inputDigest']!=comparison['input_sha256'] or value['proposalDigest']!=digest(payload['proposal']):
                raise ValueError('reconciliation_review_input_mismatch')
            value,ignored=contract.scoped_review(value,data['targets'])
        else:graph=contract.checked_proposal_graph(value,packet)
        return {'fieldReconciliation':True,'value':value,'graph':graph,'review':review,'provider':result['provider'],
                'ignoredChecks':ignored}
    except contract.GraphInvalid as error:
        # Content defects need a correction with the validator's findings; a
        # structure-only format repair must preserve them and cannot help.
        return {'fieldReconciliation':True,'validationFindings':error.issues,
                'rawResponseBlob':blobs.put(canonical(result['output'])),'provider':result['provider']}
    except Exception as error:
        raw=getattr(error,'raw_output',None)
        if raw is None and not isinstance(error,(jsonschema.ValidationError,ValueError)):raise
        if raw is None:
            if result is None:raise
            raw=canonical(result['output']).decode()
        return {'fieldReconciliation':True,'formatFailure':True,'rawResponseBlob':blobs.put(raw.encode()),
                'responseKind':'review_interpretation' if review else 'repair_interpretation'}


def inputs_current(db,comparison):
    from .interpretation_publish import protected_sql
    from .interpretation import graph_for,check_status
    checked={}
    for saved in comparison['input_snapshot']:
        current=db.execute(f'''SELECT f.*,({protected_sql()}) protected FROM facts f WHERE id=%s FOR SHARE OF f''',
                           (saved['factId'],)).fetchone()
        if (not current or current['removed'] or current['fact_sha256']!=saved['factSha256']
                or current['protected']!=saved['protected']
                or current['superseded'] and not saved.get('supersededByResolution')):
            return False
        key=saved['interpretationId']
        if key not in checked:
            source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(key,)).fetchone()
            packet=json.loads(blobs.read(source['evidence_blob']))
            # A source settled at its current revision publishes unaccepted
            # records as uncertain readings; that reading is final input, not
            # a change. Otherwise every comparison citing it would re-run forever.
            settled=bool(source['settled_revision_id']) and str(source['settled_revision_id'])==str(source['revision_id'])
            checked[key]=(*check_status(db,source,graph_for(db,source),packet),settled)
        deps,checks,settled=checked[key]
        if deps.get(saved['target'])!=saved['dependencySha256']:return False
        if checks.get(saved['target'])!='accepted' and not settled:return False
    return True


def commit(db,unit,result):
    row,comparison,packet,proposal=context(db,unit)
    row=db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE',(row['id'],)).fetchone()
    # The durable unit receipt owns replay, including a replay after publication.
    if db.execute('SELECT receipt FROM units WHERE id=%s',(unit['id'],)).fetchone()['receipt'] is not None:
        result['replayed']=True;return
    if unit['input']['generation']!=comparison['generation']:
        result['superseded']=True;return
    if result.get('inputsChanged') or not inputs_current(db,comparison):
        await_inputs(db,row,unit,comparison);return
    if result.get('budgetExceeded'):
        block(db,row,unit,'interpretation_budget_exhausted',result['budgetExceeded']);return
    if result.get('validationFindings'):
        repairs=unit['input'].get('validationRepairs',0)
        if repairs>=2:
            block(db,row,unit,'reconciliation_response_invalid');return
        contract.queue(db,row,'repair_interpretation',packet,cycle=str(unit['id']),
            findings=result['validationFindings'],rawResponseBlob=result['rawResponseBlob'],
            validationRepairs=repairs+1,targets=unit['input'].get('targets',[]))
        return
    if result.get('formatFailure'):
        attempts=unit['input'].get('formatAttempts',0)+(unit['kind']=='format_interpretation')
        if attempts>=2:
            block(db,row,unit,'reconciliation_response_invalid');return
        contract.queue(db,row,'format_interpretation',packet,cycle=str(unit['id']),
            rawResponseBlob=result['rawResponseBlob'],formatAttempts=attempts,
            responseKind=result['responseKind'],targets=unit['input'].get('targets',[]),
            findings=unit['input'].get('findings',[]))
        return
    value=result['value']
    if not result['review']:
        identifier=stable_id(row['id'],unit['id'],'field-proposal')
        deps=contract.dependencies(value,result['graph'],packet)
        db.execute('''INSERT INTO reconciliation_proposals(id,interpretation_id,work_id,payload_blob,graph_blob,dependencies)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (identifier,row['id'],unit['id'],blobs.put(canonical(value)),blobs.put(canonical(result['graph'])),Jsonb(deps)))
        # Reviews refer to an immutable candidate revision; it becomes current
        # only after the whole scoped decision is independently accepted.
        db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
            VALUES(%s,%s,%s,%s,%s,'[]') ON CONFLICT DO NOTHING''',
            (identifier,row['id'],row['revision_id'],unit['id'],blobs.put(canonical(result['graph']))))
        db.execute('UPDATE interpretation_reconciliations SET active_proposal_id=%s WHERE interpretation_id=%s',
                   (identifier,row['id']))
        proposal=db.execute('SELECT * FROM reconciliation_proposals WHERE id=%s',(identifier,)).fetchone()
        prior=statuses(db,row,proposal)
        targets=sorted(t for t in deps if prior.get(t)!='accepted')
        # Every new proposal needs its own whole-decision receipt, even if unchanged checks are reused.
        if 'decision' not in targets:targets.append('decision')
        contract.queue(db,row,'review_interpretation',packet,targets=targets,cycle=str(unit['id']))
        audit(db,None,'interpretation.reconciliation_proposed',row['id'],
              {'workId':str(unit['id']),'proposalId':identifier,'requiredChecks':len(deps)})
        return
    if str(comparison['active_proposal_id'])!=str(proposal['id']):
        result['superseded']=True;return
    before=statuses(db,row,proposal)
    for check in value['checks']:
        db.execute('''INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,
            revision_id,work_id,status,evidence) VALUES(%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(interpretation_id,target,dependency_sha256) DO UPDATE
            SET revision_id=excluded.revision_id,work_id=excluded.work_id,status=excluded.status,evidence=excluded.evidence,
                created_at=now()''',
            (row['id'],check['target'],proposal['dependencies'][check['target']],proposal['id'],unit['id'],
             check['status'],Jsonb(check)))
    current=statuses(db,row,proposal)
    remaining=sorted(t for t in proposal['dependencies'] if current.get(t)!='accepted')
    advanced=sorted(t for t,v in current.items() if v=='accepted' and before.get(t)!='accepted')
    rejected=[c for c in value['checks'] if c['status']=='rejected']
    proposal_value=json.loads(blobs.read(proposal['payload_blob']))
    audit(db,None,'interpretation.review',row['id'],{'workId':str(unit['id']),'revisionId':str(proposal['id']),
        'checked':len(value['checks']),'complete':not remaining and proposal_value['outcome'] not in
        ('identity_review','evidence_required'),'progress':{'advanced':bool(advanced),
        'newlyVerified':len(advanced),'regressions':sum(v=='accepted' and current.get(t)!='accepted' for t,v in before.items()),
        'resolved':0},'protocol':contract.PROTOCOL,'ignoredChecks':result.get('ignoredChecks',[])})
    if remaining:
        if rejected:
            contract.queue(db,row,'repair_interpretation',packet,findings=rejected,cycle=str(unit['id']))
        else:
            batch=max(1,min(len(remaining),len(unit['input']['targets'])//2 if not advanced else len(remaining)))
            contract.queue(db,row,'review_interpretation',packet,targets=remaining[:batch],cycle=str(unit['id']))
        return
    value=proposal_value
    if value['outcome']=='evidence_required':
        requested=set(value['contextRequests'])-{a['id'] for a in packet['anchors']}
        if not requested:
            block(db,row,unit,'reconciliation_context_did_not_expand');return
        anchors={a['id']:a for blob in packet['reconciliation']['contextSources']
                 for a in json.loads(blobs.read(blob))['anchors'] if a['id'] in requested}
        if set(anchors)!=requested:
            block(db,row,unit,'reconciliation_original_context_missing');return
        packet['anchors']+=list(anchors.values());packet['targets']+=sorted(requested)
        for anchor in anchors.values():
            db.execute('INSERT INTO evidence_anchors VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                (anchor['id'],row['id'],anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
        from .interpretation_evidence import placements
        db.execute('UPDATE interpretation_units SET evidence_blob=%s,page_ids=%s WHERE id=%s',
                   (blobs.put(canonical(packet)),Jsonb(placements(db,row['version_id'],packet['anchors'])),row['id']))
        contract.queue(db,row,'repair_interpretation',packet,cycle=str(unit['id']));return
    if value['outcome']=='identity_review':
        from .interpretation import request_claim_recheck
        from .completion_policy import admit_recovery
        from .interpretation_budget import spent_root
        grouped={}
        for saved in comparison['input_snapshot']:
            grouped.setdefault(saved['interpretationId'],set()).add(saved['target'])
        spent={identifier for identifier in grouped if spent_root(db.execute(
            'SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone())}
        # A spent source cannot review anything; with no source left to ask,
        # settle now rather than wait on work that cannot run.
        if spent==set(grouped):
            block(db,row,unit,'reconciliation_sources_spent',{'sources':sorted(spent)});return
        plan=[{'targets':[s['target']],'evidence':[s['readingId']]} for s in comparison['input_snapshot']]
        if not admit_recovery(db,row,unit,packet,plan):return
        for identifier,targets in sorted(grouped.items()):
            if identifier in spent:continue
            request_claim_recheck(db,identifier,sorted(targets),
                'Independently checked source comparison requires identity review: '+value['reason'],
                str(row['id'])+':'+str(comparison['generation']),technical=True,identity=True)
        db.execute("UPDATE interpretation_reconciliations SET status='dependencies' WHERE interpretation_id=%s",(row['id'],))
        db.execute("UPDATE interpretation_units SET state='waiting_dependencies' WHERE id=%s",(row['id'],))
        return
    publish(db,row,comparison,packet,proposal,unit)


def publish(db,row,comparison,packet,proposal,unit):
    from .interpretation_publish import publish as project,protected_sql
    graph=json.loads(blobs.read(proposal['graph_blob']))
    value=json.loads(blobs.read(proposal['payload_blob']))
    deps=k.dependencies(graph,packet);checks=statuses(db,row,proposal)
    if not graph['claims'] or not all(checks.get(t)=='accepted' for t in proposal['dependencies']):
        block(db,row,unit,'reconciliation_unverified_resolution');return
    db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
        VALUES(%s,%s,%s,%s,%s,'[]') ON CONFLICT DO NOTHING''',
        (proposal['id'],row['id'],row['revision_id'],proposal['work_id'],proposal['graph_blob']))
    db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s',(proposal['id'],row['id']))
    row={**row,'revision_id':proposal['id']}
    project(db,row,graph,packet,checks,deps,unit['id'],set())
    outputs=db.execute('''SELECT DISTINCT f.id,p.target FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded AND NOT f.removed AND f.field=%s''',
        (row['id'],comparison['field'])).fetchall()
    if {f['target'] for f in outputs}!={'claim:'+c['id'] for c in value['claims']}:
        block(db,row,unit,'reconciliation_publication_incomplete');return
    db.execute(f'''UPDATE facts f SET superseded=true,ready=false WHERE id=ANY(%s::uuid[])
        AND NOT ({protected_sql()})''',(comparison['input_fact_ids'],))
    retained=db.execute('SELECT id FROM facts WHERE id=ANY(%s::uuid[]) AND ready AND NOT superseded AND NOT removed',
                        (comparison['input_fact_ids'],)).fetchall()
    ids=sorted({str(f['id']) for f in [*outputs,*retained]})
    rows=db.execute('''SELECT f.*,p.interpretation_id,p.target,p.revision_id AS publication_revision_id,p.dependency_sha256
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE f.id=ANY(%s::uuid[])''',(ids,)).fetchall()
    cache={};output_sha=contract.signature([contract.reading(db,f,cache)[0] for f in rows])
    snapshot=[{**item,'supersededByResolution':True} for item in comparison['input_snapshot']]
    db.execute('''UPDATE interpretation_reconciliations SET status='resolved',resolved_at=now(),outcome=%s,
        output_sha256=%s,output_fact_ids=%s,input_snapshot=%s WHERE interpretation_id=%s''',
        (value['outcome'],output_sha,Jsonb(ids),Jsonb(snapshot),row['id']))
    db.execute("""UPDATE interpretation_units SET state='complete',completed_at=now(),
        technical_blocker=NULL,blocked_at=NULL WHERE id=%s""",(row['id'],))
    audit(db,None,'interpretation.reconciliation_resolved',row['id'],
          {'workId':str(unit['id']),'proposalId':str(proposal['id']),'acceptedCoverage':True,
           'inputReadings':len(comparison['input_snapshot']),'outputFacts':len(ids)})


def recover(db,unit,code):
    from .recovery import should_replan
    if not should_replan(unit,code):return False
    row,_,packet,_=context(db,unit)
    targets=unit['input'].get('targets',[])
    if unit['kind']=='review_interpretation' and len(targets)>1:
        contract.queue(db,row,'review_interpretation',packet,targets=targets[:max(1,len(targets)//2)],cycle=str(unit['id']))
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',
                   (Jsonb({'replannedAfter':code,'acceptedCoverage':False}),unit['id']))
    else:block(db,row,unit,'bounded_reconciliation_failed',{'errorCode':code})
    return True


REFRESH_BATCH=16


def retire_replaced(db,version_id):
    """Keep replaced field resolutions as history, never fresh repair work.

    Exact successor receipts must account for an earlier comparison, and none
    of its outputs may still be live. Preserve graphs, checks, source readings
    and paid attempts; only retire unstarted work and its obsolete queue root.
    """
    from .interpretation import KINDS
    # Materialize output UUIDs before probing facts by primary key. A correlated
    # IN subquery made production scan every live fact for each comparison and
    # time out the source scheduler; the equivalent UUID array stays indexed.
    rows=db.execute('''WITH successors AS MATERIALIZED (
        SELECT DISTINCT r.subject_key,r.field,saved->>'interpretationId' predecessor
        FROM interpretation_reconciliations r CROSS JOIN LATERAL jsonb_array_elements(r.input_snapshot) saved
        WHERE r.version_id=%s AND r.protocol=%s AND r.status='resolved'
          AND saved->>'supersededByResolution'='true'
    ) SELECT i.id FROM interpretation_reconciliations r
        JOIN interpretation_units i ON i.id=r.interpretation_id
        JOIN successors s ON s.predecessor=i.id::text AND s.subject_key=r.subject_key AND s.field=r.field
        WHERE r.version_id=%s AND r.protocol=%s AND r.status='resolved' AND i.state<>'excluded'
          AND jsonb_array_length(r.output_fact_ids)>0
          AND NOT EXISTS(SELECT 1 FROM facts f
            WHERE f.id=ANY(ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(r.output_fact_ids)))
            AND NOT f.superseded AND NOT f.removed)
          AND NOT EXISTS(SELECT 1 FROM units u LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
            WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL
            AND (w.status='PENDING' OR EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)))
        ORDER BY i.ordinal LIMIT %s FOR UPDATE OF i SKIP LOCKED''',
        (version_id,contract.PROTOCOL,version_id,contract.PROTOCOL,REFRESH_BATCH)).fetchall()
    for row in rows:
        pending=db.execute('''SELECT u.id FROM units u WHERE u.input->>'rootId'=%s AND u.receipt IS NULL
            AND u.kind=ANY(%s) ORDER BY u.ordinal FOR UPDATE OF u''',(str(row['id']),list(KINDS))).fetchall()
        # Recheck after acquiring the unit lock: an enqueued worker may have
        # started since the root was selected. Never retire a running paid call.
        if pending and db.execute('''SELECT 1 FROM units u LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
            WHERE u.id=ANY(%s::uuid[]) AND (w.status='PENDING' OR EXISTS(
                SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)) LIMIT 1''',
            ([str(u['id']) for u in pending],)).fetchone():continue
        if pending:
            db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
                WHERE id=ANY(%s::uuid[]) AND receipt IS NULL''',
                (Jsonb({'replacedReconciliation':str(row['id']),'acceptedCoverage':False}),[str(u['id']) for u in pending]))
        db.execute("UPDATE interpretation_reconciliations SET status='superseded' WHERE interpretation_id=%s",(row['id'],))
        db.execute("""UPDATE interpretation_units SET state='excluded',technical_blocker=NULL,blocked_at=NULL,
            completed_at=coalesce(completed_at,now()) WHERE id=%s""",(row['id'],))
        audit(db,None,'interpretation.reconciliation_retired',row['id'],{
            'reason':'All outputs replaced by independently resolved successor comparisons',
            'retiredWorkIds':[str(u['id']) for u in pending],
            'candidateChanged':False,'nativeChecksChanged':False,'acceptedCoverage':False})


def refresh(db,version_id):
    """Dependent identity work and stale source inputs resume through ordinary admission."""
    from .interpretation import graph_for
    from .interpretation_publish import reconcile as reproject
    retire_replaced(db,version_id)
    rows=db.execute('''SELECT r.* FROM interpretation_reconciliations r JOIN interpretation_units i ON i.id=r.interpretation_id
        WHERE r.version_id=%s AND r.protocol=%s AND (r.status='dependencies'
            OR i.technical_blocker='reconciliation_inputs_changed') ORDER BY i.ordinal LIMIT %s FOR UPDATE OF r''',
        (version_id,contract.PROTOCOL,REFRESH_BATCH)).fetchall()
    # Comparisons share sources: republish each finished source once per pass
    # (2026-11-01 rehearsal: 38 Cabo comparisons republished one 28-page root 38 times, 450 s).
    republish=set()
    for comparison in rows:
        sources=[db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
                 for identifier in sorted({s['interpretationId'] for s in comparison['input_snapshot']})]
        # Wait only on source work that is still running; every running root
        # finishes or settles automatically. An excluded or missing source has
        # no reading left to compare and cannot hold the comparison open.
        if any(source and source['state'] not in ('complete','excluded') for source in sources):continue
        republish.update(str(source['id']) for source in sources if source and source['state']=='complete')
        db.execute("UPDATE interpretation_reconciliations SET status='superseded' WHERE interpretation_id=%s",(comparison['interpretation_id'],))
        db.execute("""UPDATE interpretation_units SET state='excluded',technical_blocker=NULL,blocked_at=NULL,
            completed_at=now() WHERE id=%s""",(comparison['interpretation_id'],))
        audit(db,None,'interpretation.reconciliation_superseded',comparison['interpretation_id'],{'sourceDependenciesChecked':True})
    for identifier in sorted(republish):
        reproject(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone(),force=True,restore=True)
