"""Qualification-only admission and ordinary reader replay for signed cliff placement."""
import os
from hashlib import sha256
from time import time

from fastapi import HTTPException
import httpx
from psycopg.types.json import Jsonb

from . import climb_assembly, guide_marked_delivery, reader_cliff_offer as offer_wire, source_imports
from .db import audit, connect, digest, foreground_unit
from .delivery import checked_json, token
from .guide_literal_offer import fresh, identifier
from .reader_delivery_capabilities import available, enabled

RECIPE = 'reader-signed-cliff-relation-v1'
NOTE = 'Photographed cliff placement requires independent review'


def fail(code):
    raise HTTPException(409,code)


def retained(db,version,key):
    return db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                      (version,offer_wire.UNIT,key)).fetchone()


def assert_authority(db,offer,cfg):
    guide_marked_delivery.active(db)
    guide_marked_delivery.allow_route(offer,cfg)
    guide_marked_delivery.allow_scope(db,offer,cfg)
    if not enabled():
        fail('guide_marked_cliff_reader_unavailable')


def current_proof(db,offer):
    if not fresh(offer['native']['startedAt'],int(time())):
        fail('guide_marked_cliff_offer_expired')
    if not db.execute('''SELECT 1 FROM versions v JOIN source_import_sections s ON s.version_id=v.id
         WHERE v.id=%s AND v.source_id=%s AND v.current AND v.sha256=%s AND v.original_blob=v.sha256
           AND s.section=%s AND s.inventory_id=%s''',(offer['editionId'],offer['sourceId'],offer['editionSha256'],
           offer['section'],offer['inventoryId'])).fetchone():
        fail('guide_marked_cliff_inventory_replaced')
    try:
        proof = offer_wire.inspect(db,offer['sourceId'],offer['editionId'],offer['section'],offer['receipt'],readonly=False)
        evidence = proof['sourceEvidence']
        photo = evidence['photograph']
        fitted = {**proof['field'],'cliffName':proof['cliff']['name'],'sourceSubjectId':proof['sourceSubjectId'],
                  'originalPhotoSha256':photo['sourceSha256'],'traceRequirementId':photo['traceRequirementId'],
                  'questionKey':evidence['questionKey']}
        offer_wire.need(fitted==offer['claim'],'native_cliff_claim_changed')
        return proof
    except (ValueError,TypeError,KeyError,AttributeError,OSError) as exc:
        raise HTTPException(409,'guide_marked_cliff_evidence_changed') from exc


def baseline_reader(db,offer):
    rows = db.execute('''SELECT input,basis FROM source_import_runs WHERE version_id=%s AND input->>'step'=%s
         AND input->>'reader'=%s AND input->>'sha256'=%s AND state IN ('completed','blocked')
         AND NOT input?'readerApproval' ORDER BY updated_at DESC LIMIT 2''',
         (offer['editionId'],'website:'+offer['section'],source_imports.reader_revision('application/zip'),
          offer['editionSha256'])).fetchall()
    if len(rows)!=1:
        fail('guide_marked_cliff_ordinary_reader_not_settled')
    return rows[0]


def admit(envelope,cfg):
    offer,key = offer_wire.checked_envelope(envelope,cfg[1])
    with connect() as db:
        guide_marked_delivery.allow_route(offer,cfg)
        guide_marked_delivery.allow_scope(db,offer,cfg)
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(offer['editionId']+offer['section'],))
        if prior:=retained(db,offer['editionId'],key):
            observed = replay(db,prior)
            if observed.get('receipt'):
                observed['ownerCliffPlacement'] = owner_placement(db,offer,observed['receipt'])
            return observed
        assert_authority(db,offer,cfg)
        if not {'markedPublicReview','markedCliffPlacement'}<=available():
            fail('guide_marked_cliff_owner_capability_unavailable')
        proof = current_proof(db,offer)
        if db.execute('''SELECT 1 FROM units WHERE version_id=%s AND kind=%s AND input#>>'{offer,inventoryId}'=%s
            AND input#>>'{proof,sourceSubjectId}'=%s LIMIT 1''',
            (offer['editionId'],offer_wire.UNIT,offer['inventoryId'],proof['sourceSubjectId'])).fetchone():
            fail('guide_marked_cliff_other_offer_already_bound')
        baseline = baseline_reader(db,offer)
        job = source_imports.submit(db,offer['editionId'],offer_wire.STEP+key,section=offer['section'],offerKey=key)
        response = {'offerKey':key,'state':'queued','reason':None,'jobId':job}
        unit = foreground_unit(db,offer['editionId'],offer_wire.UNIT,key,{'offer':offer,'proof':proof,'base':baseline,
                                    'response':response})
        audit(db,None,'guide_marked.cliff_offer_recorded',unit,{'offerKey':key,'subjectId':proof['sourceSubjectId'],
              'attemptId':offer['native']['attemptId'],'jobKey':offer['jobKey']})
        return response


