"""Settle a text-only PDF publication using its current receipt and whole-source assessments."""
from collections import defaultdict
import json
import subprocess
import time

from . import climb_assembly, climb_assessment, climb_omission_evidence, climb_pdf_resume, climb_requirements
from . import operation_modes
from .db import connect, digest, stable_id
from .fact_revisions import wire_digest


SECTION = 'numbered PDF'
STEP = 'publication:' + SECTION
ELEMENTS = frozenset(('photograph', 'line', 'location'))


def inventory(db, job):
    """A closed text inventory is eligible for this readback; other PDFs use their visual gates."""
    data = job['input']
    version = db.execute("""SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND v.media_type='application/pdf' AND s.retired_at IS NULL""",
        (job['version_id'],)).fetchone()
    if not version or data['sha256']!=version['sha256'] or not operation_modes.automatic(db):
        return None
    result = db.execute("""SELECT u.input FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
        WHERE s.version_id=%s AND s.section=%s AND u.version_id=s.version_id AND u.kind='source_entry_inventory'""",
        (version['id'],SECTION)).fetchone()
    if not result:
        return None
    value=result['input']
    entries=value['entries']
    if not entries or not all((e.get('source') or {}).get('table') and not e.get('appearances') for e in entries):
        return None
    return version,value


def by_key(rows, key):
    indexed = defaultdict(list)
    for row in rows:
        indexed[row[key]].append(row)
    return indexed


def sole(rows):
    return rows[0] if len(rows)==1 else None


def current_delivery(row, version, head):
    """The authenticated snapshot head names the same immutable receipt already read from the owner."""
    if not row or not head or row['assembly_state']!='ready':
        return False
    payload,receipt=row['payload'],row['receipt'] or {}
    source,edition=str(version['source_id']),str(version['id'])
    fields=('climbId','revisionId','revision','operation','idempotencyKey')
    return (head.get('operation')==payload.get('operation')=='UPSERT'
            and head.get('climb_id')==payload.get('climbId')==row['climb_id']
            and head.get('revision_id')==payload.get('revisionId')
            and str(head.get('revision'))==str(payload.get('revision'))==str(row['revision'])
            and (payload.get('sourceId'),payload.get('sourceDocumentId'),payload.get('sourceSha256'))==(source,edition,version['sha256'])
            and payload.get('idempotencyKey')==str(row['id'])
            and receipt.get('contract')=='rocksuite.climb-receipt.v1' and receipt.get('schemaVersion')==1 and receipt.get('id')
            and all(k in payload and receipt.get(k)==payload[k] for k in fields)
            and receipt.get('payloadSha256')==row['payload_sha256']==wire_digest(payload)
            and payload.get('sources')==[{'sourceDocumentId':edition,'sha256':version['sha256']}]
            and payload['assembly'].get('humanReview')!='REQUIRED')


def owner_branch(states, payload, head, entry):
    """Read the owner's public root and exact source contributions, including its access assessment."""
    source,cid=payload['sourceId'],payload['climbId']
    records={item['id']:item for item in payload['records']}
    if len(records)!=len(payload['records']) or set(records)-{cid}!=set(head['context_ids']) or cid not in records:
        return None
    root=records[cid]['fields']
    details=root.get('climb') or {}
    expected={cid:'PROBLEM',details.get('rockId'):'BOULDER',details.get('sectorId'):'SECTOR',
              details.get('areaId'):'AREA',details.get('regionId'):'REGION'}
    if None in expected or len(expected)!=5 or expected.keys()!=records.keys() or details.get('ownership')!='ROCK':
        return None
    for identifier,kind in expected.items():
        delivered=records[identifier]
        fields=delivered['fields']
        state=sole(states[identifier])
        if not state or fields['kind']!=kind or delivered.get('unverified') or state.get('pendingReview'):
            return None
        live=state['record']
        if (live['kind'],live['parentId'],live['name'],live['visibility'])!=(kind,fields['parentId'],fields['name'],'PUBLIC') or live['stage']=='ARCHIVED':
            return None
        if kind=='REGION' and fields.get('generated'):
            # The generated organizational parent may accrue source aliases from
            # other verified siblings after this particular receipt.
            continue
        claim=climb_pdf_resume.contribution(state,source,delivered,exact=identifier==cid)
        if (not claim or claim['fields']!=fields or set(claim['claimIds'])!=set(delivered['evidenceIds'])
                or claim.get('unverified')):
            return None
        if kind in ('SECTOR','AREA') and live.get('container')!=fields.get('container'):
            return None
        if kind in ('PROBLEM','BOULDER') and (live.get('media') or live.get('spatial',{}).get('point')):
            return None
        if kind=='PROBLEM' and any(live.get(k)!=fields.get(k) for k in ('climb','description','printedLabel','characteristics')):
            return None
    root_source=[s['subjectId'] for s in root['sources'] if s['sourceId']==source]
    rock=records[details['rockId']]['fields']
    if (root_source!=[entry['subjectId']] or root['name']!=entry['name'] or root.get('printedLabel')!=entry['number']
            or root.get('media') or rock.get('media') or details.get('drawings') or details.get('processing')
            or root['spatial'].get('point') or rock['spatial'].get('point')
            or not details.get('locationHint') or not root.get('grade')):
        return None
    return details,records[details['sectorId']],records[details['areaId']]


