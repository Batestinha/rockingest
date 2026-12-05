"""Read-only, source-bound photographic surface observations from linked overview galleries.

Neither a common overview heading nor an overlapping photographic surface is an
approval of a parent relationship, a complete trace, or a geographic coordinate.
"""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from PIL import Image
import cv2
import numpy as np

from climbing_web_capture.html_extract import dom_path
from rockingest_engine.website_sector_overview import retained_member, image_metadata
from rockingest_engine.web_gallery import bound_galleries, media_slug
from rockingest_engine.web_sector_reading import caption_rows, cited, normalized
from numbered_web_photo import verified_number

RECIPE = 'linked-overview-photographed-surface-v1'
MAX_HTML = 12 * 1024**2
MAX_PHOTO = 8 * 1024**2
MAX_OVERVIEW_PAGES = 12
MAX_ITEMS = 40
MAX_PAIRS = 64
MAX_TARGET_ROUTES = 8
MAX_FRAME_PIXELS = 24_000_000


def linked_placements(raw, doc, sector_url):
    """Only a uniquely linked authored section with a rendered, CMS-bound gallery."""
    if (len(raw)>MAX_HTML or sha256(raw).hexdigest()!=doc.get('originalSha256') or
            urlsplit(doc.get('url','')).netloc!=urlsplit(sector_url).netloc):
        return []
    soup=BeautifulSoup(raw,'html.parser')
    sections=[]
    for section in soup.select('main section'):
        # Navigation/footer links and links belonging to nested sections are not citations.
        links=[a for a in section.select('a[href]') if a.find_parent('section') is section and
               not a.find_parent(['nav','header','footer','aside']) and
               urljoin(doc['url'],a['href'])==sector_url]
        if len(links)!=1:
            continue
        groups=bound_galleries(soup,section)
        headings=[h for h in section.select('h1,h2,h3,h4,h5,h6') if h.find_parent('section') is section]
        if len(groups)!=1 or len(headings)!=1:
            continue
        items=next(iter(groups.values()))
        if len(items)>MAX_ITEMS or any(not item.get('renderedImage') for item in items):
            continue
        group=[]
        for item in items:
            photo=item['renderedImage']
            candidates=[b for b in doc['blocks'] if (g:=b.get('galleryItem')) and
                        all(g.get(k)==item.get(k) for k in ('componentId','binding','index','slug','title','caption','declaredUrl'))]
            # Older frozen inventories retained the img and DOM path but
            # not the structured Wix caption. Reopen the original HTML and
            # join ONLY its exact rendered image path to that original block;
            # the CMS metadata is independently bound to the ordered component.
            if not candidates:
                candidates=[b for b in doc['blocks'] if not b.get('galleryItem') and
                            b.get('kind')=='image' and b.get('domPath')==dom_path(photo) and
                            len(b.get('assets',()))==1 and media_slug(b['assets'][0])==item['slug']]
            if len(candidates)!=1:
                break
            block,=candidates
            source=cited(block,doc)
            asset=(block.get('galleryItem') or {}).get('assetUrl') or block['assets'][0]
            if (source.get('sourceSha256')!=doc['originalSha256'] or source.get('sourceUrl')!=doc['url'] or
                    media_slug(asset or '')!=item['slug'] or media_slug(photo.get('src',''))!=item['slug']):
                break
            group.append({'index':item['index'],'slug':item['slug'],'title':item['title'],
                          'caption':item['caption'],'binding':item['binding'],
                          'declaredUrl':item['declaredUrl'],'assetUrl':asset,
                          'source':source,'rawImagePath':dom_path(photo),'rawGroupPath':dom_path(section),
                          'rawGroupHeading':headings[0].get_text(' ',strip=True),
                          'rawSectorLinkPath':dom_path(links[0]),'linkedSectorUrl':sector_url})
        if len(group)==len(items):
            sections.append(group)
    return sections[0] if len(sections)==1 else []


