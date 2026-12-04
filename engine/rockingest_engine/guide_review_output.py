"""Narrow review projection of acknowledged output, under the observer grant."""

from .documentary_publication import plain_media
from .guide_capture_accounting import native_key
from .guide_observer_evidence import page_id, sha
from . import guide_review_information as information


def records(db, edition, ids):
    if not ids:
        return {}
    rows = db.execute("""WITH acknowledged AS (
        SELECT DISTINCT ON (o.climb_id) o.id FROM climb_outbox o
        WHERE o.version_id=%s AND o.climb_id=ANY(%s::text[]) AND o.state='delivered'
            AND o.receipt->>'payloadSha256'=o.payload_sha256
        ORDER BY o.climb_id,o.revision DESC
    ) SELECT o.climb_id,o.revision,o.payload_sha256,
        o.receipt->>'operation' AS operation,o.receipt->>'revisionId' AS revision_id,
        CASE WHEN o.payload->>'revisionId'=o.receipt->>'revisionId'
             AND o.payload->>'operation'='UPSERT' AND o.payload->>'climbId'=o.climb_id
             AND o.payload->>'sourceDocumentId'=%s AND o.payload->>'sourceSha256'=%s AND o.payload->>'sourceId'=%s
             AND o.receipt->>'climbId'=o.climb_id AND o.receipt->>'revision'=o.revision::text
             THEN (SELECT CASE WHEN count(*)=1 THEN jsonb_agg(record)->0 END
                   FROM jsonb_array_elements(o.payload->'records') AS root(record)
                   WHERE root.record->>'id'=o.climb_id) END AS root
        FROM acknowledged a JOIN climb_outbox o ON o.id=a.id""",
        (edition['id'],sorted(ids),str(edition['id']),edition['sha256'],str(edition['source_id']))).fetchall()
    return {r['climb_id']:r for r in rows if r['operation']=='UPSERT' and isinstance(r['root'],dict)}


def value(fields, field):
    raw = fields.get(field)
    if isinstance(raw,dict) and isinstance(raw.get('value'),str):
        return raw['value']
    if isinstance(raw,str):
        return raw
    return None


def grade_projection(root,edition,*,child=False):
    fields = root['fields']
    effective = fields.get('grade')
    evidence = {ref for ref in (root.get('evidenceIds') or ()) if isinstance(ref,str) and page_id(ref)}
    info = fields.get('information') or {}
    printed,unverified = [],False
    line_limit,read_limit,ref_limit = (120,2,1) if child else (512,12,6)
    for reading in info.get('gradeReadings') or ():
        if (not isinstance(reading,dict) or reading.get('sourceId')!=str(edition['source_id'])
                or reading.get('kind') not in ('TABLE','PHOTO_CAPTION')):
            continue
        refs = sorted({ref for ref in reading.get('evidenceIds',[]) if isinstance(ref,str) and ref in evidence})
        if (not refs or not isinstance(reading.get('text'),str) or not reading['text'].strip()
                or len(reading['text'])>line_limit or len(printed)==read_limit):
            unverified = True
            continue
        printed.append({**{k:reading[k] for k in ('kind','text','sourceId')},'evidenceIds':refs[:ref_limit]})
    findings = [{**{key:found.get(key) for key in ('kind','entryGrade','page')},'printed':str(found.get('printed') or '')[:line_limit]}
                for found in (fields.get('sourceGradeFindings') or ())[:read_limit] if isinstance(found,dict)]
    return {'grade':value(fields,'grade'),'sourceGrade':value((fields.get('gradeConversion') or {}),'source'),
            'effectiveGrade':({'system':effective.get('system'),'value':effective.get('value')}
                              if isinstance(effective,dict) else effective),
            'printedGradeReadings':printed,'gradeReadingsUnverified':unverified,'gradeFindings':findings}


def linked_pitch_context(row):
    """Keep linked document readings as conflict context, not pitch assertions."""
    retained = []
    for reading in row.get('linkedPitchReadings',[])[:4]:
        if not isinstance(reading,dict):
            continue
        document = reading.get('document') or {}
        if not sha(document.get('sha256')):
            continue
        summaries = [{'page':line['page'],'quote':line['text'][:240]} for line in reading.get('summaryGradeLines',[])[:4]
                     if isinstance(line,dict) and type(line.get('page')) is int and isinstance(line.get('text'),str)]
        joint = [joint['ordinals'] for joint in reading.get('jointPitches',[])[:12] if isinstance(joint,dict)
                 and isinstance(joint.get('ordinals'),list) and 2<=len(joint['ordinals'])<=12
                 and all(type(i) is int and 0<i<=100 for i in joint['ordinals'])]
        pitch_ids = [i for i in reading.get('printedPitchOrdinals',[])[:100] if type(i) is int and 0<i<=100]
        retained.append({'originalSha256':document['sha256'],'printedOrdinals':pitch_ids,
                         'quotedGradeSummaries':summaries,'jointlyDescribedOrdinals':joint})
    return retained