def approved(used, candidate, payload):
    authorities = {str(r['request_id']): {'requestId':str(r['request_id']), 'authorizationId':str(r['authorization_id']),
        'actorId':str(r['actor_id']), 'payloadSha256':r['payload_sha256'], 'kind':'SYSTEM' if r['automatic'] else 'HUMAN'}
        for r in used}
    actual=payload['approvals']
    return (bool(used) and sorted(str(r['revision_id']) for r in used)==candidate['evidenceRevisionIds']
            and len(actual)==len(authorities) and all(authorities.get(a['requestId'])==a for a in actual))


class Proof:
    """Revalidate both ordinary assessment stages and the exact fulfilled requirements they share."""
    def __init__(self,db,version,pointer,pages):
        from lettered_pdf_absence import assess
        self.assess=assess
        self.version=version
        self.digest=pointer['sha256']
        self.manifest=climb_omission_evidence.manifest(pages)
        self.slices=[climb_omission_evidence.evidence(batch) for batch in climb_omission_evidence.batches(pages)]
        self.evidence=db.execute('SELECT input FROM units WHERE id=%s AND version_id=%s',
                                 (pointer['id'],version['id'])).fetchone()['input']['proof']
        units=db.execute("""SELECT id,kind,input_key,input,receipt FROM units WHERE version_id=%s
            AND kind IN ('climb_assess','climb_verify_absence') AND input->>'sourceScopeSha256'=%s""",
            (version['id'],self.digest)).fetchall()
        self.units=by_key(units,'input_key')
        self.verified={str(u['id']):u for u in units if u['kind']=='climb_verify_absence'}
        self.requirements={str(row['id']):row for row in db.execute("""SELECT id,kind,state,receipt,work_ids FROM climb_requirements
            WHERE version_id=%s AND kind=ANY(%s)""",(version['id'],
            [f'omission:{element}' for element in (*ELEMENTS,'guidebook_map','sector_access')]))}

    def fulfilled(self, target, element, inputs, receipt, units=()):
        key,_=climb_requirements.identity(self.version['id'],target,'omission:'+element,inputs)
        row=self.requirements.get(key)
        return (row and row['state']=='absent' and row['receipt']==receipt
                and set(units)<=set(str(w) for w in row['work_ids']))

    def absence(self,target,element,claim):
        edition,sha=str(self.version['id']),self.version['sha256']
        check=self.verified.get(claim.get('assessmentId'))
        if not check or (claim.get('sourceDocumentId'),claim.get('sourceSha256'))!=(edition,sha):
            return False
        receipts=[]
        chosen=check['input']['dependencySha256']
        for index,(evidence,images) in enumerate(self.slices):
            policy=climb_omission_evidence.POLICY
            key=stable_id(policy,self.version['id'],target,element,chosen,index)
            pair=self.units[key]
            if len(pair)!=2:
                return False
            assessed=sole([u for u in pair if u['kind']=='climb_assess'])
            checked=sole([u for u in pair if u['kind']=='climb_verify_absence'])
            if not assessed or not checked:
                return False
            first,second=assessed['input'],checked['input']
            if (first['dependencySha256']!=chosen or first['climb']['id']!=target or first['elements']!=[element]
                    or first['evidence']!=evidence or first['images']!=images or first['scopeManifest']!=self.manifest):
                return False
            evidence_sha=wire_digest(evidence)
            for unit,verification in ((assessed,False),(checked,True)):
                expected=self.assess(unit,self.evidence,sha)
                if not expected or unit['receipt']!={**expected,'dependencySha256':chosen,
                        'evidenceSha256':evidence_sha,'absenceVerified':verification}:
                    return False
            first_reading=assessed['receipt']['assessments']
            if second!={**first,'proposal':first_reading} or checked['receipt']['assessments']!=first_reading:
                return False
            requirement_input={'question':{'policy':policy,'element':element,'dependencySha256':chosen},'slice':evidence_sha}
            receipt={'verificationId':str(checked['id']),'evidenceSha256':evidence_sha,'assessment':first_reading[0]}
            if not self.fulfilled(target,element,requirement_input,receipt,[str(assessed['id']),str(checked['id'])]):
                return False
            receipts.append(checked['receipt'])
        return (bool(receipts) and str(checked['id'])==claim['assessmentId'] and wire_digest(receipts)==claim['evidenceSha256']
                and '\n'.join(r['assessments'][0]['reason'] for r in receipts)[:2000]==claim['reason'])


