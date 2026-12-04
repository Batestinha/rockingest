"""Remove a contradicted whole-PDF access omission through the ordinary source ledger."""
from copy import deepcopy
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from . import climb_assembly, climb_pdf_resume, climb_retraction, pdf_source_coverage
from .db import audit, stable_id
from .fact_revisions import wire_digest


POLICY = 'lettered-pdf-access-omission-retraction-v1'


def access(fields):
    return (fields.get('container') or {}).get('access') or {}


def live_source_claim(state,source,record_id):
    key=f'rocksuite:{source}:{record_id}'
    return pdf_source_coverage.sole([c for c in state['contributions'] if c['key']==key and not c['withdrawn']])


def contradicted(db,version,candidate,sector,claim):
    """Same immutable page/sector as the old verdict, with a newly diagnosed source clue."""
    from lettered_pdf_absence import ACCESS, ACCESS_KIND, access_clue, scope

    omission=access(claim['fields']).get('sourceOmission') or {}
    pointer=candidate.get('_letteredTextOnly') or {}
    authored=[s['subjectId'] for s in claim['fields']['sources'] if s['sourceId']==str(version['source_id'])]
    if (omission.get('kind')!=ACCESS_KIND or authored!=[omission.get('sourceSubjectId')] or
            omission.get('wholeSourceEvidenceSha256')!=pointer.get('sha256') or
            not candidate.get('_foreground') or candidate['records'][0]['fields']['climb'].get('sectorId')!=sector):
        return None
    scoped=scope(db,version,candidate,'location')
    if not scoped:
        return None
    pages=scoped[1]
    clue=access_clue(pages)
    if not clue or not pdf_source_coverage.archived_original(db,version):
        return None
    old=pdf_source_coverage.Proof(db,version,pointer,pages)
    if not old.absence(sector,ACCESS,omission['assessment']):
        return None
    return {'sectorId':sector,'sectorSourceSubjectId':omission['sourceSubjectId'],
            'previousAssessmentId':omission['assessment']['assessmentId'],'wholeSourceEvidenceSha256':old.digest,
            'sourceOriginalSha256':version['sha256'],'sourceClue':clue}


def correction_records(base,head,owner,sector):
    """Retain the exact source-owned contribution for each record except the one removed value."""
    states=pdf_source_coverage.by_key([{'id':s['record']['id'],**s} for s in owner['records']],'id')
    records=base['records']
    if len(records)!=5 or {r['id'] for r in records}!={base['climbId'],*head['context_ids']}:
        return None
    result=[]
    for record in records:
        rid=record['id']
        state=pdf_source_coverage.sole(states[rid])
        if not state:
            return None
        fields=record['fields']
        live=state['record']
        if ((live['kind'],live['parentId'])!=(fields['kind'],fields['parentId']) or live['visibility']!='PUBLIC'
                or live['stage']=='ARCHIVED' or state.get('pendingReview') or state.get('completionHold')):
            return None
        if rid!=sector and fields['kind'] in ('AREA','REGION'):
            # Supporting containers may be advanced by siblings. Refer to the
            # same live ancestor without asserting any of its current fields.
            if live['name']!=fields['name'] or not any(r['id']==rid and r['revision']==live['revision']
                                                       for r in owner['boundaryRecords']):
                return None
            reference=climb_assembly.context_reference(live)
            result.append({**reference,'revision':reference['referenceRevision']})
            continue
        if record.get('referenceRevision') is not None or record.get('unverified') or record.get('replaces'):
            return None
        claim=climb_pdf_resume.contribution(state,base['sourceId'],record,exact=True)
        if (not claim or claim['fields']!=fields or claim.get('unverified') or claim['claimIds']!=record['evidenceIds']
                or claim.get('publicationDate')!=record.get('publicationDate')
                or claim.get('assertedFields')!=record.get('assertedFields')):
            return None
        item=deepcopy(record)
        if rid==sector:
            old=access(live).get('sourceOmission')
            current=access(item['fields'])
            if fields['kind']!='SECTOR' or not old or current.get('sourceOmission')!=old:
                return None
            del current['sourceOmission']
        result.append(item)
    return result if any(r['id']==sector for r in result) else None


