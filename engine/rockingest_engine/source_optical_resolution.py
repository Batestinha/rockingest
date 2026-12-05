"""Read-only causal attribution of obsolete numbered-disc observations.

A verified trace flag alone is not enough. Use the current approved source
line revision, exact immutable requirement, source occurrence and measured
native numeral evidence. No publication/delivery/verifier decisions here.
"""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import hypot,isfinite
from uuid import UUID
from PIL import Image

from . import blobs
from .db import digest

CODE='disconnected_numbered_markers'
CONTRACT='rockingest.source-optical-hold-resolution.v1'
MAX_VIEWS=32
MAX_SUBJECTS=16
MAX_BYTES=32*1024**2


def number(value):return type(value) in (int,float) and isfinite(value)
def sha(value):return isinstance(value,str) and len(value)==64 and all(c in '0123456789abcdef' for c in value)
def uuid(value):
    try:return str(UUID(str(value)))==value
    except (TypeError,ValueError):return False


def _eligible(row,view):
    issues=view.get('issues') or []
    # Hold competing geometry, named variants, foreign numbering, partials,
    # mixed/ambiguous numerals and other optical objections conservatively.
    return (row.get('subjectId') and uuid(row['subjectId']) and not row.get('namedVariant') and
        view.get('trace')=='verified' and view.get('visibility')=='visible' and not any(view.get(k) for k in
            ('panel','sideLegend','overlaidKey','crossViewWall','unregisteredPanorama','embeddedKey','swatchNumerals')) and
        view.get('extent') in (None,'full') and isinstance(view.get('number'),str) and view['number']==row.get('number') and
        type(view.get('slot')) is int and view['slot']>0 and sha(view.get('originalSha256')) and uuid(view.get('traceRequirementId')) and
        2<=len(issues)<=24 and all(isinstance(h,dict) and h.get('code')==CODE and
          h.get('label')==view['number'] and h.get('originalSha256')==view['originalSha256'] and
          isinstance(h.get('colour'),str) and len(h.get('point') or [])==2 and all(number(p) and 0<=p<=1 for p in h['point'])
          and sha((h.get('crop') or {}).get('sha256')) and h['crop'].get('sourceOriginalSha256')==view['originalSha256'] for h in issues))


def eligible(row,view):
    try:return _eligible(row,view)
    except (TypeError,ValueError,AttributeError,KeyError):return False


def numeral(mark,label):
    # Same two independent primary/secondary glyph + OCR tests as the ordinary
    # optical reader; conservative legacy fallback does not allow specimen-only.
    return (mark.get('label')==label and ((mark.get('ocr')==mark.get('glyph')==label and
                number(mark.get('ocrConfidence')) and mark['ocrConfidence']>=65 and number(mark.get('glyphScore')) and mark['glyphScore']>=.62) or
       (mark.get('singleOcr')==mark.get('contourGlyph')==label and number(mark.get('singleOcrConfidence')) and mark['singleOcrConfidence']>=65 and
        number(mark.get('contourScore')) and mark['contourScore']>=.75 and mark.get('ocr') in (None,label))))


def distance(target,points):
    best=float('inf')
    for (a,b),(c,d) in zip(points,points[1:]):
        x,y=c-a,d-b;squared=x*x+y*y
        t=max(0,min(1,((target[0]-a)*x+(target[1]-b)*y)/squared)) if squared else 0
        best=min(best,hypot(target[0]-a-t*x,target[1]-b-t*y))
    return best


@lru_cache(maxsize=128)
def verified_native_size(path,checksum,identity):
    raw=path.read_bytes()
    if len(raw)!=identity[2] or sha256(raw).hexdigest()!=checksum:return None
    with Image.open(BytesIO(raw)) as im:
        w,h=im.size
        return (w,h) if 0<w*h<=80_000_000 else None


def native_size(checksum):
    try:
        path=blobs.path(checksum);s=path.stat()
        if path.is_symlink() or not path.is_file() or not 0<s.st_size<=MAX_BYTES:return None
        return verified_native_size(path,checksum,(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns))
    except (OSError,ValueError,Image.DecompressionBombError):return None