def unsettled_requirements(db,version,resources,subjects):
    generation=climb_requirements.current_generation_sql()
    return db.execute(f"""SELECT 1 FROM climb_requirements r
        WHERE r.version_id=%s AND (
          r.kind LIKE 'source_appearance_%%' OR r.kind='approach-routing'
          OR r.state NOT IN ('verified','absent') AND (
            r.resource_key=ANY(%s) OR r.input->>'subjectId'=ANY(%s)
            OR EXISTS (SELECT 1 FROM climb_dependencies d JOIN climb_work w ON w.id=d.work_id
              WHERE w.version_id=r.version_id AND w.subject_id::text=ANY(%s)
              AND d.requirement_id=r.id AND d.blocking AND d.generation={generation})))
          LIMIT 1""",(version['id'],sorted(resources),sorted(subjects),sorted(subjects))).fetchone()


def projected_grades(grades):
    helper=climb_assembly.BUNDLE.with_name('pdf-grade-projection.mjs')
    try:
        result=subprocess.run(['node','--max-old-space-size=96',str(helper)],input=json.dumps(grades).encode(),
                              capture_output=True,timeout=10,check=True)
    except (OSError,subprocess.TimeoutExpired,subprocess.CalledProcessError) as error:
        raise RuntimeError('pdf_owner_grade_projection_unavailable') from error
    return json.loads(result.stdout)


def archived_original(db,version):
    stored=db.execute('SELECT receipt FROM source_copy_receipts WHERE version_id=%s',(version['id'],)).fetchone()
    if not stored:
        return False
    receipt=stored['receipt']
    sha=version['sha256']
    body={key:value for key,value in receipt.items() if key!='receiptSha256'}
    return (receipt.get('sourceDocumentId')==str(version['id']) and receipt.get('sha256')==sha
            and receipt.get('objectKey')==f'source-copies/objects/{sha}' and type(receipt.get('sizeBytes')) is int
            and receipt['sizeBytes']>0 and receipt.get('receiptSha256')==digest(body))