def related_placements(archive, overviews, sector_docs, originals, known_slugs=(), *, scan=None):
    """Re-open exact frozen bilingual placements and choose genuinely distinct gallery objects.

    An archive member can be selected by the exact captured URL or by its exact
    publisher-declared raw URL, never by filename, approximate URL or slug alone.
    A conflicting capture stays unread. Same object repeated in another section
    is excluded before optical work.
    """
    if scan is not None:
        scan.update(expected=0,unread=0)
    if len(overviews)>MAX_OVERVIEW_PAGES or len(sector_docs)!=2 or not overviews:
        return []
    urls={d.get('language'):d.get('url') for d in sector_docs}
    if set(urls)!={'en','pt'} or len(set(urls.values()))!=2:
        return []
    known={*known_slugs,*(b['galleryItem']['slug'] for d in sector_docs for b in d['blocks'] if b.get('galleryItem'))}
    groups=defaultdict(list)
    for doc in overviews:
        current=urls.get(doc.get('language'))
        if not current or doc.get('frozenCaptureHolds'):
            continue
        try:
            raw=retained_member(archive,doc.get('originalSha256'),MAX_HTML)
            rows=linked_placements(raw,doc,current)
        except (ValueError,TypeError,KeyError):
            continue
        if rows:
            # Owner context and catalogue are not inferred from a translated heading.
            group_key=tuple((r['index'],r['slug'],tuple(r['binding'])) for r in rows)
            groups[group_key].append((doc['language'],rows))
    output=[]
    for _,matches in sorted(groups.items()):
        if len(matches)!=2 or {lan for lan,_ in matches}!={'pt','en'}:
            continue
        a,b=sorted(matches)[0][1],sorted(matches)[1][1]
        for left,right in zip(a,b):
            if left['slug'] in known or not left['title'].strip() or not left['caption'].strip():
                continue
            if scan is not None:
                scan['expected']+=1
            if any(left[k]!=right[k] for k in ('index','slug','title','caption','declaredUrl')):
                if scan is not None:scan['unread']+=1
                continue
            urls={left['assetUrl'],right['assetUrl'],left['declaredUrl']}
            found=[r for r in originals if r.get('url') in urls]
            digests={r.get('original') for r in found}
            if len(digests)!=1:
                if scan is not None:scan['unread']+=1
                continue
            sha,=digests
            try:
                body=retained_member(archive,sha,MAX_PHOTO)
                metadata=image_metadata(body)
            except (ValueError,KeyError,TypeError):
                if scan is not None:scan['unread']+=1
                continue
            output.append({'index':left['index'],'slug':left['slug'],'title':left['title'],
                           'caption':left['caption'],'originalSha256':sha,
                           'sourceUrls':sorted({r['url'] for r in found}),
                           'sourcePixels':[metadata['width'],metadata['height']],
                           'placements':[left,right]})
    counts=defaultdict(int)
    for row in output:
        counts[row['originalSha256']]+=1
    # Distinct placements of the very same captured bytes must not vote twice.
    unique=[r for r in output if counts[r['originalSha256']]==1]
    if scan is not None:scan['unread']+=len(output)-len(unique)
    return unique


def decode(raw):
    with Image.open(BytesIO(raw)) as image:
        if not 0<image.width*image.height<=MAX_FRAME_PIXELS:
            return None
        return np.asarray(image.convert('RGB'))


def target_scope(row, view, plate, documents):
    gallery=plate.get('gallery') or {}
    number=row.get('number')
    if (not row.get('subjectId') or not number or view.get('number')!=number or not view.get('quote')
            or view.get('originalSha256')!=plate.get('reading',{}).get('originalSha256')
            or view.get('originalSha256')!=plate.get('original',{}).get('original') or plate.get('renumbered')):
        return []
    marks=[m for m in plate['reading'].get('marks',()) if m.get('label')==number and verified_number(m)]
    if len(marks)!=1:
        return []
    refs=[]
    for doc in documents:
        blocks=[b for b in doc['blocks'] if (g:=b.get('galleryItem')) and g.get('index')==view['slot']-1 and
                all(g.get(k)==gallery.get(k) for k in ('slug','title','caption','binding'))]
        if len(blocks)!=1:
            return []
        block,=blocks
        printed=[r for r in caption_rows(block['galleryItem']['caption']) if r['label']==number]
        if len(printed)!=1 or printed[0]['quote']!=view['quote']:
            return []
        refs.append({'citation':cited(block,doc),'printedName':printed[0]['name']})
    return refs if view.get('source') in [r['citation'] for r in refs] else []



