"""Read a separately numbered, graded ascent joining another line below a terminal ring."""
from collections import Counter, defaultdict
import re

import cv2
import numpy as np
from scipy.spatial import cKDTree

from numbered_web_photo import colour_mask, glyph_bitmap, ocr_discs, read_disc, topology_digit, verified_number
from rockingest_engine.web_sector_reading import caption_rows, normalized
from solid_web_lines import centre_path
from website_pitch_topo import ink_graph, segment_options, simplified
from website_printed_grades import grade_key
from website_station_branches import numeral_disc

RECIPE = 'numbered-graded-ascending-join-v1'
GRADE = re.compile(r'(?:[1-9][abc][+-]?|[ivx]+[+-]?)',re.I)
ROPED_TYPES = {'single','multipitch'}


def touching_disc(rgb, word, radius, marks):
    """Two touching numeral discs can share a contour while retaining separate ink and glyphs."""
    h,w = rgb.shape[:2]
    box = np.array(word['box'])*[w,h,w,h]
    x,y = np.rint((box[:2]+box[2:])/2).astype(int)
    r = round(radius)
    if r<6 or min(x,y,w-1-x,h-1-y)<2*r or not .55*r <= box[3]-box[1] <= 1.55*r:
        return None
    neighbours = [m for m in marks if verified_number(m) and m['label']!=word['text'] and
                  1.35*r <= np.linalg.norm(np.array([m['x']*w,m['y']*h])-[x,y]) <= 2.25*r]
    if len(neighbours)!=1:
        return None
    colour = neighbours[0]['colour']
    hsv = cv2.cvtColor(rgb[y-r:y+r+1,x-r:x+r+1],cv2.COLOR_RGB2HSV)
    yy,xx=np.ogrid[-r:r+1,-r:r+1]
    glyph = glyph_bitmap(rgb,x,y,r)
    fill = colour_mask(hsv,colour)!=0
    interior = xx*xx+yy*yy <= (.88*r)**2
    if glyph is None or fill[interior].mean()<.52 or (fill | (glyph>0))[interior].mean()<.75:
        return None
    shape = read_disc(glyph,topology_digit)
    if not shape or shape[0]!=word['text']:
        return None
    optical = ocr_discs([glyph],single=True).get(0)
    if not optical:
        return None
    mark = dict(label=word['text'],colour=colour,x=float(x/w),y=float(y/h),radiusPixels=float(radius),
                singleOcr=optical[0],singleOcrConfidence=optical[1],contourGlyph=shape[0],contourScore=shape[1],
                printingBox=word['box'],touchingNumeral=neighbours[0]['label'])
    return mark if verified_number(mark) else None


def foot_mark(rgb, reading, label):
    marks = [m for m in reading['marks'] if verified_number(m)]
    known = [m for m in marks if m['label']==label]
    if known or not marks:
        return known[0] if len(known)==1 else None
    words = [word for word in reading['printing'] if word['text']==label]
    if len(words)!=1:
        return None
    [word] = words
    radius = float(np.median([m['radiusPixels'] for m in marks]))
    return numeral_disc(rgb,word,radius,reading['panorama']['pigments']) or touching_disc(rgb,word,radius,marks)


def grade_witness(path, printing, grade, number, radius):
    witnesses = []
    for word in printing:
        if (not word['recognized'] or grade_key(word['text']).casefold()!=grade or
                word.get('printedLabel') not in (None,number)):
            continue
        distance = np.linalg.norm(path-word['centre'],axis=1)
        witness = int(distance.argmin())
        if distance[witness]<=1.85*radius and np.linalg.norm(path[witness]-path[0])>=2*radius:
            witnesses.append((witness,word))
    return witnesses[0] if len(witnesses)==1 else None