def replay(db,unit):
    response = unit['input']['response']
    job = db.execute('SELECT state,outcome,due_at FROM source_import_runs WHERE id=%s',(response['jobId'],)).fetchone()
    if not job:
        return {**response,'replay':True}
    status = job['outcome'] or {}
    observed = dict(response,replay=True,jobState=job['state'],jobReason=guide_marked_delivery.status_code(status.get('reason')))
    if job['due_at']:
        observed['jobDueAt'] = int(job['due_at'].timestamp())
    if unit.get('receipt'):
        observed['receipt'] = unit['receipt']
    if status.get('retryBudgetExhausted'):
        observed['retryBudgetExhausted'] = True
    if isinstance(status.get('ordinaryErrors'),list):
        observed['ordinaryErrors'] = status['ordinaryErrors'][:12]
        observed['additionalOrdinaryErrors'] = max(0,len(status['ordinaryErrors'])-12)
    return observed


def owner_placement(db,offer,receipt):
    from .guide_marked_publication import snapshot
    held = {'state':'unconfirmed'}
    row = db.execute('''SELECT climb_id,payload FROM climb_outbox WHERE source_id=%s AND version_id=%s AND id=%s
          AND state='delivered' AND payload_sha256=%s AND payload->>'revisionId'=%s''',
          (offer['sourceId'],offer['editionId'],receipt['deliveryId'],receipt['payloadSha256'],receipt['revisionId'])).fetchone()
    if not row:
        return held
    roots = [record for record in row['payload']['records'] if record['id']==row['climb_id']]
    if len(roots)!=1:
        return held
    expected = roots[0]['fields']['climb']['rockId']
    try:
        owner = snapshot(offer['sourceId'])
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError,RuntimeError,OSError):
        return held
    heads = [head for head in owner.get('heads',()) if head.get('climb_id')==row['climb_id']]
    states = [state for state in owner.get('records',()) if state['record']['id']==row['climb_id']]
    if len(heads)!=1:
        return held
    head, = heads
    output = {'currentOwnerRevisionId':head['revision_id']}
    if head['operation']=='WITHDRAW':
        return {'state':'withdrawn',**output}
    if head['revision_id']!=receipt['revisionId']:
        return {'state':'replaced',**output}
    if head['operation']!='UPSERT' or len(states)!=1:
        return held
    record = states[0]['record']
    if (record.get('parentId'),(record.get('climb') or {}).get('rockId'))!=(expected,expected):
        return {'state':'accepted_not_displayed',**output}
    marks = (record.get('verification') or {}).get('unverified',())
    matching = [mark for mark in marks if (mark.get('field'),mark.get('key'))==('climb','rockId')]
    label = ('displayed_marked' if any(offer['sourceId'] in mark.get('sourceIds',()) for mark in matching)
             else 'displayed_other_mark' if matching else 'displayed_unmarked')
    return {'state':label,'effectiveCliffId':expected,**output}