def trace_geometry(row, view, reading, proof):
    from rockingest_engine.db import digest
    lines=[l for l in reading.get('lines',()) if l.get('label')==row.get('number')]
    if len(lines)!=1 or not proof or proof.get('state')!='verified':
        return None
    line,=lines
    value=digest({'type':'polyline','points':[{'x':x,'y':y} for x,y in line['points']]})
    binding=proof.get('input') or {};receipt=proof.get('receipt') or {}
    if (str(proof.get('id'))!=view.get('traceRequirementId') or binding.get('subjectId')!=row.get('subjectId') or
            binding.get('number')!=row.get('number') or binding.get('slot')!=view.get('slot') or
            binding.get('source')!=view.get('source') or binding.get('originalSha256')!=view.get('originalSha256') or
            binding.get('geometrySha256')!=value or receipt.get('geometrySha256')!=value or
            receipt.get('originalSha256')!=view.get('originalSha256')):
        return None
    return value

def texture(image, side, mask=None):
    h,w=image.shape[:2]
    scale=min(1600,side)/max(h,w)
    if scale>1:
        scale=1
    width,height=round(w*scale),round(h*scale)
    rgb=cv2.resize(image,(width,height),interpolation=cv2.INTER_AREA) if scale<1 else image
    if mask is not None:
        mask=cv2.resize(mask,(width,height),interpolation=cv2.INTER_NEAREST)
    keys,descriptors=cv2.SIFT_create(2800,contrastThreshold=.022).detectAndCompute(
        cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),mask)
    return (np.float32([k.pt for k in keys])/scale,descriptors) if descriptors is not None else None


def route_region(image, reading, route):
    h,w=image.shape[:2]
    if min(h,w)<200 or reading.get('pixels')!=[w,h]:
        return None
    lines=[np.asarray(line['points'],dtype=np.float64)*[w,h] for line in reading.get('lines',())
           if line.get('label')==route]
    if len(lines)!=1:
        return None
    path,=lines
    if (len(path)<4 or not np.isfinite(path).all() or np.any(path<0) or np.any(path>=[w,h])):
        return None
    mask=np.zeros((h,w),np.uint8)
    cv2.polylines(mask,[path.astype(np.int32)],False,255,round(.30*min(w,h)))
    saturated=np.uint8(cv2.cvtColor(image,cv2.COLOR_RGB2HSV)[...,1]>125)
    mask[cv2.dilate(saturated,np.ones((9,9),np.uint8))>0]=0
    for line in reading.get('lines',()):
        p=np.rint(np.asarray(line['points'])*[w,h]).astype(np.int32)
        cv2.polylines(mask,[p],False,0,max(8,round(w*.007)))
    for mark in reading.get('marks',()):
        cv2.circle(mask,(round(mark['x']*w),round(mark['y']*h)),
                   max(10,round(1.8*mark['radiusPixels'])),0,-1)
    for word in reading.get('printing',()):
        x,y,X,Y=np.rint(np.asarray(word['box'])*[w,h,w,h]).astype(int)
        mask[max(0,y-3):Y+4,max(0,x-3):X+4]=0
    return path,mask


def mutual_matches(a,b):
    if not a or not b or min(len(a[0]),len(b[0]))<2:
        return []
    ap,av=a; bp,bv=b
    matcher=cv2.BFMatcher()
    ahead={p.queryIdx:p.trainIdx for p,q in matcher.knnMatch(av,bv,k=2) if p.distance<.78*q.distance}
    behind={p.queryIdx:p.trainIdx for p,q in matcher.knnMatch(bv,av,k=2) if p.distance<.78*q.distance}
    return [(ap[i],bp[j]) for i,j in ahead.items() if behind.get(j)==i]


