"""Bind a separately numbered panorama wall using terrain and its own painted routes."""
from collections import Counter, defaultdict

import cv2
import numpy as np
from scipy.spatial import cKDTree

from numbered_web_photo import HUES, colour_mask, verified_number
from rockingest_engine import semantics
from rockingest_engine.web_sector_reading import cited, normalized, place_name
from solid_web_lines import dense_path
from website_printed_grades import grade_key
from website_swatch_numbers import bitmap_crops, glyph_atlas, placed_disc
from website_wall_paint import native_paths, numbered_marks, printed_grades

RECIPE = 'photographed-wall-local-correspondence-v1'
MAX_FRAME_PIXELS = 42_000_000


def pixels(rgb):
    return np.array(rgb.shape[:2][::-1])


def texture(rgb, reading, width, *, origin=(0,0), frame=None, hull=None):
    scale=min(1.,width/rgb.shape[1])
    resized=cv2.resize(rgb,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA) if scale<1 else rgb
    w,h=pixels(resized)
    original=pixels(rgb) if frame is None else frame
    offset=np.asarray(origin)
    hsv=cv2.cvtColor(resized,cv2.COLOR_RGB2HSV)
    mask=np.uint8(hsv[...,1]<160)*255
    for mark in reading['marks']:
        point=np.rint((np.array([mark['x'],mark['y']])*original-offset)*scale).astype(int)
        cv2.circle(mask,tuple(point),max(2,round(1.7*scale*mark['radiusPixels'])),0,-1)
    for word in reading.get('printing',()):
        x,y,X,Y=np.rint((np.asarray(word['box'])*np.tile(original,2)-np.tile(offset,2))*scale).astype(int)
        if max(x,y)>=-max(w,h) and X>=0 and Y>=0 and x<w and y<h:
            mask[max(0,y-3):Y+3,max(0,x-3):X+3]=0
    if hull is not None:
        region=np.zeros((h,w),np.uint8)
        cv2.fillConvexPoly(region,np.rint(hull*scale).astype(np.int32),255)
        radius=round(.076*w)
        mask &= cv2.dilate(region,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,)*2))
    detector=cv2.SIFT_create(8500,contrastThreshold=.018)
    keypoints,vectors=detector.detectAndCompute(cv2.cvtColor(resized,cv2.COLOR_RGB2GRAY),mask)
    return (np.float32([key.pt for key in keypoints])/scale,vectors) if vectors is not None else None


def reciprocal(a, b):
    if a is None or b is None or min(len(a[0]),len(b[0]))<2:
        return []
    x,xd=a
    y,yd=b
    search=cv2.BFMatcher()
    forward={m.queryIdx:m.trainIdx for m,n in search.knnMatch(xd,yd,k=2) if m.distance<.80*n.distance}
    reverse={m.queryIdx:m.trainIdx for m,n in search.knnMatch(yd,xd,k=2) if m.distance<.84*n.distance}
    return [(x[i],y[j]) for i,j in forward.items() if reverse.get(j)==i]


def terrain_consensus(pairs, source_width, target_width, minimum):
    if len(pairs)<minimum:
        return None
    a,b=np.float32(pairs).transpose(1,0,2)
    fit,mask=cv2.findHomography(a,b,cv2.USAC_MAGSAC,.0025*target_width)
    if fit is None or mask is None:
        return None
    good=mask.ravel()!=0
    spread=np.ptp(b[good],axis=0) if good.any() else np.zeros(2)
    if (good.sum()<minimum or np.ptp(a[good],axis=0).min()<.18*source_width or spread.min()<.10*target_width):
        return None
    return a,b,fit,good


def terrain_fit(pairs, source_width, target_width, minimum):
    accepted=terrain_consensus(pairs,source_width,target_width,minimum)
    if accepted is None:
        return None
    _,target,_,good=accepted
    return accepted if np.ptp(target[good],axis=0).max()>=.17*target_width else None


def project(points, fit):
    return cv2.perspectiveTransform(np.float32(points).reshape(1,-1,2),fit)[0]