def confluence(path, neighbour, own_witness, other_witness, radius):
    distance,near = cKDTree(neighbour).query(path)
    separated = np.flatnonzero(distance>.4*radius)
    if not len(separated):
        return None
    join = int(separated[-1]+1)
    exact = int(np.flatnonzero(distance>0)[-1]+1)
    if (join>=len(path)-2 or exact>=len(path)-2 or path[exact][1]-path[-1][1]<1.6*radius or
            not (own_witness < join and other_witness < near[join])):
        return None
    # Both grades must belong to separate ascending approaches. The only
    # common suffix then rises from the junction to the first ring.
    if (path[join][1]-path[-1][1]<2*radius or path[join:,1].max()>path[join][1]+.55*radius or
            path[own_witness][1]-path[join][1]<radius or neighbour[other_witness][1]-path[join][1]<radius or
            distance[own_witness]<1.4*radius or cKDTree(path).query(neighbour[other_witness])[0]<1.4*radius):
        return None
    return join


def landing_tip(image, path, start, radius, discs, colour):
    """Include a short measured foot beside its disc when the ink continues below the numeral."""
    if not start.get('touchingNumeral'):
        return path
    x,y = path[0]
    r = round(radius)
    h,w=image.shape[:2]
    left,top = max(0,x-3*r),max(0,y-3*r)
    right,bottom = min(w,x+3*r+1),min(h,y+3*r+1)
    if right-left<3*r or bottom-top<3*r:
        return None
    mask = colour_mask(cv2.cvtColor(image[top:bottom,left:right],cv2.COLOR_RGB2HSV),colour)
    offset = np.array([left,top])
    yy,xx=np.indices(mask.shape)
    clearance = (yy+top>=y+.9*r)&(yy+top<=y+2.25*r)&(np.abs(xx+left-x)<=1.55*r)
    for a,b,disc,_ in discs:
        clearance &= ((xx+left-a)**2+(yy+top-b)**2)>=(1.18*disc)**2
    seed_y,seed_x=np.nonzero((mask>0)&clearance)
    if not len(seed_y):
        return None
    lowest=seed_y.max()
    tips=seed_x[seed_y>=lowest-1]
    if tips.max()-tips.min()>.45*r:
        return None
    tip=(round(float(np.median(tips))),int(lowest))
    attach=next((i for i,p in enumerate(path) if p[1]<y-1.6*r and left<=p[0]<right and top<=p[1]),None)
    if attach is None:
        return None
    for a,b,disc,label in discs:
        if label!=start['label']:
            cv2.circle(mask,(a-left,b-top),round(.78*disc),0,-1)
    end=tuple(path[attach]-offset)
    cv2.circle(mask,end,1,255,-1)
    segment=np.asarray(centre_path(mask,tip,end),np.int32)
    if len(segment)<3 or segment[:,1].min()<end[1]-.5*r or segment[:,1].max()>tip[1]+.4*r:
        return None
    return np.vstack([segment[:-1]+offset,path[attach:]])