def verify(db,version,inventory_value,owner,expected,reader):
    from lettered_pdf_absence import ACCESS, MAX_ROWS, scope, sector_access_omission
    entries=inventory_value['entries']
    counts={'identified':len(entries),'received':len(owner['imports']),
            'complete':sum(i['complete'] for i in owner['imports']),'allViewsChecked':0}
    ids={e.get('climbId') for e in entries}
    if (not expected or inventory_value['stage']!=3 or inventory_value['unresolved']
            or inventory_value['basis']!=digest([version['sha256'],reader]) or not 1<=len(entries)<=MAX_ROWS
            or len(ids)!=len(entries) or len(set(expected))!=len(expected) or ids!=set(expected)
            or len({e.get('subjectId') for e in entries})!=len(entries)
            or any(not e.get('climbId') or not e.get('subjectId') or not e.get('rock') or e.get('missing')
                   or e.get('sourceHolds') or e.get('assemblyErrors') or e.get('pendingWork') for e in entries)):
        return counts,'pdf_source_inventory_unsettled'
    imports=by_key(owner['imports'],'id')
    if owner.get('sourceId')!=str(version['source_id']) or imports.keys()!=ids or any(len(group)!=1 for group in imports.values()):
        return counts,'pdf_owner_inventory_changed'
    counts.update(pendingClimbIds=sorted(ids),awaitingVerification=len(ids))
    if not archived_original(db,version):
        return counts,'pdf_source_archive_receipt_unconfirmed'
    heads=by_key(owner['heads'],'climb_id')
    states=by_key([{'id':s['record']['id'],**s} for s in owner['records']],'id')
    deliveries=by_key(db.execute("""SELECT o.id,o.climb_id,o.revision,o.payload,o.payload_sha256,o.receipt,
            a.candidate,a.state assembly_state FROM climb_outbox o
        JOIN climb_assemblies a ON a.id=o.assembly_id AND a.version_id=o.version_id AND a.climb_id=o.climb_id
        WHERE o.version_id=%s AND o.source_id=%s AND o.state='delivered' AND o.climb_id=ANY(%s)
        AND o.payload->>'revisionId'=ANY(%s)""",(version['id'],version['source_id'],sorted(ids),
              [v['revision_id'] for values in heads.values() for v in values])).fetchall(),'climb_id')
    reviewed=climb_assembly.approved_rows(db,version['id'])
    subjects={r['payload']['sourceSubjectId'] for r in reviewed}
    if not subjects or not climb_assembly.processing_gate(db,version['id'],sorted(subjects)):
        return counts,'pdf_source_approvals_or_review_unsettled'
    read_subjects=set()
    proof=None
    checked_access={}
    checked_maps={}
    source_grades=[]
    owner_grades=[]
    resources=set()
    for entry in entries:
        cid=entry['climbId']
        row,head=sole(deliveries[cid]),sole(heads[cid])
        if not current_delivery(row,version,head):
            return counts,'pdf_current_owner_receipt_unconfirmed'
        payload,candidate=row['payload'],row['candidate']
        if (candidate.get('errors') or candidate.get('pendingWork') or candidate.get('subjectId')!=entry['subjectId']
                or not candidate.get('_letteredTextOnly') or not candidate.get('_foreground')):
            return counts,'pdf_source_assembly_unsettled'
        used=[r for r in reviewed if r['payload']['sourceSubjectId'] in candidate['dependencies']]
        if not approved(used,candidate,payload):
            return counts,'pdf_source_approvals_or_review_unsettled'
        read_subjects.update(r['payload']['sourceSubjectId'] for r in used)
        resources.update(r['id'] for r in payload['records'])
        branch=owner_branch(states,payload,head,entry)
        if not branch:
            return counts,'pdf_owner_source_projection_changed'
        details,sector,area=branch
        source_grades.append(next(r['fields']['grade'] for r in payload['records'] if r['id']==cid))
        owner_grades.append(sole(states[cid])['record'].get('grade'))
        scoped=scope(db,version,candidate,ACCESS)
        if not scoped:
            return counts,'pdf_whole_source_access_unverified'
        pointer=candidate['_letteredTextOnly']
        if proof is None:
            proof=Proof(db,version,pointer,scoped[1])
        if proof.digest!=scoped[0]:
            return counts,'pdf_whole_source_evidence_changed'
        omissions={claim['element']:claim for claim in details['omissions']}
        if (len(details['omissions'])!=len(ELEMENTS) or omissions.keys()!=ELEMENTS
                or details['omissions']!=entry.get('sourceOmissions')):
            return counts,'pdf_source_modality_unverified'
        assessment_ids=payload['assembly']['assessmentIds']
        photo,location,line=(omissions[key] for key in ('photograph','location','line'))
        if (not all(o['assessmentId'] in assessment_ids for o in (photo,location,line))
                or not proof.absence(cid,'photograph',photo) or not proof.absence(cid,'location',location)
                or climb_assessment.derived_line(None,version,candidate,photo,plan=False)!=line):
            return counts,'pdf_source_modality_unverified'
        derived={'derivedFrom':'photograph','assessmentId':photo['assessmentId'],'evidenceSha256':photo['evidenceSha256']}
        if not proof.fulfilled(cid,'line',derived,{**derived,'derived':True}):
            return counts,'pdf_source_modality_unverified'
        access=sector['fields']['container']['access'].get('sourceOmission')
        if sector['id'] not in checked_access:
            checked_access[sector['id']]=sector_access_omission(db,version,candidate,owner,plan=False)
        if (not access or checked_access[sector['id']]!=access or access['wholeSourceEvidenceSha256']!=proof.digest
                or access['assessment']['assessmentId'] not in assessment_ids
                or not proof.absence(sector['id'],ACCESS,access['assessment'])):
            return counts,'pdf_whole_source_access_unverified'
        for record in (sector,area):
            maps=record['fields']['container']['guideMaps']
            if maps['status']!='ABSENT' or maps['assessment']['assessmentId'] not in assessment_ids:
                return counts,'pdf_source_map_unverified'
            context=record['id'],maps['assessment']['assessmentId']
            if context not in checked_maps:
                checked_maps[context]=proof.absence(record['id'],'guidebook_map',maps['assessment'])
            if not checked_maps[context]:
                return counts,'pdf_source_map_unverified'
    if subjects!=read_subjects:
        return counts,'pdf_source_approvals_or_review_unsettled'
    if unsettled_requirements(db,version,resources|subjects,subjects):
        return counts,'pdf_source_requirements_unsettled'
    if projected_grades(source_grades)!=owner_grades:
        return counts,'pdf_owner_source_grade_changed'
    return {**counts,'sourceCoverage':'verified_whole_pdf','sourceCoverageClimbs':len(ids),'awaitingVerification':0,
            'pendingClimbIds':[],'publication':'no_source_appearances_to_compare'},None