def register_wall(close, wide, first, last, hull):
    af,bf=pixels(close),pixels(wide)
    initial=reciprocal(texture(close,first,1850,hull=hull),texture(wide,last,2600))
    coarse=terrain_consensus(initial,af[0],bf[0],18)
    if not coarse:
        return None
    _,points,fit,inliers=coarse
    boundary=project(hull,fit)
    if (not np.isfinite(boundary).all() or np.ptp(boundary,axis=0).min()<.10*bf[0] or
            np.ptp(boundary,axis=0).max()>.54*bf[0]):
        return None
    span=np.ptp(points[inliers],axis=0)
    bootstrap=None
    if span.max()<.17*bf[0]:
        # A small wall can occupy a tight part of an otherwise wide frame. Use
        # a two-dimensional texture footprint to localize a crop, then fit that
        # crop again with the ordinary, stricter terrain gate below.
        if not cv2.isContourConvex(boundary):
            return None
        area=cv2.contourArea(boundary)
        inlier_hull=cv2.convexHull(points[inliers])
        overlap,_=cv2.intersectConvexConvex(inlier_hull,boundary)
        if not area or overlap<.30*area:
            return None
        bootstrap={'inliers':int(inliers.sum()),'correspondences':len(initial),
                   'targetSpanPixels':span.round(2).tolist(),'wallHullCoverage':round(overlap/area,4)}
    lo=np.maximum(0,(boundary.min(0)-.048*bf).astype(int))
    hi=np.minimum(bf,(boundary.max(0)+.044*bf).astype(int))
    x,y=lo
    X,Y=hi
    region=wide[y:Y,x:X]
    if not 75_000<region.shape[0]*region.shape[1]<=6_000_000:
        return None
    dst=texture(region,last,round(.75*region.shape[1]),origin=lo,frame=bf)
    pairs=[]
    for width in (1440,1040,800):
        pairs.extend(reciprocal(texture(close,first,width),dst))
    if len(pairs)<36:
        return None
    # Do not let repeated features across descriptor scales pad either census.
    source,target=np.float32(pairs).transpose(1,0,2)
    ids=np.unique(np.rint(source/10),axis=0,return_index=True)[1]
    model=terrain_fit(np.stack([source[ids],target[ids]],axis=1),af[0],region.shape[1],36)
    if not model:
        return None
    source,target,fit,good=model
    core=int(good.sum())
    residual=target-project(source,fit)
    error=np.linalg.norm(residual,axis=1)
    eligible=np.flatnonzero(error<.065*np.linalg.norm(pixels(region)))
    tree=cKDTree(source[eligible])
    for i,close_points in enumerate(tree.query_ball_point(source[eligible],.105*af[0])):
        neighbours=eligible[close_points]
        agreeing=neighbours[np.linalg.norm(residual[neighbours]-residual[eligible[i]],axis=1)<.0082*region.shape[1]]
        if len(agreeing)>=4 and min(np.ptp(source[agreeing],axis=0))>.012*af[0]:
            good[agreeing]=True
    tree=cKDTree(source[good])
    delta=residual[good]

    def estimate(points):
        distances,ids=tree.query(points,k=8)
        weights=1/np.maximum(distances,3)**2
        local=(delta[ids]*weights[:,:,None]).sum(1)/weights.sum(1)[:,None]
        return project(points,fit)+local+lo,distances[:,0]/af[0]

    limits=[*lo.tolist(),*hi.tolist()]
    evidence={'coreMatches':core,'localMatches':int(good.sum()),'cropPixels':limits,
              'relativeCoreScale':round(float(np.ptp(source[good],axis=0).min()/af[0]),4)}
    if bootstrap is not None:
        evidence['bootstrap']=bootstrap
    return estimate,limits,evidence


def terrain_path(line, frame, estimate):
    points=dense_path(np.asarray(line['points'])*frame)[::max(3,round(frame[0]/235))]
    end=np.asarray(line['points'][-1])*frame
    if np.linalg.norm(points[-1]-end)>.1:
        points=np.vstack([points,end])
    target,gap=estimate(points)
    support=gap<=.13
    return target,support,gap