def read_join(rgb, reading, mark, grade, neighbours, *, holds=None):
    def unresolved(code, **details):
        if holds is not None:
            holds.append({'code':code,'label':mark['label'],'point':[mark['x'],mark['y']],
                          'originalSha256':reading['originalSha256'],'expectedGrade':grade,'numeralEvidence':mark,**details})
        return None

    h,w=rgb.shape[:2]
    radius=mark['radiusPixels']
    if not 6<=radius<=90:
        return unresolved('graded_join_frame_unresolved')
    x,y=np.rint(np.array([mark['x'],mark['y']])*[w,h]).astype(int)
    left,top=max(0,round(x-23*radius)),max(0,round(y-28*radius))
    right,bottom=min(w,round(x+23*radius)),min(h,round(y+16*radius))
    scale=min(1.,10/radius)
    width,height=round((right-left)*scale),round((bottom-top)*scale)
    if min(width,height)<8*radius*scale:
        return unresolved('graded_join_frame_unresolved')
    image=cv2.resize(rgb[top:bottom,left:right],(width,height),interpolation=cv2.INTER_AREA)
    frame=np.array([width,height]); full=np.array([w,h]); offset=np.array([left,top])
    scale=frame/[right-left,bottom-top]
    r=radius*scale.mean()
    def local(u,v):
        return np.rint((np.array([u,v])*full-offset)*scale).astype(int)
    def original(point):
        return ((point/scale+offset)/full).round(7).tolist()
    colour=mark['colour']; number=mark['label']
    marks=[v for v in reading['marks'] if v['colour']==colour and v['label']!=number and verified_number(v)] + [mark]
    discs=[(*point,max(2,round(v['radiusPixels']*scale.mean())),v['label']) for v in marks
           if np.all((point:=local(v['x'],v['y']))>=.85*r) and np.all(point<frame-.85*r)]
    printing=[]
    for word in reading['printing']:
        a,b,c,d=word['box']; lo,hi=local(a,b),local(c,d)
        if np.all(lo>=0) and np.all(hi<frame):
            printing.append({**word,'centre':(lo+hi)/2,'localBox':(np.r_[lo,hi]/np.tile(frame,2)).tolist()})
    if not any(w['recognized'] and grade_key(w['text']).casefold()==grade for w in printing):
        return unresolved('graded_join_printed_grade_unverified')
    if not (net:=ink_graph(image,colour,discs,printing=[{'box':word['localBox']} for word in printing])):
        return unresolved('graded_join_numbered_ink_unresolved')
    nodes,starts=net[:2]
    if number not in starts:
        return unresolved('graded_join_numbered_ink_unresolved')
    other_starts=[n for label,group in starts.items() if label!=number for n in group]
    paths=[]
    for finish,path in segment_options(net,starts[number][0],height):
        if any(np.linalg.norm(path-nodes[n][:2],axis=1).min()<.67*nodes[n][2] and
               np.linalg.norm(path[0]-nodes[n][:2])>2.25*r for n in other_starts):
            continue
        if witness:=grade_witness(path,printing,grade,number,r):
            paths.append((finish,path,witness))
    if not paths:
        return unresolved('graded_join_terminal_unresolved')
    if len(paths)>1:
        stations=[{'point':original(path[-1]),'gradeBox':word['box']} for _,path,(_,word) in paths[:4]]
        return unresolved('graded_join_ambiguous_finish',candidateStationCount=len(paths),candidateStations=stations)
    [(finish,path,(at,word))]=paths
    joins=[]
    printed={grade_key(word['text']).casefold() for word in printing if word['recognized']}
    for label,first_grade in sorted(neighbours.items()):
        if label==number or first_grade==grade or first_grade not in printed:
            continue
        for seed in starts.get(label,[]):
            if np.linalg.norm(path[0]-nodes[seed][:2])<2.2*r:
                continue
            for ring,other in segment_options(net,seed,height):
                if ring!=finish:
                    continue
                if not (witness:=grade_witness(other,printing,first_grade,label,r)):
                    continue
                if (join:=confluence(path,other,at,witness[0],r)) is not None:
                    joins.append((label,seed,join,witness[1]))
    if not joins:
        return unresolved('graded_join_neighbour_unverified',candidateStation=original(path[-1]),gradeBox=word['box'])
    if len(joins)>1:
        arms=[{'number':label,'junction':original(path[join]),'gradeBox':other_word['box']}
              for label,_,join,other_word in joins[:4]]
        return unresolved('graded_join_ambiguous_neighbour',candidateNeighbourCount=len(joins),candidateNeighbours=arms)
    [(label,seed,join,other_word)]=joins
    junction=original(path[join])
    path=landing_tip(image,path,mark,r,discs,colour)
    if path is None:
        return unresolved('graded_join_foot_unresolved',junction=junction,gradeBox=word['box'])
    points=[original(p) for p in (np.array(simplified(path,frame))*frame)]
    def wording(witness):
        return {'grade':witness['text'],'box':witness['box']}
    proof={'recipe':RECIPE,'originalSha256':reading['originalSha256'],'number':number,'numeral':[mark['x'],mark['y']],
           'start':points[0],'grade':wording(word),'junction':junction,'finish':points[-1],
           'neighbour':{'number':label,'numeral':original(np.array(nodes[seed][:2])),'grade':wording(other_word)}}
    return {'label':number,'colour':colour,'points':points,'recipe':RECIPE,'originalSha256':reading['originalSha256'],
            'sourceAnchors':[[mark['x'],mark['y']]],'ascendingJoin':proof}