def resolve(row,view,requirement,revision,pixels,edition):
    """Prove the entire affected marker group or retain every hold unchanged."""
    if not eligible(row,view) or not requirement or not revision or not pixels:return []
    try:
        prior=requirement['input'];receipt=requirement['receipt'];original=view['originalSha256'];subject=row['subjectId'];label=view['number']
        if (str(requirement['id'])!=view['traceRequirementId'] or requirement['state']!='verified' or
            requirement['resource_key']!=digest([(row['place'],row['number'],row['name']),view['slot'],label]) or
            any(prior.get(k)!=v for k,v in {'originalSha256':original,'subjectId':subject,'slot':view['slot'],
                'source':view['source'],'number':label,'issues':view['issues']}.items()) or
            receipt!={'originalSha256':original,'geometrySha256':prior.get('geometrySha256')} or not sha(prior.get('geometrySha256'))):return []
        from .fact_revisions import wire_digest
        payload=revision['payload'];value=payload['value'];citation=payload['citation'];loc=citation['locator'];geometry=value['geometry']
        if (payload['sourceVersionId']!=str(edition) or payload['sourceSubjectId']!=subject or payload['operation']!='upsert' or payload['field']!='topo_line' or
            payload.get('uncertain') or payload.get('revisionId')!=str(revision['revision_id']) or payload.get('derivation',{}).get('origin')!='SOURCE' or
            not sha(revision['revision_sha256']) or wire_digest(payload)!=revision['revision_sha256'] or not uuid(str(revision['revision_id'])) or
            loc.get('gallerySlot')!=view['slot'] or loc.get('sourceOriginalSha256')!=original or loc.get('printedLabel')!=label or
            loc.get('sourceBlock')!=view['source'] or value.get('label')!=label or digest(geometry)!=prior['geometrySha256'] or geometry.get('type')!='polyline' or
            citation.get('sourceDocumentId')!=str(edition) or str(citation['pageId'])!=str(revision['page_id']) or str(revision['page_version'])!=str(edition) or
            revision['original_sha256']!=original or revision['blob']!=original or value['imageSha256']!=revision['image_blob'] or
            not revision['registered'] or revision['error_code'] or revision['registration_input']!={'url':revision['url']} or
            any(revision['registration'].get(k)!=v for k,v in {'originalSha256':original,'imageSha256':revision['image_blob'],'sourceUrl':revision['url']}.items())):return []
        w,h=pixels;points=geometry['points']
        if not 2<=len(points)<=10000 or not all(set(p)=={'x','y'} and all(number(p[k]) and 0<=p[k]<=1 for k in ('x','y')) for p in points):return []
        path=[(p['x']*w,p['y']*h) for p in points]
        marks=loc['numeralEvidence'];issues=view['issues'];colours={q['colour'] for q in issues}
        if len(colours)!=1 or len(marks)!=len(issues) or not all(numeral(m,label) and m.get('colour') in colours and
              all(number(m.get(k)) and 0<=m[k]<=1 for k in ('x','y')) and number(m.get('radiusPixels')) and 3<=m['radiusPixels']<=min(w,h)/10 for m in marks):return []
        out=[];used=set()
        for issue in issues:
            centre=(issue['point'][0]*w,issue['point'][1]*h)
            found=[(i,m) for i,m in enumerate(marks) if hypot(centre[0]-m['x']*w,centre[1]-m['y']*h)<=1.0]
            if len(found)!=1 or found[0][0] in used:return []
            i,mark=found[0];used.add(i)
            observed=distance(centre,path);limit=.65*mark['radiusPixels']
            # Existing ordinary numbered-contour criterion, independently
            # measured in the original frame, not a wider proximity threshold.
            if observed>limit or distance((mark['x']*w,mark['y']*h),path)>limit:return []
            box=issue['crop'].get('sourcePixelBox')
            if not (isinstance(box,list) and len(box)==4 and all(type(x) is int for x in box) and
                    0<=box[0]<centre[0]<box[2]<=w and 0<=box[1]<centre[1]<box[3]<=h):return []
            out.append({'contract':CONTRACT,'issueSha256':digest(issue),'code':CODE,'traceRequirementId':view['traceRequirementId'],
                'geometrySha256':prior['geometrySha256'],'sourceFactRevisionId':str(revision['revision_id']),'sourceFactRevisionSha256':revision['revision_sha256'],
                'originalSha256':original,'subjectId':subject,'slot':view['slot'],'number':label,'nativePixels':[w,h],
                'mark':{k:mark[k] for k in ('label','colour','x','y','radiusPixels')},'distanceNativePixels':round(observed,6),
                'limitNativePixels':round(limit,6),'groupSize':len(issues)})
        return out if len(used)==len(marks) else []
    except (TypeError,ValueError,KeyError,AttributeError,OverflowError):return []


def annotate(db,edition,rows):
    candidates=[]
    for row in rows:
        for view in row.get('appearances',[]):
            view.pop('resolvedIssueProofs',None)
            if eligible(row,view):candidates.append((row,view))
    subjects=sorted({r['subjectId'] for r,_ in candidates})
    if not candidates or len(candidates)>MAX_VIEWS or len(subjects)>MAX_SUBJECTS:return
    from .climb_assembly import approved_rows
    version=str(edition['id'])
    try:ids=[r['revision_id'] for r in approved_rows(db,version,subjects,revision_ids=True)]
    except ValueError:return
    if not ids or len(ids)>16000:return
    reqs={str(r['id']):r for r in db.execute('''SELECT id,input,receipt,state,resource_key FROM climb_requirements
        WHERE version_id=%s AND kind='source_appearance_trace' AND id=ANY(%s::uuid[])''',
        (version,[v['traceRequirementId'] for _,v in candidates])).fetchall()}
    revisions=db.execute('''SELECT r.id::text AS revision_id,r.sha256 AS revision_sha256,r.payload,p.id::text AS page_id,
        p.version_id::text AS page_version,p.sha256 AS original_sha256,p.blob,p.image_blob,p.url,u.input AS registration_input,
        u.receipt AS registration,u.completed_at IS NOT NULL AS registered,u.error_code FROM source_fact_revisions r
        JOIN facts f ON f.id=r.fact_id JOIN pages p ON p.id=f.page_id JOIN units u ON u.id=p.unit_id AND u.kind='foreground_photo_check' AND u.version_id=p.version_id
        WHERE r.id=ANY(%s::uuid[]) AND f.version_id=%s AND r.payload->>'field'='topo_line' AND p.sha256=ANY(%s::text[]) LIMIT 129''',
        (ids,version,sorted({v['originalSha256'] for _,v in candidates}))).fetchall()
    if len(revisions)>128:return
    for row,view in candidates:
        relevant=[r for r in revisions if r['payload'].get('sourceSubjectId')==row['subjectId'] and r['original_sha256']==view['originalSha256'] and
                   (r['payload'].get('citation') or {}).get('locator',{}).get('gallerySlot')==view['slot']]
        if len(relevant)!=1:continue
        proof=resolve(row,view,reqs.get(view['traceRequirementId']),relevant[0],native_size(view['originalSha256']),version)
        if proof:view['resolvedIssueProofs']=proof