def register_surface(source, target, path, first, second):
    """Independent feature support on the climbed corridor, not a trace projection.

    Duplicate descriptor matches are spatially deduplicated in both frames.
    Only a robust two-dimensional fit with independently measured local path
    coverage is returned. Endpoints are reported, never required or asserted.
    """
    pairs=[]
    for a in first:
        for b in second:
            for x,y in mutual_matches(a,b):
                if all(np.linalg.norm(x-p)>8 and np.linalg.norm(y-q)>5 for p,q in pairs):
                    pairs.append((x,y))
    if len(pairs)<30:
        return None
    a,b=np.float32(pairs).transpose(1,0,2)
    cv2.setRNGSeed(2026)
    H,mask=cv2.findHomography(a,b,cv2.USAC_MAGSAC,2.2,maxIters=2500,confidence=.999)
    if H is None or mask is None or not np.isfinite(H).all():
        return None
    good=mask.ravel()>0
    A,B=a[good],b[good]; h,w=source.shape[:2]; Ht,Wt=target.shape[:2]
    if (len(A)<30 or len(A)<.70*len(a) or np.min(np.ptp(A,axis=0))<.14*min(h,w) or
            np.min(np.ptp(B,axis=0))<.14*min(Ht,Wt)):
        return None
    source_hull=cv2.convexHull(A)
    target_hull=cv2.convexHull(B)
    if (cv2.contourArea(source_hull)<.012*w*h or cv2.contourArea(target_hull)<.012*Wt*Ht):
        return None
    steps=np.float32([p for x,y in zip(path,path[1:]) for p in np.linspace(x,y,max(2,round(np.linalg.norm(y-x)/15)))])
    distances=np.array([cv2.pointPolygonTest(source_hull,tuple(map(float,p)),True) for p in steps])
    projected=cv2.perspectiveTransform(steps[None],H)[0]
    valid=np.isfinite(projected).all(1)&(projected>=[0,0]).all(1)&(projected<[Wt,Ht]).all(1)
    supported=(distances>=0)&valid
    if supported.mean()<.35:
        return None
    residual=np.linalg.norm(cv2.perspectiveTransform(A[None],H)[0]-B,axis=1)
    if np.quantile(residual,.9)>2.5:
        return None
    # Both sides of the supporting route must contain features, not a nearby
    # but unrelated textured block with a one-sided extrapolation.
    local=steps[supported]
    if len(local)<8:
        return None
    nearest=np.linalg.norm(A[:,None]-local[None],axis=2).argmin(axis=1)
    near=local[nearest]
    j=nearest
    tangent=local[np.minimum(j+1,len(local)-1)]-local[np.maximum(j-1,0)]
    cross=(A[:,0]-near[:,0])*tangent[:,1]-(A[:,1]-near[:,1])*tangent[:,0]
    if min(int((cross>0).sum()),int((cross<0).sum()))<5:
        return None
    return {'correspondences':len(a),'inliers':len(A),'inlierFraction':round(len(A)/len(a),4),
            'p90ResidualPixels':round(float(np.quantile(residual,.9)),3),
            'sourceRouteInlierHullFraction':round(float(supported.mean()),4),
            'endpointDistancesToSourceHullPixels':[round(float(distances[0]),1),round(float(distances[-1]),1)],
            'sourceFrame':[w,h],'targetFrame':[Wt,Ht],
            'sourceInlierPoints':(A/[w,h]).round(7).tolist(),
            'targetInlierPoints':(B/[Wt,Ht]).round(7).tolist()}