def pair_paths(anchors, native, grades, estimate, close_frame):
    paths={label:cKDTree(path['dense']) for label,path in native.items()}
    candidates={}
    unresolved={}
    for number,record in anchors.items():
        line=record['line']
        projected,supported,gap=terrain_path(line,close_frame,estimate)
        if (supported.mean()<.70 or min(gap[0],gap[-1])>.10):
            unresolved[number]={'code':'wide_wall_local_texture_unverified'}
            continue
        matches=[]
        for label,tree in paths.items():
            wide=native[label]
            grade=grades.get(label)
            if not grade or grade_key(grade['grade']).casefold()!=record['grade'] or wide['mark']['colour']!=line['colour']:
                continue
            radius=wide['mark']['radiusPixels']
            start,finish=np.linalg.norm(projected[[0,-1]]-wide['dense'][[0,-1]],axis=1)/radius
            p75,p90=np.percentile(tree.query(projected[supported])[0],[75,90])/radius
            if start<=4.2 and finish<=2.5 and p75<=1.45 and p90<=2.2:
                matches.append((label,{'footErrorRadii':round(float(start),3),'stationErrorRadii':round(float(finish),3),
                    'pathP90Radii':round(float(p90),3),'localSupportFraction':round(float(supported.mean()),3)}))
        if len(matches)==1:
            candidates[number]=matches[0]
        elif len(matches)>1:
            unresolved[number]={'code':'wide_wall_route_identity_ambiguous','candidateNumbers':[n for n,_ in matches]}
    claims=Counter(label for label,_ in candidates.values())
    for number,(label,_) in candidates.items():
        if claims[label]>1:
            unresolved[number]={'code':'wide_wall_stroke_matches_multiple_catalogue_rows','candidateNumbers':[label]}
    return {n:(label,reading) for n,(label,reading) in candidates.items() if claims[label]==1},unresolved


def placement(slot, gallery, documents):
    found=[]
    for doc in documents:
        blocks=[b for b in doc['blocks'] if (item:=b.get('galleryItem')) and item['index']==slot-1 and
                all(item.get(k)==gallery.get(k) for k in ('index','slug','assetUrl','title','caption'))]
        if len(blocks)!=1:
            return []
        cite=cited(blocks[0],doc)
        if cite.get('sourceUrl')!=doc['url'] or not cite.get('sourceSha256') or cite['sourceSha256']!=doc.get('originalSha256'):
            return []
        found.append(cite)
    return found


def citation_key(cite):
    return cite['language'],cite['sourceUrl'],cite['sourceSha256']


def close_roster(entries, place, slot, gallery, placements):
    scope={citation_key(cite) for cite in placements}
    result=defaultdict(list)
    for entry in entries:
        if entry['place']!=place or not entry.get('name') or not entry['label'].isdigit():
            continue
        label=entry['label']
        name=normalized(entry['name'])
        rows=entry['table']
        refs=[ref for ref in entry['legends'] if ref['slot']==slot]
        if (len(rows)!=len(scope) or len(refs)!=len(scope) or {citation_key(r['citation']) for r in rows}!=scope or
                {citation_key(r['citation']) for r in refs}!=scope or any(ref['label']!=label or ref['slug']!=gallery['slug'] or
                normalized(ref.get('name') or '')!=name or ref.get('embeddedKey') or ref['citation'] not in placements for ref in refs)):
            continue
        states={row.get('publisherRecord',{}).get('sourceRowId') for row in rows}
        grade=grade_key(rows[0]['fields']['Grade']).casefold()
        if (not grade or len(states)!=1 or None in states or any(r['fields']['Type'].strip().casefold()!='single' or
                r['fields']['#']!=label or r['fields']['Sub Sector']!=place or normalized(r['fields']['Route Name'])!=name or
                grade_key(r['fields']['Grade']).casefold()!=grade for r in rows) or
                any(grade_key(ref['grade']).casefold()!=grade for ref in refs)):
            continue
        result[label].append({'name':entry['name'],'grade':grade,'catalogue':[row['citation'] for row in rows],
                              'captions':refs,'sourceRowId':next(iter(states))})
    return {label:rows[0] for label,rows in result.items() if len(rows)==1}


def close_paths(reading, roster):
    marks=defaultdict(list)
    for mark in reading['marks']:
        if mark['label'] in roster and verified_number(mark):
            marks[mark['label']].append(mark)
    candidates=defaultdict(list)
    frame=np.asarray(reading['pixels'])
    for line in reading['lines']:
        label=line['label']
        proof=line.get('stationProof') or {}
        if (len(marks[label])==1 and proof.get('originalSha256')==reading['originalSha256'] and
                proof.get('number')==label and proof.get('finish')==line['points'][-1]):
            candidates[label].append({'line':line,'mark':marks[label][0],'dense':dense_path(np.asarray(line['points'])*frame)})
    paths={label:items[0] for label,items in candidates.items() if len(items)==1}
    grades=printed_grades(paths,reading.get('printing',()),frame)
    grades.update(reading.get('locatedGrades',{}))
    qualified={label:{**roster[label],'line':data['line'],'photographedGrade':grades[label]}
               for label,data in paths.items() if label in grades and grade_key(grades[label]['grade']).casefold()==roster[label]['grade']}
    return marks,paths,qualified


