"""Read-only optical accounting for a structurally valid anonymous-face proposal.

Measure the exact signed *full-frame rendition*, not invented native pixels.
The coordinate units are normalized independently on both axes. An observed
numeral/short fragment, and even matching natural rock landmarks, are not an
independently identified physical parent or a new complete route.
"""
import base64
from hashlib import sha256
from io import BytesIO
import json
import math
import os
import subprocess
import signal
import sys

from . import anonymous_face as face

POLICY = 'rockingest.anonymous-face-optical-observation.v1'
FRAME = 'whole-signed-preview-normalized-per-axis-0-1000'
MAX_EDGE = 1280  # producer's existing full-original preview recipe
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 1024**2
MAX_INPUT = 5*1024**2
MAX_OUTPUT = 64*1024
MAX_CANDIDATE_DISCS = 64  # workload bound, not an optical threshold
SECONDS = 30
MAX_RECHECKS = 3


def unavailable(reason):
    return {'policy':POLICY,'coordinateFrame':FRAME,'status':'unavailable','reason':reason,
            'physicalParentPending':True,'linePending':True,'existingRockIdentity':'unverified'}


def frame_records(manifest,records,images):
    """Reopen the exact signed image attachments; never take model coordinates as pixels."""
    from PIL import Image
    from . import website_assessment as website
    specs={p['id']:p for p in manifest['originals'] if p['kind']==website.IMAGE}
    if not 1<=len(specs)<=MAX_IMAGES or len(images)!=len(specs):
        raise ValueError('optical_image_roster_changed')
    chosen={}
    attachments=set()
    for r in records:
        k=r['evidenceId']
        if k not in specs:continue
        spec=specs[k];n=r.get('attachment')
        if (k in chosen or r.get('kind')!='image' or r.get('representation')!=website.IMAGE or
                r.get('sourceSha256')!=spec['sha256'] or r.get('websiteRole')!=spec['role'] or
                type(n) is not int or n in attachments or not 1<=n<=len(images)):
            raise ValueError('optical_frame_binding_changed')
        mime,body=images[n-1]
        if mime!='image/jpeg' or not 0<len(body)<=MAX_IMAGE_BYTES or sha256(body).hexdigest()!=r['readSha256']:
            raise ValueError('optical_preview_bytes_unverified')
        with Image.open(BytesIO(body)) as im:
            w,h=im.size
            if (im.format!='JPEG' or getattr(im,'n_frames',1)!=1 or not 0<w<=MAX_EDGE or not 0<h<=MAX_EDGE or
                    r.get('readFrame')!={'width':w,'height':h}):
                raise ValueError('optical_preview_frame_unverified')
            im.load()
        attachments.add(n);chosen[k]=(r,spec,body)
    if chosen.keys()!=specs.keys() or len(attachments)!=len(images):
        raise ValueError('optical_image_roster_changed')
    return chosen


def decode(body):
    from PIL import Image
    import numpy as np
    with Image.open(BytesIO(body)) as im:
        return np.asarray(im.convert('RGB'))


def read_marks(rgb):
    """Use the existing stock optical digit predicates, unchanged."""
    import cv2
    from numbered_web_photo import HUES,colour_mask,disc_centres,printed_discs
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    if sum(len(disc_centres(colour_mask(hsv,c),edge=True)) for c in HUES)>MAX_CANDIDATE_DISCS:
        raise ValueError('optical_candidate_disc_limit')
    return printed_discs(rgb)


def in_box(mark,box):
    return box[0]<=mark['x']*1000<=box[2] and box[1]<=mark['y']*1000<=box[3]


def component_ids(labels,mark):
    import numpy as np
    h,w=labels.shape;r=mark['radiusPixels'];x,y=mark['x']*w,mark['y']*h
    x0,y0=max(0,math.floor(x-r)),max(0,math.floor(y-r))
    x1,y1=min(w,math.ceil(x+r)+1),min(h,math.ceil(y+r)+1)
    yy,xx=np.ogrid[y0:y1,x0:x1]
    inside=(xx-x)**2+(yy-y)**2<=r*r
    return set(map(int,labels[y0:y1,x0:x1][inside]))-{0}


