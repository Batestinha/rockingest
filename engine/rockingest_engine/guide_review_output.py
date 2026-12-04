"""Narrow review projection of acknowledged output, under the observer grant."""

from .documentary_publication import plain_media
from .guide_observer_evidence import sha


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
             AND o.payload->>'sourceDocumentId'=%s AND o.payload->>'sourceSha256'=%s
             AND o.receipt->>'climbId'=o.climb_id AND o.receipt->>'revision'=o.revision::text
             THEN (SELECT record FROM jsonb_array_elements(o.payload->'records') AS root(record)
                   WHERE root.record->>'id'=o.climb_id LIMIT 1) END AS root
        FROM acknowledged a JOIN climb_outbox o ON o.id=a.id""",
        (edition['id'],sorted(ids),str(edition['id']),edition['sha256'])).fetchall()
    return {r['climb_id']:r for r in rows if r['operation']=='UPSERT' and isinstance(r['root'],dict)}


def value(fields, field):
    raw = fields.get(field)
    if isinstance(raw,dict) and isinstance(raw.get('value'),str):
        return raw['value']
    if isinstance(raw,str):
        return raw
    return None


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
    result = {}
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
        out = {**basis(snapshot),'name':fields.get('name'),'grade':value(fields,'grade'),
               'sourceGrade':value((fields.get('gradeConversion') or {}),'source'),
               'description':fields.get('description'),'gradeDisputed':bool(fields.get('sourceGradeFindings'))}
        info = fields.get('information') or {}
        out['classifications'] = [{k:entry.get(k) for k in ('kind','text')} for entry in info.get('classifications',[])
                                  if isinstance(entry,dict) and entry.get('sourceId')==str(edition['source_id'])]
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
                    out['pitches'].append({**basis(accepted),'grade':value(child_fields,'grade'),
                                           'sourceGrade':value((child_fields.get('gradeConversion') or {}),'source')})
        result[row['climbId'],subject] = out
    return result