def photographed_disc_centre(rgb, mark, frame, hull):
    """Measure a painted, upward-starting disc without certifying its numeral."""
    label=mark['label']
    colour=mark['colour']
    if (colour not in HUES or mark.get('ocr')!=label or mark.get('glyph')!=label or
            mark.get('singleOcr')!=label or mark.get('contourGlyph')!=label):
        return None
    x,y=np.rint(np.array([mark['x'],mark['y']])*frame).astype(int).tolist()
    radius=round(mark['radiusPixels'])
    if (not 8<=radius<=.03*frame[0] or not(radius<=x<frame[0]-radius and radius<=y<frame[1]-radius) or
            cv2.pointPolygonTest(hull,(x,y),True)<-.11*frame[0]):
        return None
    crop=rgb[y-radius:y+radius+1,x-radius:x+radius+1]
    dy,dx=np.ogrid[-radius:radius+1,-radius:radius+1]
    distance=np.hypot(dx,dy)/radius
    ring=(.60<=distance)&(distance<=.81)
    paint=ring&(colour_mask(cv2.cvtColor(crop,cv2.COLOR_RGB2HSV),colour)!=0)
    if paint.sum()<.8*ring.sum():
        return None
    pigment=tuple(np.rint(np.median(crop[paint],axis=0)).astype(int))
    measured=placed_disc(rgb,pigment,x,y,radius)
    if not measured:
        return None
    cx,cy,r,_,_,exits=measured
    if (np.hypot(cx-x,cy-y)>.3*radius or len(exits)!=1 or exits[0]['outerPoint'][1]>=cy-.5*r or
            sum(len(pieces)==len(label) for _,_,pieces in bitmap_crops(rgb,cx,cy,r))<2):
        return None
    return [cx,cy]


def registered_mark(mark, predicted, gaps, competitors):
    distance=np.linalg.norm(predicted-np.asarray(mark['centre']),axis=1)
    order=distance.argsort()
    if len(order)<2:
        return False
    closest,second=order[:2]
    radius=mark['radiusPixels']
    return (gaps[closest]<=.12 and distance[closest]<=3.65*radius and
            distance[second]-distance[closest]>.75*radius and competitors>=3)