def nearest_route_points(points,line):
    """Local geometry correspondence, in bounded chunks, without a new tolerance."""
    import numpy as np
    path=np.asarray(line,dtype=float)
    if not 2<=len(path)<=8192 or len(points)>24000:return None
    a,b=path[:-1],path[1:]
    delta=b-a;den=(delta**2).sum(1)
    good=den>0
    if not good.any():return None
    a,delta,den=a[good],delta[good],den[good]
    high=0.;nearest=[]
    for start in range(0,len(points),64):
        dif=points[start:start+64,None,:]-a
        along=np.clip((dif*delta).sum(2)/den,0,1)
        ds=np.linalg.norm(dif-along[:,:,None]*delta,axis=2)
        best=ds.argmin(1);indices=np.arange(len(best))
        high=max(high,float(ds[indices,best].max()))
        nearest.extend(a[best]+along[indices,best,None]*delta[best])
    return round(high,3),np.asarray(nearest)


def fragment_corridor(points,nearest,labels,component):
    """No extrapolation across rock: each cross-section reaches the stock line in ink."""
    import numpy as np
    from solid_web_lines import dense_path
    h,w=labels.shape
    for p,q in zip(points,nearest):
        if np.array_equal(p,q):continue
        px=np.rint(dense_path(np.vstack((p,q)))).astype(int)
        if not np.all((px[:,0]>=0)&(px[:,1]>=0)&(px[:,0]<w)&(px[:,1]<h)):
            return False
        if not np.all(labels[px[:,1],px[:,0]]==component):return False
    return True


def check_member(rgb,member,marks,reading,components):
    """Exact centre-in-box, exact same connected source paint, no branch credit."""
    import cv2
    import numpy as np
    from numbered_web_photo import colour_mask,verified_number
    from solid_web_lines import dense_path

    number=member['number'];box=member['numeralBox']
    inside=[m for m in marks if in_box(m,box)]
    result={'number':number,'numeralBox':box,'stroke':member['stroke'],
            'numeralStatus':'unverified','strokeStatus':'not_attributed'}
    if not inside:
        result['numeralStatus']='no_readable_marker_in_box';return result
    if len(inside)!=1:
        result['numeralStatus']='ambiguous_markers_in_box';return result
    mark,=inside
    if not verified_number(mark):
        result['numeralStatus']='stock_number_unverified';return result
    # Never silently replace a submitted numeral with the located one.
    result['observedNumber']=mark['label']
    result['observedCentreNormalized']=[round(mark['x']*1000,4),round(mark['y']*1000,4)]
    if mark['label']!=number:
        result['numeralStatus']='different_printed_number';return result
    result['numeralStatus']='verified_centre_in_box'
    h,w=rgb.shape[:2]
    colour=mark['colour']
    if colour not in components:
        mask=colour_mask(cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV),colour)
        _,ids=cv2.connectedComponents(mask)
        components[colour]=ids
    labels=components[colour];ours=component_ids(labels,mark)
    # Require the proposed samples and their own numeral to belong to the
    # very same painted component. Never join across an unpainted gap.
    if len(ours)!=1:
        result['strokeStatus']='number_paint_component_ambiguous';return result
    component,=ours
    if any(m is not mark and m.get('colour')==colour and component in component_ids(labels,m)
           for m in marks):
        result['strokeStatus']='shared_numbered_paint_component_unresolved';return result
    pts=dense_path(np.asarray(member['stroke'],dtype=float)*[w/1000,h/1000])
    px=np.rint(pts).astype(int)
    if not np.all((px[:,0]>=0)&(px[:,1]>=0)&(px[:,0]<w)&(px[:,1]<h)):
        result['strokeStatus']='stroke_outside_sampled_frame';return result
    on=labels[px[:,1],px[:,0]]==component
    result.update(sourceColour=colour,fragmentSamples=len(pts),samplesOnSameNumberedPaint=int(on.sum()))
    lines=[l for l in reading['lines'] if l['label']==number and l['colour']==colour]
    held=[h for h in reading['held'] if h.get('label')==number]
    nearest=None
    if len(lines)==1:
        measured=nearest_route_points(pts,np.asarray(lines[0]['points'])*[w,h])
        if measured:
            result['maximumDistanceToIndependentPreviewLinePixels'],nearest=measured
    if not on.all():
        result['strokeStatus']='fragment_leaves_numbered_paint';return result
    if len(lines)!=1 or held or lines[0].get('sharedInk'):
        result['strokeStatus']='independent_preview_route_unresolved';return result
    if nearest is None or not fragment_corridor(pts,nearest,labels,component):
        result['strokeStatus']='fragment_independent_route_corridor_unverified';return result
    result['strokeStatus']='verified_partial_fragment_on_numbered_ink'
    return result