def process(job):
    from . import source_readers
    key = job['input']['offerKey']
    try:
        with connect() as db:
            unit = retained(db,job['version_id'],key)
            if not unit or unit['input']['response']['jobId']!=str(job['id']):
                fail('guide_marked_cliff_job_binding_invalid')
            data = unit['input']
            offer = data['offer']
            assert_authority(db,offer,guide_marked_delivery.grant())
            if key!=digest(offer) or job['input']['step']!=offer_wire.STEP+key:
                fail('guide_marked_cliff_job_binding_invalid')
            if delivered:=owner_receipt(db,job['version_id'],unit['id']):
                return 'completed',{'reason':'guide_marked_cliff_owner_acknowledged',**delivered}
            if current_proof(db,offer)!=data['proof'] or baseline_reader(db,offer)!=data['base']:
                fail('guide_marked_cliff_evidence_changed')
            if not {'markedPublicReview','markedCliffPlacement'}<=available():
                return 'waiting',{'reason':'guide_marked_cliff_owner_capability_unavailable','retryOn':'service_recovery'}
        ordinary = {**job,'basis':data['base']['basis'],
                    'input':{**data['base']['input'],'markedCliffPlacement':{'proof':data['proof'],'unitId':str(unit['id'])}}}
        status,outcome = source_readers.run(ordinary)
        with connect() as db:
            if delivered:=owner_receipt(db,job['version_id'],unit['id']):
                return 'completed',{'reason':'guide_marked_cliff_owner_acknowledged',**delivered}
        return status,outcome
    except HTTPException as error:
        return 'blocked',{'reason':error.detail}