def roster_entries(entries):
    eligible=defaultdict(dict)
    for entry in entries:
        values={(t['fields']['Grade'].strip(),t['fields']['Type'].strip().casefold()) for t in entry['table']}
        languages={t['citation']['language'] for t in entry['table']}
        if len(values)!=1 or len(languages)<2 or not entry.get('name'):
            continue
        [(grade,kind)]=values
        links=defaultdict(set)
        for ref in entry['legends']:
            if ref['label']==entry['label'] and ref.get('name') and normalized(ref['name'])==normalized(entry['name']) and grade_key(ref['grade'])==grade_key(grade):
                links[ref['slot']].add(ref['citation']['language'])
        for slot,seen in links.items():
            if seen==languages:
                eligible[slot].setdefault(entry['label'],[]).append((grade,kind,normalized(entry['name'])))
    return {slot:{number:rows[0] for number,rows in entries.items() if len(rows)==1}
            for slot,entries in eligible.items()}


def recover_graded_joins(entries, plates, original_rgb):
    for slot,grades in sorted(roster_entries(entries).items()):
        if slot not in plates:
            continue
        plate=plates[slot]; reading=plate['reading']
        if not reading.get('panorama'):
            continue
        rows=list(caption_rows(plate['gallery']['caption']))
        counts=Counter(row['label'] for row in rows)
        listed={row['label']:(grade_key(row['grade']),normalized(row['name'] or '')) for row in rows if counts[row['label']]==1}
        grades={number:row for number,row in grades.items() if listed.get(number)==(grade_key(row[0]),row[2])}
        first={number:grade_key(re.split(r'[,;]',row[0],maxsplit=1)[0]).casefold() for number,row in grades.items()}
        neighbours={number:grade for number,grade in first.items() if grades[number][1] in ROPED_TYPES and GRADE.fullmatch(grade)}
        existing={line['label'] for line in reading['lines']}
        wanted={number:first[number] for number,(grade,kind,_) in grades.items()
                if kind in ROPED_TYPES and GRADE.fullmatch(grade_key(grade)) and number not in existing}
        identifiable={m['label'] for m in reading['marks'] if verified_number(m)}|{w['text'] for w in reading['printing']}
        if not wanted.keys() & identifiable:
            continue
        rgb=original_rgb(slot)
        for number in sorted(wanted.keys() & identifiable):
            grade=wanted[number]
            prior=reading.get('locatedGrades',{}).get(number)
            identity={'label':number,'originalSha256':reading['originalSha256'],'expectedGrade':grade}
            if prior and grade_key(prior['grade']).casefold()!=grade:
                reading.setdefault('sourceHolds',[]).append({**identity,'code':'graded_join_grade_conflict','locatedGrade':prior})
                continue
            mark=foot_mark(rgb,reading,number)
            if mark is None:
                boxes=[w['box'] for w in reading['printing'] if w['text']==number]
                existing_marks=[[m['x'],m['y']] for m in reading['marks'] if m['label']==number and verified_number(m)]
                code='graded_join_ambiguous_number' if max(len(boxes),len(existing_marks))>1 else 'graded_join_number_unverified'
                reading.setdefault('sourceHolds',[]).append({**identity,'code':code,
                    'candidateNumberBoxes':boxes[:4],'candidateNumerals':existing_marks[:4]})
                continue
            holds=[]
            line=read_join(rgb,reading,mark,grade,neighbours,holds=holds)
            if line is None:
                reading.setdefault('sourceHolds',[]).extend(holds)
                continue
            if mark not in reading['marks']:
                reading['marks'].append(mark)
            reading['lines'].append(line)
            witness=line['ascendingJoin']['grade']
            for word in reading['printing']:
                if word['recognized'] and word['text']==witness['grade'] and word['box']==witness['box']:
                    word['printedLabel']=number