def read_wall(close, wide, first, last, roster):
    source_size,target_size=pixels(close),pixels(wide)
    if source_size.tolist()!=first['pixels'] or target_size.tolist()!=last['pixels']:
        return {},{},'wall_original_dimensions_disagree'
    marks,paths,anchors=close_paths(first,roster)
    places=[(m['x'],m['y']) for m in first['marks'] if m.get('label') in roster and verified_number(m)]
    places.extend(path['line']['points'][-1] for path in paths.values())
    if len(places)<8 or min(np.ptp(places,axis=0))<.12:
        return {},{},'close_wall_has_too_few_independent_landmarks'
    hull=cv2.convexHull(np.float32(places)*np.float32(source_size)).reshape(-1,2)
    # Other physically located discs can frame the wall and disambiguate a
    # neighbouring wall's mark. They never enter close_paths or certify a row.
    situated=[point for mark in first['marks'] if mark.get('label') in roster and not marks.get(mark['label'])
              and (point:=photographed_disc_centre(close,mark,source_size,hull)) is not None]
    if situated:
        hull=cv2.convexHull(np.float32([*hull,*situated])).reshape(-1,2)
    result=register_wall(close,wide,first,last,hull)
    if not result:
        return {},{},'terrain_registration_unverified'
    estimate,box,matches=result
    colours={p['line']['colour'] for p in paths.values()}
    atlas=glyph_atlas(close,first['marks'])
    for char,examples in glyph_atlas(wide,last['marks']).items():
        atlas[char].extend(examples)
    observed=[]
    target_paths=defaultdict(list)
    for colour in sorted(colours):
        pigment=last['panorama']['pigments'].get(colour)
        radii=[m['radiusPixels'] for m in last['marks'] if m['colour']==colour and verified_number(m)]
        if not pigment or len(radii)<3:
            continue
        numbers=numbered_marks(wide,box,pigment,colour,float(np.median(radii)),atlas)
        observed.extend(numbers)
        for label,path in native_paths(wide,box,pigment,colour,numbers).items():
            target_paths[label].append(path)
    target_paths={label:items[0] for label,items in target_paths.items() if len(items)==1}
    grades=printed_grades(target_paths,last['printing'],target_size)
    pairs,holds=pair_paths(anchors,target_paths,grades,estimate,source_size)
    for number in roster.keys()-pairs.keys()-holds.keys():
        if number not in paths:
            holds[number]={'code':'close_number_or_station_unverified'}
        elif number not in anchors:
            holds[number]={'code':'close_photographed_grade_unverified'}
        else:
            position,gaps=estimate([paths[number]['dense'][0]])
            signs=[m['label'] for m in observed if np.linalg.norm(np.asarray(m['centre'])-position[0])<=4.2*m['radiusPixels']]
            if not signs or gaps[0]>.13:
                reason='wide_local_printed_number_unverified'
            elif any(n in target_paths and n in grades for n in signs):
                reason='wide_grade_or_stroke_disagrees'
            else:
                reason='wide_stroke_belay_or_grade_unverified'
            holds[number]={'code':reason,'candidateNumbers':sorted(set(signs))}
    marker_points=np.array([[m[0]['x'],m[0]['y']] for m in marks.values() if len(m)==1])*source_size
    if situated:
        marker_points=np.vstack([marker_points,situated])
    predicted,gaps=estimate(marker_points)
    claimed=[mark for mark in observed if registered_mark(mark,predicted,gaps,len(pairs))]
    return {number:{'mark':target_paths[alias]['mark'],'grade':grades[alias],'finish':target_paths[alias]['finish'],
            'points':(target_paths[alias]['points']/target_size).round(7).tolist(),'measurement':proof}
            for number,(alias,proof) in pairs.items()}, {**matches,'marks':claimed,'routeHolds':holds}, None


def recover_cross_view_walls(entries, plates, documents, original_rgb):
    if len(documents)<2 or len({d['language'] for d in documents})!=len(documents):
        return []
    source_slots=defaultdict(list)
    panoramas={}
    sources={}
    for slot,plate in plates.items():
        reading=plate['reading']
        reading.pop('crossViewRoutes',None)
        reading.pop('foreignWallMarks',None)
        gallery=plate['gallery']
        title=gallery.get('title') or ''
        heads={place_name(part) for part in title.split('&') if place_name(part)}
        if (not heads or not reading.get('marks') or not gallery.get('assetUrl') or
                gallery['assetUrl']!=plate['original'].get('url') or
                reading.get('originalSha256')!=plate['original'].get('original')):
            continue
        citations=placement(slot,gallery,documents)
        if not citations:
            continue
        sources[slot]=citations
        if len(heads)>1 and reading.get('panorama'):
            panoramas[slot]=heads
        elif len(heads)==1 and not reading.get('panorama'):
            source_slots[next(iter(heads))].append(slot)
    updates=[]
    for target,heads in sorted(panoramas.items()):
        last=plates[target]['reading']
        updates_for_photo=[]
        excluded=[]
        for place in sorted({e['place'] for e in entries if place_name(e['place']) in heads}):
            possible=[]
            for slot in source_slots[place_name(place)]:
                plate=plates[slot]
                roster=close_roster(entries,place,slot,plate['gallery'],sources[slot])
                if len(roster)>=4 and not any(ref['slot']==target for e in entries if e['place']==place and e['label'] in roster
                                             for ref in e['legends']):
                    possible.append((slot,roster))
            if len(possible)!=1:
                continue
            (slot,roster),=possible
            first=plates[slot]['reading']
            if first['originalSha256']==last['originalSha256']:
                continue
            if max(np.prod(first['pixels']),np.prod(last['pixels']))>MAX_FRAME_PIXELS:
                pairs,terrain,issue={}, {}, 'wall_original_exceeds_analysis_bound'
            else:
                pairs,terrain,issue=read_wall(original_rgb(slot),original_rgb(target),first,last,roster)
            if len(pairs)<3:
                issue=issue or 'wall_has_too_few_independently_paired_strokes'
                pairs={}
            else:
                excluded.extend([{**m,'place':place,'closeOriginalSha256':first['originalSha256']}
                                 for m in terrain['marks']])
            for number,binding in roster.items():
                proof={'recipe':RECIPE,'place':place,'catalogueNumber':number,'name':binding['name'],
                       'closeSlot':slot,'closeOriginalSha256':first['originalSha256'],'slot':target,
                       'originalSha256':last['originalSha256'],'sourceRowId':binding['sourceRowId'],
                       'closeCitations':binding['captions'],'catalogueCitations':binding['catalogue'],
                       'wideCitations':sources[target],'terrain':{k:v for k,v in terrain.items() if k not in ('marks','routeHolds')}}
                pair=pairs.get(number)
                if pair and any(l['label']==pair['mark']['label'] for l in last['lines']):
                    proof['hold']='wide_printed_number_collides_with_another_staged_line'
                elif pair:
                    proof['stroke']=pair
                else:
                    reasons=terrain.get('routeHolds',{}).get(number,{})
                    proof['hold']=issue or reasons.get('code','wide_wall_route_identity_unverified')
                    if 'candidateNumbers' in reasons:
                        proof['candidateNumbers']=reasons['candidateNumbers']
                updates_for_photo.append(proof)
        if updates_for_photo:
            numbers=Counter(p['stroke']['mark']['label'] for p in updates_for_photo if p.get('stroke'))
            for proof in updates_for_photo:
                if (stroke:=proof.get('stroke')) and numbers[stroke['mark']['label']]>1:
                    proof.pop('stroke')
                    proof['hold']='wide_printed_number_collides_with_another_staged_line'
            last['crossViewRoutes']=updates_for_photo
            last['foreignWallMarks']=[m for m in excluded if not any(other['place']!=m['place'] and
                other['colour']==m['colour'] and np.linalg.norm(np.asarray(other['centre'])-m['centre'])<m['radiusPixels']
                for other in excluded)]
            updates.append(target)
    return updates