def plan(db,version,base,head,owner,sector,clue,*,now=None):
    payload=base['payload']
    if clue['sectorId']!=sector or not pdf_source_coverage.current_delivery(base,version,head) or not payload['approvals']:
        return None
    records=correction_records(payload,head,owner,sector)
    if not records:
        return None
    selected=next(r for r in records if r['id']==sector)
    prior=db.execute('SELECT * FROM climb_record_revisions WHERE source_id=%s AND record_id=%s',
                     (version['source_id'],sector)).fetchone()
    before=next(r for r in payload['records'] if r['id']==sector)
    before_revision=before['revision']
    content=wire_digest(climb_pdf_resume.record_content(selected))
    if (not prior or prior['accepted_revision']!=before_revision or
            (prior['revision'],prior['content_sha256']) not in (
                (before_revision,wire_digest(climb_pdf_resume.record_content(before))), (before_revision+1,content))):
        return None
    selected['revision']=before_revision+1
    assessment_id=clue['previousAssessmentId']
    assessments=payload['assembly']['assessmentIds']
    if assessment_id not in assessments:
        return None
    # The retained guide-map and root assessments must not share this access
    # assessment. The correction removes precisely its own authority reference.
    from .climb_preparation import assessment_ids
    if assessment_id in assessment_ids(records):
        return None
    dependency=wire_digest([POLICY,str(base['id']),payload['revisionId'],clue,records])
    assembly_id=stable_id(version['id'],sector,POLICY,dependency)
    key=climb_assembly.delivery_key(db,stable_id(assembly_id,'delivery'))
    correction={**payload,'idempotencyKey':key,'revision':payload['revision']+1,'revisionId':stable_id(key,'revision'),
                'previousRevisionId':payload['revisionId'],'records':records,'releaseContextIds':[],
                'retireLegacyContext':[],
                'assembly':{**payload['assembly'],'id':assembly_id,'dependencySha256':dependency,
                            'assessmentIds':sorted(set(assessments)-{assessment_id}),
                            'completedAt':now or datetime.now(timezone.utc).isoformat()}}
    return correction,content


def base_rows(db,version,heads):
    keys=[h['revision_id'] for h in heads if h['operation']=='UPSERT']
    if not keys:
        return []
    return db.execute("""SELECT o.*,a.candidate,a.subject_id,a.state assembly_state FROM climb_outbox o
        JOIN climb_assemblies a ON a.id=o.assembly_id AND a.version_id=o.version_id AND a.climb_id=o.climb_id
        WHERE o.version_id=%s AND o.source_id=%s AND o.state='delivered' AND o.payload->>'revisionId'=ANY(%s)
        ORDER BY o.climb_id""",(version['id'],version['source_id'],keys)).fetchall()