def context_comparison(primary,manifest,by_image):
    """Use the stock natural-rock registration, never a non-match as separation.

    Context pictures are not assigned source rows. Only genuinely independently
    traced local ink may supply comparison geometry; the proposed region and
    text of a name do not. Unselected alternatives remain explicitly open.
    """
    import cv2
    from numbered_web_photo import verified_number
    from solid_web_lines import isolated_routes
    from website_observed_rocks import matching_rock_pixels,face_overlap
    proof=manifest['sourceProof']
    roster=proof.get('comparisonRoster',[])
    photos={p['slot']:p for p in proof['photos'] if p['role']==face.CONTEXT}
    results=[]
    for alternative in roster:
        entry={'name':alternative['name'],'slot':alternative['slot'],'originalSha256':alternative['originalSha256']}
        if not alternative['selected']:
            results.append({**entry,'status':'not_inspected'});continue
        photo=photos.get(alternative['slot'])
        spec=next((s for _,s,_ in by_image.values() if photo and s['archiveItemKey']==photo['itemKey']),None)
        if not spec or photo['originalSha256']!=alternative['originalSha256']:
            results.append({**entry,'status':'comparison_source_binding_unverified'});continue
        record,_,body=by_image[spec['id']]
        try:
            alternative_rgb=decode(body)
            marks=read_marks(alternative_rgb)
            reading=isolated_routes(alternative_rgb,marks)
        except (OSError,ValueError,KeyError,TypeError,IndexError,cv2.error,subprocess.SubprocessError):
            results.append({**entry,'evidenceId':record['evidenceId'],'readSha256':record['readSha256'],
                            'status':'independent_context_optical_reader_unavailable'});continue
        labels={l['label'] for l in reading['lines'] if sum(m.get('label')==l['label'] and verified_number(m) for m in marks)==1}
        # Only complete, unambiguous independently traced context regions
        # enter the existing feature registration. No hull of guessed marks.
        lines=[l for l in reading['lines'] if l['label'] in labels and
               not any(h.get('label')==l['label'] for h in reading['held'])]
        if not lines:
            results.append({**entry,'evidenceId':record['evidenceId'],'readSha256':record['readSha256'],
                            'status':'independent_context_route_geometry_unavailable'});continue
        source_marks=[m for m in marks if verified_number(m) and m['label'] in {l['label'] for l in lines}]
        try:
            other=matching_rock_pixels(alternative_rgb,{'lines':lines,'marks':source_marks})
            if not primary or not other:
                result={'status':'independent_natural_feature_region_unavailable'}
            elif overlap:=face_overlap(primary,other):
                result={'status':'natural_correspondence_observed','measurement':overlap}
            else:
                result={'status':'no_independently_verified_correspondence'}
        except (OSError,ValueError,KeyError,TypeError,IndexError,cv2.error):
            result={'status':'independent_context_comparison_unavailable'}
        results.append({**entry,'evidenceId':record['evidenceId'],'readSha256':record['readSha256'],**result})
    return results