def owner_receipt(db,version,unit):
    rows = db.execute('''SELECT o.*,f.delivery_revision_id
         FROM facts f JOIN climb_outbox o ON o.version_id=f.version_id AND o.state IN ('delivered','waiting','pending')
         WHERE f.version_id=%s AND f.unit_id=%s AND f.field='subject_relation' AND EXISTS (
           SELECT 1 FROM jsonb_array_elements(o.payload->'records') r WHERE r->>'id'=o.climb_id AND EXISTS (
             SELECT 1 FROM jsonb_array_elements(coalesce(r->'unverified','[]')) m
             WHERE m->>'field'='climb' AND m->>'key'='rockId' AND m->'evidenceIds' ? f.delivery_revision_id::text))
         ORDER BY o.revision DESC LIMIT 2''',(version,unit)).fetchall()
    if not rows:
        return None
    if len(rows)!=1:
        fail('guide_marked_cliff_receipt_ambiguous')
    row, = rows
    if not row['receipt']:
        # A previous POST may have succeeded. Look up that exact payload only.
        origin = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN'].rstrip('/')
        with httpx.Client(timeout=8,follow_redirects=False) as client:
            reply = client.get(origin+'/v1/climbing/climb-deliveries/'+str(row['id'])+'/receipt',
                params={'payloadSha256':row['payload_sha256']},
                headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')})
        if reply.status_code==404:
            return None
        receipt = checked_json(reply)
        climb_assembly.accepted(db,row,receipt)
        row['receipt'] = receipt
    receipt = row['receipt']
    if ((receipt.get('idempotencyKey'),receipt.get('payloadSha256'),receipt.get('revisionId'))!=
            (str(row['id']),row['payload_sha256'],row['payload']['revisionId'])):
        fail('guide_marked_cliff_owner_receipt_changed')
    result = {'deliveryId':str(row['id']),'revisionId':receipt['revisionId'],'payloadSha256':row['payload_sha256'],
              'factRevisionId':str(row['delivery_revision_id'])}
    if identifier(receipt.get('id')):
        result['receiptId'] = receipt['id']
    if db.execute('UPDATE units SET receipt=%s WHERE id=%s AND receipt IS NULL RETURNING id',(Jsonb(result),unit)).fetchone():
        audit(db,None,'guide_marked.cliff_owner_acknowledged',unit,result)
    return result


def stage(db,version,selection,context,sector_id,inventory,plates,entities,archive_for,counts):
    """Materialize exactly the signed relation through the existing revision and approval model."""
    from . import semantics
    from .db import stable_id
    from .web_sector_reading import normalized
    from foreground_verified_text import register_entities
    from foreground_website_rows import RECIPE as WEBSITE_RECIPE, fields_for, parent_relation
    from website_photo_sources import register_photo

    unit = db.execute('SELECT id,input FROM units WHERE id=%s AND version_id=%s AND kind=%s',
                      (selection['unitId'],version['id'],offer_wire.UNIT)).fetchone()
    if not unit or unit['input']['proof']!=selection['proof']:
        fail('guide_marked_cliff_stage_unit_changed')
    stored = unit['input']
    assert_authority(db,stored['offer'],guide_marked_delivery.grant())
    if not fresh(stored['offer']['native']['startedAt'],int(time())):
        fail('guide_marked_cliff_offer_expired')
    scoped = stored['proof']
    subject = scoped['sourceSubjectId']
    photo = scoped['sourceEvidence']['photograph']
    scope = scoped['scope']
    if (str(version['id']),str(version['source_id']),version['sha256'])!=(scope['editionId'],scope['sourceId'],scope['editionSha256']):
        fail('guide_marked_cliff_stage_version_changed')
    rows = [row for row in inventory if row.get('subjectId')==subject and
            (row.get('number'),row.get('name'),row.get('place'))==(scope['number'],scope['name'],scope['place'])]
    if not context or not sector_id or len(rows)!=1 or subject not in entities or entities[subject]['kind']!='route':
        fail('guide_marked_cliff_stage_subject_unavailable')
    matches = [view for view in rows[0]['appearances'] if view.get('trace')=='verified' and
               view.get('traceRequirementId')==photo['traceRequirementId'] and view.get('originalSha256')==photo['sourceSha256'] and
               (view.get('panel') or {}).get('panelBox')==photo['panelBox'] and
               (view.get('panel') or {}).get('heading',{}).get('text')==scoped['cliff']['name']]
    if len(matches)!=1 or any(row['publisherRecord']['sourceSectorId']!=sector_id for row in scoped['sourceEvidence']['publisherRows']):
        fail('guide_marked_cliff_stage_trace_changed')
    view, = matches
    plate = plates.get(view['slot'])
    if not plate or plate['original']['original']!=photo['sourceSha256'] or plate['original']['url']!=photo['sourceUrl']:
        fail('guide_marked_cliff_stage_original_changed')
    title = scoped['cliff']['name']
    sector = context['sector']
    name_key = normalized(title)
    same = {cliff['sourceSubjectId']:cliff for cliff in [context.get('mainCliff'),*context['rocks'].values(),
            *context['captionedBoulders'].values()] if cliff and normalized(cliff['name'] or '')==name_key}
    if len(same)>1 or any(cliff['kind']!='cliff' or cliff['parent_key']!=sector['key'] for cliff in same.values()):
        fail('guide_marked_cliff_identity_ambiguous')
    if rows[0].get('rock') and rows[0]['rock'].get('sourceSubjectId') not in same:
        fail('guide_marked_cliff_already_has_another_parent')
    if rows[0].get('rock'):
        fail('guide_marked_cliff_already_verified')
    page,photo_unit = register_photo(db,version,archive_for(plate),plate)
    x,y,x1,y1 = photo['heading']['box']
    w,h = photo['pixels']
    cite = semantics.citation(page,title,{'x':x/w,'y':y/h,'width':(x1-x)/w,'height':(y1-y)/h})
    cite['locator'].update(markedCliffOfferKey=unit['input']['response']['offerKey'],sourceOriginalSha256=photo['sourceSha256'],
                           sourcePublisherRows=scoped['sourceEvidence']['publisherRows'],
                           traceRequirementId=photo['traceRequirementId'],number=scope['number'])
    if same:
        cliff, = same.values()
    else:
        key = stable_id(version['id'],WEBSITE_RECIPE,'cliff',sector_id,name_key)
        cliff = {'key':key,'kind':'cliff','name':title,'label':'','parent_key':sector['key'],
                 'path':['cliff',sector_id],'citation':cite}
        cliff['sourceSubjectId'] = register_entities(db,{'entities':[cliff]},version)[key]
        fields_for(db,version,photo_unit,cliff,cliff['sourceSubjectId'],cite,
                   {'name':title,'subject_relation':parent_relation(sector)},counts)
    return record_relation(db,version,unit['id'],page,entities[subject],subject,cliff,cite,
                           recipe=RECIPE,note=NOTE,expected_original=photo['sourceSha256'])


def record_relation(db,version,unit_id,page,entity,subject,cliff,cite,*,recipe,note,expected_original):
    from . import blobs, fact_revisions, place_positions
    from .db import stable_id
    from foreground_website_rows import RECIPE as WEBSITE_RECIPE, parent_relation

    value = parent_relation(cliff)
    cite['evidenceSha256'] = digest({k:v for k,v in cite.items() if k!='evidenceSha256'})
    fact_id = stable_id(version['id'],recipe,unit_id,subject)
    choice_key = fact_revisions.observation_id(db,str(version['source_id']),subject,WEBSITE_RECIPE+':subject_relation')
    observed = db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
    if not observed:
        observed = db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
             field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe,verification_note)
             VALUES(%s,%s,%s,%s,%s,'route',%s,'subject_relation',%s,%s,%s,%s,true,true,%s,%s) RETURNING *''',
             (fact_id,version['id'],page['id'],unit_id,entity['key'],entity['name'],Jsonb(value),Jsonb(cite),
              digest([fact_id,value,cite]),cite['evidenceSha256'],recipe,note)).fetchone()
        fact_revisions.materialize(db,observed,subject_id=subject,observation=choice_key,visibility='MEMBERS')
        observed = db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
    if (observed['value']!=value or observed['citation']!=cite or not observed['uncertain'] or
            observed['recipe']!=recipe or sha256(blobs.read(expected_original)).hexdigest()!=expected_original):
        fail('guide_marked_cliff_approval_evidence_changed')
    place_positions.deliver(db,version,[observed],note,request_assembly=False)
    return subject


def check_approval(db,version,fact):
    from . import blobs
    loc = fact['citation']['locator']
    unit = retained(db,version['id'],loc.get('markedCliffOfferKey'))
    if not unit:
        fail('guide_marked_cliff_approval_unit_unavailable')
    data = unit['input']
    protected = data['proof']
    photo = protected['sourceEvidence']['photograph']
    assert_authority(db,data['offer'],guide_marked_delivery.grant())
    if not fresh(data['offer']['native']['startedAt'],int(time())):
        fail('guide_marked_cliff_offer_expired')
    if (fact.get('field')!='subject_relation' or fact.get('uncertain') is not True or fact.get('verificationNote')!=NOTE or
            fact['sourceSubjectId']!=protected['sourceSubjectId'] or version['sha256']!=protected['scope']['editionSha256'] or
            fact['citation']['sourceText']!=protected['cliff']['name'] or loc.get('traceRequirementId')!=photo['traceRequirementId'] or
            loc.get('sourcePublisherRows')!=protected['sourceEvidence']['publisherRows']):
        fail('guide_marked_cliff_approval_evidence_changed')
    trace = db.execute('''SELECT input,receipt,state FROM climb_requirements WHERE version_id=%s AND id=%s
        AND kind='source_appearance_trace' ''',(version['id'],photo['traceRequirementId'])).fetchone()
    cliff = db.execute('''SELECT e.name,e.kind FROM source_entity_bindings s JOIN entities e ON e.key=s.entity_key
         WHERE s.source_subject_id=%s AND e.version_id=%s LIMIT 2''',
         (fact['value']['targetSourceSubjectId'],version['id'])).fetchall()
    if (not trace or trace['state']!='verified' or (trace.get('receipt') or {}).get('geometrySha256')!=photo['traceGeometrySha256'] or
            trace['input'].get('subjectId')!=protected['sourceSubjectId'] or len(cliff)!=1 or
            cliff[0]['kind']!='cliff' or cliff[0]['name']!=protected['cliff']['name'] or
            sha256(blobs.read(photo['sourceSha256'])).hexdigest()!=photo['sourceSha256']):
        fail('guide_marked_cliff_approval_evidence_changed')