def queue(db,version,owner,source_clue):
    """Queue at most one accepted climb UPSERT per shared sector, without adding facts."""
    from .source_imports import check_lane
    check_lane(db)
    sources=str(version['source_id'])
    if (owner.get('sourceId')!=sources or source_clue.get('originalSha256')!=version['sha256']
            or source_clue.get('code') not in ('lettered_pdf_access_clue_unresolved','lettered_pdf_access_heading_unaccounted')):
        return {'queued':{},'held':{}}
    heads=pdf_source_coverage.by_key(owner['heads'],'climb_id')
    states=pdf_source_coverage.by_key([{'id':s['record']['id'],**s} for s in owner['records']],'id')
    queued={}
    unresolved={s['record']['id']:'current_owner_receipt_unconfirmed' for s in owner['records']
                if s['record']['kind']=='SECTOR' and s['record']['visibility']=='PUBLIC' and s['record']['stage']!='ARCHIVED'
                and (claim:=live_source_claim(s,sources,s['record']['id']))
                and access(claim['fields']).get('sourceOmission')
                and access(s['record']).get('sourceOmission')==access(claim['fields']).get('sourceOmission')}
    for base in base_rows(db,version,owner['heads']):
        root=next(r for r in base['payload']['records'] if r['id']==base['climb_id'])
        sector=root['fields'].get('climb',{}).get('sectorId')
        state=pdf_source_coverage.sole(states[sector])
        if not state or sector in queued or sector not in unresolved:
            continue
        claim=live_source_claim(state,sources,sector)
        if not claim or not access(claim['fields']).get('sourceOmission'):
            continue
        proof=contradicted(db,version,base['candidate'],sector,claim)
        if not proof or proof['sourceClue']!={k:v for k,v in source_clue.items() if k!='originalSha256'}:
            unresolved[sector]='current_access_claim_or_original_unverified'
            continue
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(version['id'])+':'+sector+':'+POLICY,))
        existing=db.execute("""SELECT o.id,o.assembly_id,o.climb_id,a.candidate FROM climb_outbox o
            JOIN climb_assemblies a ON a.id=o.assembly_id
            WHERE o.version_id=%s AND o.state IN ('pending','waiting')
            AND (o.climb_id=%s OR o.payload->'records' @> %s::jsonb) LIMIT 2""",
            (version['id'],base['climb_id'],Jsonb([{'id':sector}]))).fetchall()
        if existing:
            saved=pdf_source_coverage.sole(existing)
            retraction=(saved['candidate'].get('retraction') or {}) if saved else {}
            if saved and retraction.get('policy')==POLICY and retraction.get('proof')==proof:
                queued[sector]={'climbId':saved['climb_id'],'assemblyId':str(saved['assembly_id']),'outboxId':str(saved['id'])}
            else:
                unresolved[sector]='other_source_delivery_in_progress'
            continue
        head=pdf_source_coverage.sole(heads[base['climb_id']])
        made=plan(db,version,base,head,owner,sector,proof)
        if not made:
            unresolved[sector]='current_source_head_cannot_carry_correction'
            continue
        payload,content=made
        aid=payload['assembly']['id']
        older=db.execute('SELECT state,error_code FROM climb_outbox WHERE assembly_id=%s',(aid,)).fetchall()
        if climb_retraction.already_sent(older):
            unresolved[sector]='previous_correction_held'
            continue
        candidate={'records':[climb_pdf_resume.record_content(r) for r in payload['records']],
                   'retraction':{'policy':POLICY,'baseOutboxId':str(base['id']),'proof':proof}}
        db.execute("""INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
          VALUES(%s,%s,%s,%s,%s,%s,'ready') ON CONFLICT(id) DO NOTHING""",
          (aid,version['id'],payload['climbId'],base['subject_id'],payload['assembly']['dependencySha256'],Jsonb(candidate)))
        climb_assembly.queue(db,version,payload,owner,schedule_delivery=False)
        revision=next(r['revision'] for r in payload['records'] if r['id']==sector)
        db.execute("""UPDATE climb_record_revisions SET revision=%s,content_sha256=%s WHERE source_id=%s AND record_id=%s
                      AND ROW(revision,content_sha256) IS DISTINCT FROM ROW(%s,%s)""",
                   (revision,content,version['source_id'],sector,revision,content))
        audit(db,None,'rocksuite.source_access_omission_correction',payload['idempotencyKey'],proof)
        queued[sector]={'climbId':base['climb_id'],'assemblyId':aid,'outboxId':payload['idempotencyKey']}
    return {'queued':queued,'held':{k:v for k,v in unresolved.items() if k not in queued}}


def verify(db,row,candidate):
    """Re-derive the exact one-field correction against the current authenticated head at sealing."""
    current=db.execute("""SELECT * FROM versions WHERE id=%s AND source_id=%s AND current""",
                       (row['version_id'],row['source_id'])).fetchone()
    if not current:
        raise climb_assembly.EvidenceChanged('pdf_access_correction_edition')
    owner=climb_assembly.snapshot(str(row['source_id']))
    retraction=candidate['retraction']
    sector=retraction['proof']['sectorId']
    base=next((r for r in base_rows(db,current,owner['heads']) if str(r['id'])==retraction['baseOutboxId']),None)
    state=pdf_source_coverage.sole([s for s in owner['records'] if s['record']['id']==sector])
    claim=live_source_claim(state,owner['sourceId'],sector) if state else None
    clue=contradicted(db,current,base['candidate'],sector,claim) if base and claim else None
    if not clue or clue!=retraction['proof']:
        raise climb_assembly.EvidenceChanged('pdf_access_correction_proof')
    head=pdf_source_coverage.sole([h for h in owner['heads'] if h['climb_id']==row['climb_id']])
    expected=plan(db,current,base,head,owner,sector,clue,now=row['payload']['assembly']['completedAt'])
    if not expected or expected[0]!=row['payload']:
        raise climb_assembly.EvidenceChanged('pdf_access_correction_content')
