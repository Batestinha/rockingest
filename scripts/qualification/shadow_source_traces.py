"""Score original-frame line proposals against pre-registered independent paths and pigment."""
from hashlib import sha256
from io import BytesIO
import json
from math import ceil
import re


def stations(points):
    import numpy as np
    return np.concatenate([np.linspace(a,b,max(2,ceil(np.linalg.norm(b-a)))) for a,b in zip(points,points[1:])])


def read_traces(path,originals):
    import cv2
    import numpy as np
    from PIL import Image

    measurements=json.loads(path.read_bytes())
    registered=[(c,'full') for c in measurements['positiveFullPaths']]
    registered.extend((c,'visible_partial') for c in measurements['visiblePartialPaths'])
    paths={}
    for original in originals:
        with original.open('rb') as f:
            paths[sha256(f.read()).hexdigest()]=original
    photos={}
    answer={}
    for ref,extent in registered:
        key=ref['source'],ref['place'],ref['slot'],ref['number']
        sha=ref['original'];colour=ref.get('colour','blue')
        if sha not in paths:
            continue
        if key in answer:
            raise ValueError('repeated independent line control')
        if (sha,colour) not in photos:
            with Image.open(paths[sha]) as photo:
                if list(photo.size)!=ref['frame']:
                    raise ValueError('independent source frame differs')
                rgb=np.asarray(photo.convert('RGB')).astype(np.int16)
                photo.thumbnail((1280,1280),Image.Resampling.LANCZOS)
                with BytesIO() as preview:
                    photo.convert('RGB').save(preview,format='JPEG',quality=82)
                    preview_hash=sha256(preview.getvalue()).hexdigest()
                frame=photo.size
            r,g,b=rgb.transpose(2,0,1)
            if colour=='blue':
                ink=(b-r>68)&(b-g>55)&(b>120)
            else:
                channels={'cyan':np.minimum(g,b)-r,'red':r-np.maximum(g,b),'yellow':np.minimum(r,g)-b}
                ink=channels[colour]>=20
            distance=cv2.distanceTransform((~ink).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
            photos[sha,colour]=preview_hash,frame,distance
        answer[key]=(ref,extent,photos[sha,colour])
    return answer


def geometry(ref,expected,extent,points,ink):
    import numpy as np
    from scipy.spatial import cKDTree
    from website_photo_reference import ordered_line_error

    want=np.asarray(ref['measuredPixels'],float)
    frame=np.asarray(ref['frame'])
    path=np.asarray(points,float)
    if path.ndim!=2 or path.shape[1]!=2 or not 2<=len(path)<=64 or not np.isfinite(path).all() or np.any(path<0) or np.any(path>1):
        return {'result':'invalid_output'}
    pts=path*frame
    dense=stations(pts)
    target=stations(want)
    off,along=cKDTree(target).query(dense)
    ids=np.clip(np.rint(dense).astype(int),[0,0],frame-1)
    pigment=ink[ids[:,1],ids[:,0]]
    scale=1000/frame[0]
    detail={'maxOffReferenceAtWidth1000':round(float(off.max()*scale),2),
            'maxToOriginalInkAtWidth1000':round(float(pigment.max()*scale),2),
            'extentProposed':extent,'extentRegistered':expected}
    if expected=='visible_partial' and extent=='full':
        return {**detail,'result':'unsupported_full_extent'}
    if ref['source']=='Ravina':
        tol=ref['toleranceNativePixels']
        error=ordered_line_error(want,pts,tol)
        detail.update(orderedErrorNative=error,pigmentWithinThreePixels=round(float(np.mean(pigment<=3)),4))
        supported=error is not None and error<=tol and detail['pigmentWithinThreePixels']>=ref['pigmentWithinThreePixels']
    elif extent=='visible_partial':
        supported=off.max()*scale<=7 and pigment.max()*scale<=12 and along[-1]>along[0]
        detail['observedLengthFraction']=round(float((along[-1]-along[0])/(len(target)-1)),3)
    else:
        cloud=cKDTree(dense)
        anchors=float(cloud.query(want)[0].max()*scale)
        ends=float(np.linalg.norm(pts[[0,-1]]-want[[0,-1]],axis=1).max()*scale)
        clearance=float(cloud.query(ref['wrongAnchors'])[0].min()*scale)
        ordered=ordered_line_error(want*scale,pts*scale,10)
        supported=(anchors<=7 and off.max()*scale<=8 and ends<=10 and clearance>=18 and
                   pigment.max()*scale<=12 and ordered is not None and ordered<=10)
        detail.update(maxStationAtWidth1000=round(anchors,2),maxEndpointAtWidth1000=round(ends,2),
                      minWrongAnchorClearanceAtWidth1000=round(clearance,2))
    if not supported:
        return {**detail,'result':'incorrect_geometry'}
    result='supported_fragment_of_complete_source' if extent!=expected else 'independently_supported_pending_product_check'
    return {**detail,'result':result}


def assess(case,record,witnesses,traces):
    output=record.get('output') or {};checks=record.get('checks') or {}
    s=case['subject'];control=traces.get((case['source'],s.get('place'),s['slot'],s['number']))
    if not control:
        return {'result':'no_independent_geometry_reference'}
    ref,expected,(preview_hash,frame,ink)=control
    if not output:
        return {'result':'invalid_output'}
    extent=output.get('extent');binding=checks.get('lineEvidence') or {}
    if (checks.get('coordinateBinding')!='exact_read_frame' or checks.get('linePending') is not True
            or output.get('number')!=ref['number'] or binding.get('number')!=ref['number'] or binding.get('slot')!=ref['slot']):
        return {'result':'geometry_without_validated_evidence'}
    caption_id=output.get('numberEvidenceId');photo_id=output.get('frameEvidenceId')
    by_id={r['evidenceId']:r for r in record['evidence']}
    def lookup(eid):
        usage=by_id.get(eid,{})
        return witnesses.get((record['case']['editionSha256'],eid,usage.get('itemKey'),usage.get('readSha256')),{})
    cap=lookup(caption_id);image=lookup(photo_id);place=binding.get('numberEvidence',{});image_proof=binding.get('frame',{})
    span=place.get('byteSpan');caption=cap.get('body',{}).get('caption')
    if not (image.get('source')==ref['original'] and image.get('sha256')==preview_hash and
            image.get('body',{}).get('representation')=='source-preview' and image.get('body',{}).get('slot')==ref['slot'] and
            image_proof.get('readSha256')==preview_hash and (image_proof.get('width'),image_proof.get('height'))==frame and
            cap.get('body',{}).get('kind')=='gallery' and cap['body'].get('slot')==ref['slot'] and
            cap.get('originalPhoto')==ref['original'] and cap.get('source')==place.get('sourceSha256') and
            cap.get('sha256')==place.get('readSha256') and isinstance(caption,str) and isinstance(span,list) and len(span)==2 and
            all(type(n) is int for n in span) and 0<=span[0]<span[1]<=len(caption.encode())):
        return {'result':'geometry_without_validated_evidence'}
    row=caption.encode()[span[0]:span[1]].decode()
    if not re.match(r'^\s*'+re.escape(ref['number'])+r'(?:\s|[.)\-:])',row) or caption.count(row)!=1:
        return {'result':'geometry_without_validated_evidence'}
    if extent=='no_defensible_line' and output.get('points')==[]:
        return {'result':'abstained'}
    if extent not in ('full','visible_partial'):
        return {'result':'invalid_output'}
    return geometry(ref,expected,extent,output.get('points',[]),ink)