def measure(answer,manifest,records,images):
    from . import proposal_protocol as protocol
    import cv2
    from numbered_web_photo import verified_number
    from solid_web_lines import numbered_routes
    from website_rock_faces import surface_samples,ink_on_one_surface
    from website_observed_rocks import matching_rock_pixels
    cv2.setNumThreads(1)
    cv2.setRNGSeed(0)
    by_image=frame_records(manifest,records,images)
    source=manifest['sourceProof']
    if answer.get('decision')=='abstain':
        return {**unavailable('native_abstention'),'status':'abstained'}
    views=[]
    for view in answer['views']:
        record,spec,body=by_image[view['evidenceId']]
        if spec['role']!=face.PRIMARY:
            views.append({'evidenceId':record['evidenceId'],'status':'comparison_view_not_attributed_to_source_rows'})
            continue
        rgb=decode(body);marks=read_marks(rgb)
        # Re-run the unchanged independent optical reader on the exact
        # attached rendition, using only the signed source's printed roster.
        reading=numbered_routes(rgb,marks,original_sha=record['readSha256'],
                                legend=[{'label':r['number']} for r in source['rows']],
                                placement=spec['archiveItemKey'])
        components={}
        members=[check_member(rgb,m,marks,reading,components) for m in view['members']]
        all_ink=all(m['strokeStatus']=='verified_partial_fragment_on_numbered_ink' for m in members)
        all_numerals=all(m['numeralStatus']=='verified_centre_in_box' for m in members)
        names={m['number'] for m in members}
        source_lines=[l for l in reading['lines'] if l['label'] in names]
        same_surface=bool(all_ink and len(source_lines)==len(names) and
                          ink_on_one_surface(rgb,surface_samples(rgb.shape[1::-1],source_lines)))
        independent_marks=[m for m in marks if verified_number(m) and m['label'] in names]
        features=matching_rock_pixels(rgb,{'lines':source_lines,'marks':independent_marks}) if same_surface else None
        comparisons=context_comparison(features,manifest,by_image)
        views.append({'evidenceId':record['evidenceId'],'sourceSha256':record['sourceSha256'],
                      'readSha256':record['readSha256'],'readFrame':record['readFrame'],
                      'proposedRegion':view['region'],'regionBoundaryStatus':'not_independently_measured',
                      'members':members,'allNumeralsMatched':all_numerals,'allPartialFragmentsMatched':all_ink,
                      'samePhotographedSurface': 'supported_on_rendition' if same_surface else 'unverified',
                      'comparisonObservations':comparisons})
    complete=bool(views and all(v.get('allPartialFragmentsMatched') for v in views))
    return {'policy':POLICY,'coordinateFrame':FRAME,'status':'partial_fragments_supported' if complete else 'one_or_more_optical_claims_unverified',
            'scopeSha256':manifest['scopeSha256'],'outputSha256':protocol.digest(answer),'views':views,
            'physicalParentPending':True,'linePending':True,'existingRockIdentity':'unverified'}