def observations(archive, inventory, plates, overviews, documents, originals, original_rgb, *, trace_proofs):
    """Attach bounded read-only evidence to still-held rows only. Never resolve them."""
    held=defaultdict(list)
    for row in inventory:
        for view in row.get('appearances',()):
            view.pop('relatedPhotographicSurfaceEvidence',None)
        if row.get('rock') or 'physical_rock_unresolved' not in row.get('assemblyErrors',()):
            continue
        for view in row.get('appearances',()):
            if (view.get('visibility')=='visible' and view.get('trace')=='verified' and
                    view.get('traceRequirementId') and view.get('number')==row.get('number')):
                held[view['slot']].append((row,view))
    if not held:
        return
    scan={}
    peers=related_placements(archive,overviews,documents,originals,
        [p.get('gallery',{}).get('slug') for p in plates.values()],scan=scan)
    route_count=sum(len(v) for v in held.values())
    pair_count=route_count*len(peers)
    if not peers or route_count>MAX_TARGET_ROUTES or pair_count>MAX_PAIRS:
        return
    features={}
    incomplete=bool(scan['unread'])
    for peer in peers:
        try:
            raw=retained_member(archive,peer['originalSha256'],MAX_PHOTO)
            image=decode(raw)
            if image is None:
                incomplete=True
                continue
            features[peer['originalSha256']]=image,[texture(image,side) for side in sorted({min(768,max(image.shape[:2])),min(1024,max(image.shape[:2]))})]
        except (ValueError,TypeError,KeyError,OSError,cv2.error):
            incomplete=True
    for slot,rows in sorted(held.items()):
        plate=plates.get(slot)
        if not plate:
            incomplete=True
            continue
        try:
            source=original_rgb(slot)
        except (ValueError,TypeError,KeyError,OSError):
            incomplete=True
            continue
        for row,view in rows:
            reading=plate.get('reading',{})
            placements=target_scope(row,view,plate,documents)
            geometry=trace_geometry(row,view,reading,trace_proofs.get(view['traceRequirementId']))
            if not placements or not geometry:
                incomplete=True
                continue
            region=route_region(source,reading,row['number'])
            if region is None:
                incomplete=True
                continue
            path,mask=region
            try:
                first=[texture(source,side,mask) for side in (512,768,1024)]
            except (ValueError,cv2.error):
                incomplete=True
                continue
            matches=[]
            for peer in peers:
                if peer['originalSha256']==view['originalSha256'] or peer['originalSha256'] not in features:
                    continue
                target,second=features[peer['originalSha256']]
                try:
                    proof=register_surface(source,target,path,first,second)
                except (ValueError,cv2.error):
                    incomplete=True
                    continue
                if proof:
                    matches.append({'peer':peer,'registration':proof})
            if matches:
                view['relatedPhotographicSurfaceEvidence']={
                    'recipe':RECIPE,'status':'partial_source_surface_observed','number':row['number'],
                    'sourceOriginalSha256':view['originalSha256'],'traceRequirementId':view['traceRequirementId'],
                    'sourcePlacement':view.get('source'),'bilingualSourcePlacements':placements,
                    'sourceGeometrySha256':geometry,'rowName':row.get('name'),
                    'nameDisagreement':any(normalized(p['printedName'] or '')!=normalized(row.get('name') or '') for p in placements),
                    'matches':matches,'comparedPeerCount':len(features),
                    'parentUnresolved':True,'locationUnresolved':True,'independentRouteGeometryUnchanged':True}
    return {'complete':not incomplete and len(features)==len(peers)==scan['expected'],
            'peerSha256':sorted(features)}