def foreign_wall_mark(reading, mark):
    if not reading.get('foreignWallMarks'):
        return False
    w,h=reading['pixels']
    position=np.array([mark['x']*w,mark['y']*h])
    return any(mark.get('label')==other['label'] and mark.get('colour')==other['colour'] and
               np.linalg.norm(position-other['centre'])<=.72*other['radiusPixels']
               for other in reading.get('foreignWallMarks',()))


def visual_fields(photo, ref, plate):
    proof=ref['crossViewWall']
    stroke=proof['stroke']
    mark=stroke['mark']
    reading=plate['reading']
    w,h=reading['pixels']
    if (proof['originalSha256']!=photo['sha256'] or proof['originalSha256']!=reading['originalSha256'] or
            ref['citation'] not in proof['wideCitations'] or ref['label']!=mark['label']):
        raise ValueError('Registered wall drawing cites a different original or number')
    x,y=mark['centre']
    radius=mark['radiusPixels']
    cite=semantics.citation(photo,ref['quote'],{'x':(x-radius)/w,'y':(y-radius)/h,'width':2*radius/w,'height':2*radius/h})
    cite['locator'].update(plate.get('supplementReceipt') or {})
    cite['locator'].update(crossViewWall=proof,gallerySlot=proof['slot'],sourceOriginalSha256=proof['originalSha256'],
                           printedLabel=mark['label'],sourceBlock=ref['citation'])
    points=[{'x':a,'y':b} for a,b in stroke['points']]
    fields={'imageSha256':photo['image_blob'],'meaning':proof['name'],'label':mark['label']}
    return cite,{'rock_photo':{**fields,'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]}},
                 'topo_line':{**fields,'geometry':{'type':'polyline','points':points}}}


def cleaning_input(plate):
    reading=plate['reading']
    proofs=[p for p in reading.get('crossViewRoutes',()) if p.get('stroke')]
    if not proofs:
        return plate
    lines=list(reading['lines'])
    marks=list(reading['marks'])
    for proof in proofs:
        stroke=proof['stroke']
        mark=stroke['mark']
        lines.append({'label':mark['label'],'colour':mark['colour'],'points':stroke['points'],
                      'originalSha256':proof['originalSha256'],'crossViewWall':proof})
        if not any(foreign_wall_mark({'pixels':reading['pixels'],'foreignWallMarks':[mark]},old) for old in marks):
            marks.append(mark)
    return {**plate,'reading':{**reading,'lines':lines,'marks':marks}}