def publication(job):
    """Ordinary source publication dispatch; None leaves the normal visual path in charge."""
    from .source_imports import submit
    with connect() as db:
        current=inventory(db,job)
    if not current:
        return None
    version,_=current
    previous=job.get('outcome') or {}
    first=job['input']['step']=='pdf_publication'
    deadline=previous.get('deadlineUnix',time.time()+48*3600)
    if first and time.time()>=deadline:
        return 'blocked',{**previous,'reason':'receiver_publication_deadline','retryOn':'publication_change'}
    owner=climb_assembly.snapshot(str(version['source_id']))
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        current=inventory(db,job)
        if not current:
            return 'blocked',{'reason':'pdf_source_coverage_changed','retryOn':'source_or_reader_change'}
        version,inventory_value=current
        expected=job['input'].get('expectedClimbIds') if first else expected_receipts(db,job)
        outcome,hold=verify(db,version,inventory_value,owner,expected,job['input']['reader'])
        climb_assembly.reconcile_inventory(db,version,owner,publication_job=job.get('id'))
        if not hold:
            if first:
                submit(db,version['id'],STEP,section=SECTION)
            return 'completed',outcome
    if not first:
        return 'blocked',{**outcome,'reason':hold,'retryOn':'publication_comparison'}
    return 'waiting',{**outcome,'reason':'receiver_publication_pending','sourceCoverageHold':hold,
                      'retryAfterSeconds':60,'retryOn':'publication_change','deadlineUnix':deadline}


def expected_receipts(db, job):
    """The second job uses the original receiver-watch population, even after a worker restart."""
    stage=db.execute("""SELECT input FROM source_import_runs WHERE version_id=%s AND state='completed'
        AND input->>'step'='pdf_publication' AND input->>'reader'=%s AND input->>'sha256'=%s
        AND outcome->>'sourceCoverage'='verified_whole_pdf'""",
        (job['version_id'],job['input']['reader'],job['input']['sha256'])).fetchall()
    return stage[0]['input'].get('expectedClimbIds') if len(stage)==1 else None