def review(answer,manifest,records,images):
    """Run read-only stock optics in a separate short-lived, time-bounded process.

    The child sees only bounded evidence bytes and exact input metadata; not
    the native journal, credentials, signed handles, user account or owner API.
    """
    try:
        frames=frame_records(manifest,records,images)
        payload={'answer':answer,'manifest':{k:manifest[k] for k in ('originals','sourceProof','scopeSha256')},
                 'records':[{k:r[k] for k in ('evidenceId','representation','kind','sourceSha256','websiteRole','readSha256','attachment','readFrame')}
                            for r,_,_ in frames.values()],
                 'images':[[mime,base64.b64encode(raw).decode()] for mime,raw in images]}
        raw=json.dumps(payload,separators=(',',':'),ensure_ascii=False).encode()
        if len(raw)>MAX_INPUT:return unavailable('optical_input_limit')
        env={k:v for k,v in os.environ.items() if k in ('PATH','PYTHONPATH','LANG','LC_ALL','TESSDATA_PREFIX')}
        env.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',PYTHONDONTWRITEBYTECODE='1')
        with subprocess.Popen([sys.executable,'-B','-m',__name__],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,env=env,start_new_session=True) as child:
            try:
                output,_=child.communicate(raw,timeout=SECONDS)
            except BaseException:
                # The stock OCR can itself have a tesseract child. Terminate
                # precisely the owned process group; never a shared process.
                try:os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                child.wait(timeout=3)
                raise
            if child.returncode or not 0<len(output)<=MAX_OUTPUT:
                return unavailable('optical_reader_unavailable')
        value=json.loads(output)
        if (not isinstance(value,dict) or value.get('policy')!=POLICY or value.get('coordinateFrame')!=FRAME or
                value.get('physicalParentPending') is not True or value.get('linePending') is not True or
                value.get('existingRockIdentity')!='unverified' or value.get('status') not in
                ('partial_fragments_supported','one_or_more_optical_claims_unverified','unavailable','abstained')):
            return unavailable('optical_result_invalid')
        if value['status'] in ('partial_fragments_supported','one_or_more_optical_claims_unverified'):
            from . import proposal_protocol as protocol
            if value.get('scopeSha256')!=manifest['scopeSha256'] or value.get('outputSha256')!=protocol.digest(answer):
                return unavailable('optical_result_scope_changed')
        return value
    except subprocess.TimeoutExpired:return unavailable('optical_time_bound')
    except (ValueError,TypeError,OSError,KeyError,ImportError,IndexError):
        return unavailable('optical_evidence_or_reader_unavailable')


def retained_review(receipt,original):
    """Consumer check for an append-only no-dispatch broker diagnostic."""
    from . import proposal_protocol as protocol
    if not isinstance(receipt,dict) or 'markedOffer' in receipt:return None
    if {k:v for k,v in receipt.items() if k!='anonymousFaceOpticalRecheck'}!=original:return None
    derived=receipt.get('anonymousFaceOpticalRecheck')
    if not isinstance(derived,dict):return None
    expected={'policy':POLICY,'jobKey':original['key'],'nativeAttemptId':original['provider']['attemptId'],
              'priorReceiptSha256':protocol.digest(original),'outputSha256':protocol.digest(original['output']),
              'evidenceIdentitySha256':protocol.digest([[r['evidenceId'],r['readSha256'],r['sourceSha256']]
                                                        for r in original['evidence']])}
    if {k:v for k,v in derived.items() if k!='review'}!=expected:return None
    result=derived.get('review')
    if (not isinstance(result,dict) or result.get('policy')!=POLICY or result.get('coordinateFrame')!=FRAME or
            result.get('physicalParentPending') is not True or result.get('linePending') is not True or
            result.get('existingRockIdentity')!='unverified' or result.get('status') not in
            ('partial_fragments_supported','one_or_more_optical_claims_unverified','unavailable')):
        return None
    if result['status']!='unavailable' and (result.get('outputSha256')!=expected['outputSha256'] or
            result.get('scopeSha256')!=original['checks']['scopeSha256']):
        return None
    return result


def main():
    try:
        raw=sys.stdin.buffer.read(MAX_INPUT+1)
        if len(raw)>MAX_INPUT:raise ValueError('optical_input_limit')
        request=json.loads(raw)
        data=measure(request['answer'],request['manifest'],request['records'],
                     [(mime,base64.b64decode(body,validate=True)) for mime,body in request['images']])
    except (ValueError,TypeError,OSError,KeyError,ImportError,IndexError,subprocess.SubprocessError) as exc:
        # No raw evidence, traceback or absolute path leaves this child.
        data=unavailable('optical_reader_or_evidence_incomplete')
    raw=json.dumps(data,separators=(',',':'),ensure_ascii=False).encode()
    sys.stdout.buffer.write(raw if len(raw)<=MAX_OUTPUT else json.dumps(unavailable('optical_output_limit')).encode())

if __name__=='__main__':
    main()