def documentary_originals(fields, edition, subject):
    media = fields.get('media')
    if not isinstance(media,list):
        return None
    ready = plain_media(fields)
    return sorted({proof['originalSha256'] for photo in media if isinstance(photo,dict)
                   and isinstance((proof:=photo.get('documentaryPhoto')),dict)
                   and photo.get('assetId') in ready and proof.get('sourceId')==str(edition['source_id'])
                   and proof.get('sourceDocumentId')==str(edition['id'])
                   and proof.get('sourceSubjectId')==subject and sha(proof.get('originalSha256'))})


def basis(record):
    return {key:record[field] for key,field in (('recordId','climb_id'),('revision','revision'),
            ('revisionId','revision_id'),('payloadSha256','payload_sha256'))}


def projected(db, edition, entries):
    roots = records(db,edition,{row['climbId'] for row in entries if row.get('climbId') and row.get('ownerReceipt')})
    children = set()
    for r in roots.values():
        route = (r['root'].get('fields') or {}).get('route') or {}
        pitches = route.get('pitchIds')
        if isinstance(pitches,list) and len(pitches)<=100:
            children.update(p for p in pitches if isinstance(p,str))
    # Keep one sector's linked-pitch reads bounded. An unavailable child
    # remains a missing comparison, never a successful grade observation.
    pitches = records(db,edition,children) if len(children)<=1024 else {}
    bound, evidence_ids = [], set()
    for row in entries:
        snapshot = roots.get(row.get('climbId'))
        if not snapshot or row['ownerReceipt']!={'payloadSha256':snapshot['payload_sha256'],'revision':snapshot['revision']}:
            continue
        subject = row.get('subjectId')
        root = snapshot['root']
        fields = root.get('fields')
        if not subject or not isinstance(fields,dict) or not any(
                s.get('sourceId')==str(edition['source_id']) and s.get('subjectId')==subject
                for s in fields.get('sources',[]) if isinstance(s,dict)):
            continue
        claims = None
        if edition.get('media_type')=='application/zip' and native_key(row.get('source') or {}):
            claims = information.claims(root,str(edition['source_id']))
            wanted = information.root_refs(root)
            evidence_ids.update(ref for readings in claims.values() if len(readings)<=information.MAX_CLAIMS
                                for claim in readings for ref in information.claim_refs(claim,wanted))
        bound.append((row,snapshot,root,fields,subject,claims))
    facts = information.accepted_facts(db,edition,evidence_ids)
    result = {}
    for row,snapshot,root,fields,subject,claims in bound:
        out = {**basis(snapshot),**grade_projection(root,edition),'name':fields.get('name'),
               'description':fields.get('description')}
        if linked:=linked_pitch_context(row):
            out['linkedPitchContext'] = linked
        info = fields.get('information') or {}
        out['classifications'] = [{k:entry.get(k) for k in ('kind','text')} for entry in info.get('classifications',[])
                                  if isinstance(entry,dict) and entry.get('sourceId')==str(edition['source_id'])]
        if claims is not None:
            out['publisherInformation'] = information.projection(root,subject,claims,facts)
        if (media:=documentary_originals(fields,edition,subject)) is not None:
            out['documentaryOriginals'] = media
        route = fields.get('route')
        if isinstance(route,dict) and 'statedPitchCount' in route:
            out['pitchCount'] = route['statedPitchCount']
            if isinstance((pitch_ids:=route.get('pitchIds')),list) and len(pitch_ids)<=100:
                out['pitches'] = []
                for child in pitch_ids:
                    accepted = pitches.get(child)
                    child_fields = (accepted['root'].get('fields') or {}) if accepted else {}
                    climb = child_fields.get('climb') or {}
                    if climb.get('routeId')!=row['climbId']:
                        out['pitches'].append({'recordId':child})
                        continue
                    out['pitches'].append({**basis(accepted),**grade_projection(accepted['root'],edition,child=True)})
        result[row['climbId'],subject] = out
    return result