def cached_observations(version, section, manifest_sha, gallery_sha, inventory, plates,
                        overviews, documents, originals, archive, original_rgb, *, reader):
    """Durably reuse exact current positive observations, not approvals.

    An unread or incomplete capture never creates an observation cache. A complete
    negative is only a record of this scan, not source absence. Every cache hit
    still reopens the exact retained source and comparison bytes.
    """
    from psycopg.types.json import Jsonb
    from rockingest_engine.db import connect, digest, foreground_unit, stable_id
    rows={};owners={}
    bindings=[]
    for row in inventory:
        for view in row.get('appearances',()):
            view.pop('relatedPhotographicSurfaceEvidence',None)
        if row.get('rock') or 'physical_rock_unresolved' not in row.get('assemblyErrors',()):
            continue
        for view in row.get('appearances',()):
            if view.get('trace')!='verified' or not view.get('traceRequirementId') or view['slot'] not in plates:
                continue
            key=view['traceRequirementId']
            if key in rows:
                return
            rows[key]=view;owners[key]=row
            bindings.append((key,row.get('subjectId'),row.get('number'),row.get('name'),
                             {k:view.get(k) for k in ('slot','quote','source','number','visibility','originalSha256')},
                             digest(plates[view['slot']]['reading'])))
    if not rows or not overviews:
        return
    scope={'contract':RECIPE,'versionId':str(version['id']),'originalSha256':version['sha256'],
           'section':section,'manifestSha256':manifest_sha,'gallerySupplementSha256':gallery_sha,'reader':reader,
           'bindings':sorted(bindings,key=lambda v:v[0]),
           'pages':sorted((d['url'],d['originalSha256'],digest(d['blocks'])) for d in [*overviews,*documents])}
    kind='website_related_surface_observation'
    key=digest(scope); identifier=stable_id(version['id'],kind,key)
    with connect() as db:
        trace_proofs={str(item['id']):item for item in db.execute(
            """SELECT id,input,receipt,state FROM climb_requirements WHERE version_id=%s
            AND kind='source_appearance_trace' AND id=ANY(%s::uuid[])""",(version['id'],sorted(rows))).fetchall()}
        found=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()
    if set(trace_proofs)!=set(rows):
        return
    if found and (receipt:=found.get('receipt')):
        if (set(receipt)!={'scopeSha256','views','peerSha256'} or receipt['scopeSha256']!=key or
                not isinstance(receipt['views'],dict) or not isinstance(receipt['peerSha256'],list) or
                not receipt['peerSha256']):
            raise ValueError('related_surface_observation_cache_conflict')
        current=[]
        try:
            geometry_by_trace={}
            for trace,row in owners.items():
                view=rows[trace]
                plate=plates[view['slot']]
                proof=trace_proofs[trace]
                geometry=trace_geometry(row,view,plate['reading'],proof)
                if not geometry or not target_scope(row,view,plate,documents):
                    return
                geometry_by_trace[trace]=geometry
            for slot in {view['slot'] for view in rows.values()}:
                original_rgb(slot)
            for sha in receipt['peerSha256']:
                retained_member(archive,sha,MAX_PHOTO)
            for trace,evidence in receipt['views'].items():
                if (trace not in rows or evidence['traceRequirementId']!=trace or
                        evidence['sourceOriginalSha256']!=rows[trace]['originalSha256'] or
                        geometry_by_trace[trace]!=evidence.get('sourceGeometrySha256') or
                        any(match['peer']['originalSha256'] not in receipt['peerSha256'] for match in evidence['matches'])):
                    raise ValueError('related_surface_observation_cache_conflict')
                current.append((rows[trace],evidence))
        except (ValueError,TypeError,KeyError,OSError):
            return
        for view,evidence in current:
            view['relatedPhotographicSurfaceEvidence']=evidence
        return
    scan=observations(archive,inventory,plates,overviews,documents,originals,original_rgb,trace_proofs=trace_proofs)
    values={trace:view['relatedPhotographicSurfaceEvidence'] for trace,view in rows.items()
            if view.get('relatedPhotographicSurfaceEvidence')}
    if not scan or not scan['complete']:
        return
    receipt={'scopeSha256':key,'views':values,'peerSha256':scan['peerSha256']}
    with connect() as db:
        actual=foreground_unit(db,version['id'],kind,key,{'scopeSha256':key,'section':section})
        result=db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',
                          (Jsonb(receipt),actual))
        if not result.rowcount and db.execute('SELECT receipt FROM units WHERE id=%s',(actual,)).fetchone()['receipt']!=receipt:
            raise ValueError('related_surface_observation_cache_conflict')
