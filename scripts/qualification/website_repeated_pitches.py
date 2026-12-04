"""Read two ascending pitches through two occurrences of the same printed number."""
from collections import defaultdict
from math import cos, radians
import re
import subprocess

import cv2
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from numbered_web_photo import verified_number
from website_panorama import GRADE, single_grade, source_ink
from website_pitch_topo import ink_graph, pitch_grades, segment_options, simplified


RECIPE = "repeated-number-two-pitches-v1"
MAX_SEQUENCES = 12
MAX_INTERMEDIATE_STATIONS = 8


def arc(path):
    return np.r_[0., np.linalg.norm(np.diff(path, axis=0), axis=1).cumsum()]


def at_arc(path, lengths, position):
    return np.array([np.interp(position, lengths, axis) for axis in path.T])


def direction(a, b):
    delta = b-a
    return delta/max(1e-8, float(np.linalg.norm(delta)))


def continues(path, other, approach, radius, shared=False):
    """Prefer a through-stroke only when the alternative turns distinctly at their split."""
    first, second = arc(path), arc(other)
    sample = np.arange(0., min(first[-1], second[-1]), max(1., radius/4))
    separation = [np.linalg.norm(at_arc(path, first, d)-at_arc(other, second, d)) for d in sample]
    split = next((d for d,gap in zip(sample,separation,strict=True) if gap>.45*radius), None)
    if split is None or min(first[-1],second[-1])-split<1.25*radius:
        return False
    # Look on either side of the junction, beyond the width of the same ink.
    def common(position):
        return (at_arc(path, first, position)+at_arc(other, second, position))/2

    pivot = max(0., split-1.6*radius)
    joint = common(pivot)
    if pivot>=1.8*radius:
        entering = direction(common(pivot-1.8*radius),joint)
    else:
        prior = arc(approach)
        entering = direction(at_arc(approach,prior,prior[-1]-2.9*radius),
                             at_arc(approach,prior,prior[-1]-1.05*radius))
    outgoing = direction(joint,at_arc(path,first,split+.8*radius))
    alternate = direction(joint,at_arc(other,second,split+.8*radius))
    same, turn = np.dot(entering,outgoing),np.dot(entering,alternate)
    if shared:
        # A nearer station already measured on another line corroborates
        # the small turn difference at an acute crossing.
        return (same>=cos(radians(12)) and turn<=cos(radians(15)) and same-turn>=.024 and
                first[-1]+2*radius<second[-1])
    return same>=cos(radians(32)) and turn<=cos(radians(42)) and same-turn>=.16


def clean_ascent(path, radius):
    displacement = path[0]-path[-1]
    return (displacement[1]>radius and arc(path)[-1]<=1.55*np.linalg.norm(displacement) and
            path[:,1].max()<=path[0,1]+.65*radius and path[:,1].min()>=path[-1,1]-.65*radius)


def direct_leg(net, start, finish, *, minimum_check_span=7, check_ambiguity=True):
    """Trace one leg while excluding every other station and disc."""
    nodes, _, centres, xs, ys, zones, graph = net
    points = np.column_stack((xs,ys))
    radius = nodes[start][2]
    allowed = (zones<0) | (zones==start) | (zones==finish)
    edges = graph.tocoo()

    def follow(available):
        keep = available[edges.row] & available[edges.col]
        isolated = coo_matrix((edges.data[keep], (edges.row[keep],edges.col[keep])), shape=graph.shape).tocsr()
        cost, previous = dijkstra(isolated, indices=centres[start], return_predecessors=True)
        at = centres[finish]
        chain = []
        while at!=centres[start] and at>=0 and len(chain)<3000:
            chain.append(at)
            at = previous[at]
        if at==centres[start]:
            path = points[[at,*reversed(chain)]]
            if clean_ascent(path,radius):
                return path,cost[centres[finish]]
        return None,0.

    path,primary_cost = follow(allowed)
    if path is None:
        return None,False
    if not check_ambiguity:
        return path,False
    length = arc(path)
    if length[-1]<minimum_check_span*radius:
        return path,False
    near = cKDTree(path)
    # Check that significantly different ink cannot join the same two
    # symbols with comparably direct pigment. Deviations within a thick stroke
    # or paths needing substantially more unsupported graph edges are weaker.
    for station in (.25,.5,.75):
        point = at_arc(path,length,station*length[-1])
        other,cost = follow(allowed & (np.square(points-point).sum(1)>(1.15*radius)**2))
        if other is not None and cost-primary_cost<=2*radius and arc(other)[-1]<=1.13*length[-1]:
            gaps = near.query(other)[0]
            if np.count_nonzero(gaps>2.3*radius)>=2*radius:
                return path,True
    return path,False


def choose_itinerary(net, label, height, shared_stations):
    nodes, starts = net[:2]
    foot, upper = sorted(starts[label],key=lambda index:-nodes[index][1])
    radius = nodes[foot][2]
    foreign = [nodes[index] for number,indices in starts.items() if number!=label for index in indices]

    def clear(path):
        return clean_ascent(path,radius) and not any(
            np.linalg.norm(path-[x,y],axis=1).min()<.65*r for x,y,r in foreign)

    lower = [(station,path) for station,path in segment_options(net,foot,height)
             if nodes[station][1]>nodes[upper][1]+radius and clear(path)]
    if not lower:
        return None,"repeated_pitch_intermediate_station_unverified",[],[]
    if len(lower)>MAX_INTERMEDIATE_STATIONS:
        return None,"repeated_pitch_intermediate_station_ambiguous",[path for _,path in lower[:4]],[]
    through = [(path,head,ambiguous) for station,path in lower
               for head,ambiguous in [direct_leg(net,station,upper)] if head is not None]
    if len(through)!=1:
        return None,("repeated_pitch_intermediate_station_ambiguous" if through else
                     "repeated_pitch_upper_number_disconnected"),[path for _,path in lower[:4]],[]
    [(bottom,head,ambiguous)] = through
    if ambiguous:
        return None,"repeated_pitch_upper_number_path_ambiguous",[bottom],[]
    terminals = [path for _,path in segment_options(net,upper,height) if clear(path)]
    shared = {id(path): [number for point,number in shared_stations if np.linalg.norm(point-path[-1])<=.5*radius]
              for path in terminals}
    if len(terminals)>1:
        # A visible bend is not a branch proof. Require the candidate to
        # follow the measured incoming ink through every competing fork.
        selected = [path for path in terminals if all(
            path is other or continues(path,other,head,radius) or
            (shared[id(path)] and not shared[id(other)] and continues(path,other,head,radius,shared=True))
            for other in terminals)]
    else:
        selected = terminals
    if len(selected)!=1:
        return None,("repeated_pitch_terminal_ambiguous" if terminals else
                     "repeated_pitch_terminal_unverified"),[bottom,*terminals[:4]],[]
    return (bottom,np.vstack((head,selected[0][1:]))),None,[],sorted(set(shared[id(selected[0])]))


def complete_grade(rgb, word):
    """Re-read a measured isolated digit and attached suffix at the same baseline."""
    height,width = rgb.shape[:2]
    x,y,end,bottom = np.rint(np.array(word["box"])*[width,height,width,height]).astype(int)
    em = bottom-y
    left,top = max(0,x-round(.1*em)),max(0,y-round(.16*em))
    right,low = min(width,end+round(1.55*em)),min(height,bottom+round(.12*em))
    patch = rgb[top:low,left:right]
    readings = []
    bounds = []
    for level in (191,215):
        pale = ((patch.min(axis=2)>=level) & (np.ptp(patch,axis=2)<39)).astype(np.uint8)
        _,ids,stats,_ = cv2.connectedComponentsWithStats(pale)
        glyphs = [i for i,(cx,cy,w,h,area) in enumerate(stats[1:],1)
                  if .10*em<=w<=1.05*em and .30*em<=h<=1.18*em and area>=.018*em**2 and
                  abs(top+cy+h-bottom)<=.22*em]
        if not 2<=len(glyphs)<=3 or sum(left+stats[i,0]<end-.22*em for i in glyphs)!=1:
            return None
        mask = np.isin(ids,glyphs).astype(np.uint8)
        yy,xx = np.nonzero(mask)
        a,b,c,d = xx.min(),yy.min(),xx.max()+1,yy.max()+1
        if c==patch.shape[1]:
            return None
        try:
            readings.append(single_grade(mask[b:d,a:c]))
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError):
            return None
        bounds.append([left+a,top+b,left+c,top+d])
    if readings[0]==readings[1] and GRADE.fullmatch(readings[0]) and readings[0].startswith(word["text"]):
        return {"grade":readings[0],"box":(np.array(bounds[0])/[width,height,width,height]).tolist()}
    return None


def stroke_word_distance(path, box, radius):
    lo,hi = box
    delta = np.maximum(0,np.maximum(lo-path,path-hi))
    gaps = np.linalg.norm(delta,axis=1)
    at = int(gaps.argmin())
    if min(np.linalg.norm(path[at]-path[0]),np.linalg.norm(path[at]-path[-1]))<radius:
        return None
    center = np.linalg.norm(path[at]-(lo+hi)/2)
    if gaps[at]<=.5*radius and center<=1.85*radius:
        return float(gaps[at]+.25*center)
    return None


def grade_boundary_is_clear(pale, inner, em, *, strict=False):
    """Check that the measured word neither cuts a glyph nor omits adjacent type."""
    x,y,end,bottom = inner
    _,ids,stats,_ = cv2.connectedComponentsWithStats(pale)
    tolerance = 0 if strict else max(1,round(.055*em))
    for i,(left,top,width,height,area) in enumerate(stats[1:],1):
        if area<.017*em**2:
            continue
        right,low = left+width,top+height
        dx = max(x-right,left-end)
        if dx<=0 and top<bottom and low>y:
            spill = max(x-left,y-top,right-end,low-bottom)
            if spill>tolerance:
                inside = np.count_nonzero(ids[y:bottom,x:end]==i)
                if 0<inside<area-tolerance:
                    return False
        if not (0<=dx<=.48*em and .13*em<=width<=1.05*em):
            continue
        # A core glyph sits on the baseline. A sign can sit higher but has a
        # clear horizontal stroke of its own.
        if .41*em<=height<=1.16*em and abs(low-bottom)<=.23*em:
            return False
        if .08*em<=height<=.88*em and y+.28*em<=top+height/2<=bottom+.06*em:
            shape = ids[top:low,left:right]==i
            if shape.sum(axis=1).max()>=.67*width:
                return False
    return True


def right_open_bowl(glyph):
    """Require a wide, sustained opening between two painted right-hand tips."""
    h,w = glyph.shape
    if h<9 or w<7 or not .42<=w/h<=1.05:
        return False
    middle = glyph[round(.29*h):round(.71*h)]
    if (middle[:,round(.60*w):].any() or
            middle[:,:round(.53*w)].sum(axis=1).min()<max(2,.12*w)):
        return False
    tip = round(.27*h)
    return all(end[:,round(.48*w):].sum(axis=1).max()>=.32*w for end in (glyph[:tip],glyph[-tip:]))


def intact_plus(glyph):
    """Require both crossing bars and their opposing arms on the original."""
    h,w = glyph.shape
    if min(h,w)<7 or not .77<=w/h<=1.30:
        return False
    y,x = round(.32*h),round(.32*w)
    row = y+glyph[y:round(.68*h)].sum(axis=1).argmax()
    col = x+glyph[:,x:round(.68*w)].sum(axis=0).argmax()
    return bool(glyph[row,col] and glyph[row].sum()>=.80*w and glyph[:,col].sum()>=.80*h)


def corroborates_open_c(light, neutral, inner, em, specimens):
    for surroundings,ids,parts in specimens:
        if len(parts)!=3 or not grade_boundary_is_clear(surroundings,inner,em,strict=True):
            return False
        glyphs = []
        for (x,y,w,h,_),i in parts[1:]:
            glyphs.append(ids[y:y+h,x:x+w]==i)
        if not right_open_bowl(glyphs[0]) or not intact_plus(glyphs[1]):
            return False
    # A faint return stroke can disappear above the OCR thresholds. Look for
    # that ink directly in the wider bowl's opening, before choosing a letter.
    _,_,parts = specimens[0]
    (x,y,w,h,_),_ = parts[1]
    sign_left = parts[2][0][0]
    gap = (sign_left-x-w)//2
    left,top,*_ = inner
    opening = np.s_[top+y+round(.31*h):top+y+round(.69*h),left+x+round(.60*w):left+x+w+gap]
    return not ((light[opening]>=175)&neutral[opening]).any()


def isolated_grade(rgb, box):
    """Re-read complete, separate source glyphs without a grade whitelist."""
    x,y,end,bottom = box
    em = bottom-y
    if not (8<=em<=108 and .59*em<=end-x<=2.95*em):
        return None
    h,w = rgb.shape[:2]
    clear = round(.48*em)
    if x<clear or w-end<clear or y<0 or bottom>h:
        return None
    left,top = max(0,x-round(.85*em)),max(0,y-round(.20*em))
    right,low = min(w,end+round(.85*em)),min(h,bottom+round(.20*em))
    patch = rgb[top:low,left:right]
    inner = (x-left,y-top,end-left,bottom-top)
    region = np.s_[inner[1]:inner[3],inner[0]:inner[2]]
    light = patch.min(axis=2)
    neutral = np.ptp(patch,axis=2)<37
    reads,specimens = [],[]
    for level,mode in ((191,"7"),(205,"13")):
        surroundings = ((light>=level)&neutral).astype(np.uint8)
        if not grade_boundary_is_clear(surroundings,inner,em):
            return None
        pale = surroundings[region]
        _,ids,stats,_ = cv2.connectedComponentsWithStats(pale)
        parts = sorted((tuple(bounds),i) for i,bounds in enumerate(stats[1:],1)
                       if bounds[4]>=.017*em**2 and bounds[3]>=.10*em)
        if not 2<=len(parts)<=3:
            return None
        glyphs = np.array([bounds[:4] for bounds,_ in parts])
        xx,yy,width,height = glyphs.T
        gap = xx[1:]-(xx+width)[:-1]
        if (min(gap)<0 or max(gap)>.39*em or width.min()<.12*em or width.max()>1.1*em or
                height[0]<.77*em or height[1]<.41*em or abs((yy+height)[0]-(yy+height)[1])>.19*em):
            return None
        mask = np.isin(ids,[i for _,i in parts]).astype(np.uint8)
        cols = max(1,round(54*mask.shape[1]/mask.shape[0]))
        field = cv2.resize((1-mask)*255,(cols,54),interpolation=cv2.INTER_CUBIC)
        field = cv2.copyMakeBorder(field,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        try:
            call = subprocess.run(["tesseract","stdin","stdout","--psm",mode],input=cv2.imencode(".png",field)[1].tobytes(),
                                  capture_output=True,check=True,timeout=10)
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError):
            return None
        text = call.stdout.decode().strip()
        if len(text)!=len(parts) or not re.fullmatch(r"[1-9][abco][+-]?",text,re.I):
            return None
        if ((text.endswith("+") and not .35*em<=height[-1]<=.90*em) or
                (text.endswith("-") and height[-1]>.31*em)):
            return None
        reads.append(text)
        specimens.append((surroundings,ids,parts))
    first,second = (text.casefold() for text in reads)
    if first==second and GRADE.fullmatch(first):
        return reads
    if re.fullmatch(r"[1-9][co]\+",first) and {first,second}=={first[0]+"c+",first[0]+"o+"}:
        if corroborates_open_c(light,neutral,inner,em,specimens):
            return reads
    return None


def grade_recheck(rgb, words):
    """Hold alternative readings on a stroke unless one original word can be isolated."""
    scales = np.tile(rgb.shape[1::-1],2)
    raw = [(word,box,np.rint(np.asarray(word["box"])*scales).astype(int)) for word,box in words
           if not word.get("recognized")]
    suffixes = [(w,b,p) for w,b,p in raw if w["text"] in ("+","-")]
    candidates = []
    for word,box,pixels in raw:
        if word["text"] in ("+","-"):
            continue
        em = pixels[3]-pixels[1]
        nearby = [(w,b,p) for w,b,p in suffixes if 0<=p[0]-pixels[2]<=.43*em and
                  abs((p[1]+p[3]-pixels[1]-pixels[3])/2)<=.23*em and p[1]>=pixels[1]-.12*em]
        if len(nearby)>1:
            continue
        fragments = [word["text"]]
        if nearby:
            [(suffix,part,bounds)] = nearby
            box = np.array([np.minimum(box[0],part[0]),np.maximum(box[1],part[1])])
            pixels = np.r_[np.minimum(pixels[:2],bounds[:2]),np.maximum(pixels[2:],bounds[2:])]
            fragments.append(suffix["text"])
        if 8<=em<=108 and .59*em<=pixels[2]-pixels[0]<=2.95*em:
            candidates.append((box,tuple(pixels),fragments))
    checked = {}

    def recheck(path,radius):
        nearby = [(pixels,fragments) for box,pixels,fragments in candidates
                  if stroke_word_distance(path,box,radius) is not None]
        if not nearby or len(nearby)>4 or len(set(checked).union(p for p,_ in nearby))>12:
            return None
        results = []
        for pixels,fragments in nearby:
            if pixels not in checked:
                checked[pixels] = isolated_grade(rgb,pixels)
            if (reads:=checked[pixels]) and (len(fragments)==1 or len(reads[0])==3):
                grade = next(text for text in reads if GRADE.fullmatch(text))
                result = {"grade":grade,"box":(np.array(pixels)/scales).tolist(),
                          "isolatedReadings":reads,"batchFragments":fragments}
                if reads[0].casefold()!=reads[1].casefold():
                    if len(fragments)>1 and fragments[-1]!=grade[-1]:
                        continue
                    result["isolatedGlyphCheck"] = "right_open_bowl_with_complete_plus"
                results.append(result)
        return results[0] if len(results)==1 else None
    return recheck


def stroke_words(rgb, paths, words, radius, *, recheck=None):
    """Retain independently recognized words on each leg without consulting the catalogue grade."""
    witnesses = []
    for path in paths:
        found = []
        for word,box in words:
            grade = word.get("recognized") and GRADE.fullmatch(word["text"])
            partial = not grade and re.fullmatch(r"[3-9]",word["text"])
            if not (grade or partial):
                continue
            if (distance:=stroke_word_distance(path,box,radius)) is not None:
                found.append((distance,word,grade))
        found.sort(key=lambda pair: pair[0])
        selected = [(word,grade) for gap,word,grade in found if gap<=found[0][0]+.22*radius] if found else []
        if len(selected)==1:
            [(word,grade)] = selected
            reading = {"grade":word["text"],"box":word["box"]} if grade else complete_grade(rgb,word)
            witnesses.append(reading if reading or recheck is None else recheck(path,radius))
        else:
            witnesses.append(recheck(path,radius) if not selected and recheck else None)
    return witnesses


def read_sequence(rgb, reading, marks, pair, grade_list):
    colour = pair[0]["colour"]
    pigments = reading["panorama"]["pigments"]
    height,width = rgb.shape[:2]
    size = np.array([width,height])
    radius = float(np.median([mark["radiusPixels"] for mark in pair]))
    if not 6<=radius<=90:
        return None,"repeated_pitch_frame_unverified",{}
    anchors = np.array([[m["x"],m["y"]] for m in pair])*size
    lo = np.maximum(0,np.rint(anchors.min(0)-[20*radius,15*radius]).astype(int))
    hi = np.minimum(size,np.rint(anchors.max(0)+[20*radius,6*radius]).astype(int))
    span = hi-lo
    frame = np.rint(span*min(1.,10/radius)).astype(int)
    if (np.min(frame)<40 or np.prod(span)>7_000_000 or np.prod(frame)>900_000 or
            abs(anchors[0,1]-anchors[1,1])<5*radius or colour not in pigments):
        return None,"repeated_pitch_frame_unverified",{}
    frame[1] = round(span[1]*frame[0]/span[0])
    scale = frame/span
    tile = rgb[lo[1]:hi[1],lo[0]:hi[0]]
    plate = cv2.resize(tile,tuple(frame),interpolation=cv2.INTER_AREA)
    def local(points):
        return (np.asarray(points)*size-lo)*scale
    def original(point):
        return ((point/scale+lo)/size).round(7).tolist()
    discs = []
    for mark in marks:
        if mark["colour"]!=colour:
            continue
        centre = np.rint(local([mark["x"],mark["y"]])).astype(int)
        r = max(2,round(mark["radiusPixels"]*scale.mean()))
        if (centre>=r).all() and (centre<frame-r).all():
            discs.append((*centre,r,mark["label"]))
    words = [(word,local(np.array(word["box"]).reshape(2,2))) for word in reading.get("printing",())]
    words = [(word,box) for word,box in words if (box>=0).all() and (box<frame).all()]
    ink = source_ink(tile,{colour:pigments[colour]},radius,int(frame[0]))!=0
    other = {key:value for key,value in pigments.items() if key!=colour}
    overprint = source_ink(tile,other,radius,int(frame[0]))!=0 if other else None
    evidence = {"number":pair[0]["label"],"originalSha256":reading["originalSha256"],"numerals":pair,
                "sourcePixelBox":[*lo.tolist(),*hi.tolist()],"recipe":RECIPE}
    printing = [{"box":(box/frame).reshape(-1).tolist()} for _,box in words]
    net = ink_graph(plate,colour,discs,printing=printing,observed_ink=ink,observed_overprint=overprint)
    label = pair[0]["label"]
    if net is None or len(net[1].get(label,()))!=2:
        return None,"repeated_pitch_pigment_unverified",evidence
    shared_stations = [(local(segment[-1]),known["label"]) for known in reading["lines"]
                       if known["label"]!=label and known["colour"]==colour and
                       known.get("originalSha256")==reading["originalSha256"] and not known.get("registration") and
                       known.get("recipe")!=RECIPE for segment in known.get("pitchSegments",())]
    paths, issue, candidates, shared = choose_itinerary(net,label,frame[1],shared_stations)
    if issue:
        return None,issue,{**evidence,"candidateStations":[original(path[-1]) for path in candidates]}
    segments = [[original(point*frame) for point in np.asarray(simplified(path,frame))] for path in paths]
    points = segments[0]+segments[1][1:]
    witnesses = stroke_words(rgb,paths,words,radius*scale.mean())
    evidence.update(stations=[segments[0][-1],segments[1][-1]],photographedGrades=witnesses,
                    sharedTerminalLabels=shared,captionPitchGrades=grade_list)
    if missing := [i for i,w in enumerate(witnesses,1) if w is None]:
        return None,"repeated_pitch_photographed_grade_unverified",{**evidence,"pitchOrdinals":missing}
    if any(not same_grade_root(word["grade"],grade) for word,grade in zip(witnesses,grade_list,strict=True)):
        return None,"repeated_pitch_grade_identity_conflict",evidence
    return {"label":label,"colour":colour,"points":points,"recipe":RECIPE,
            "sourceAnchors":[[mark["x"],mark["y"]] for mark in pair],
            "pitchSegments":segments,"printedPitchGrades":grade_list,"originalSha256":reading["originalSha256"],
            "gradeWitnesses":[word["grade"] for word in witnesses],"repeatedPitchProof":evidence},None,{}


def same_grade_root(observed, caption):
    """A missing sign can be reported as a disagreement on the same grade root."""
    observed,caption = observed.casefold(),caption.casefold()
    return observed==caption or observed.rstrip("+-")==caption or observed==caption.rstrip("+-")


def recover_repeated_pitches(rgb, reading, legend, original_sha, *, single_pitch_labels=()):
    roster = defaultdict(list)
    for row in legend:
        roster[row["label"]].append(row)
    marks = [m for m in reading["marks"] if verified_number(m)]
    marks.extend(m for m in reading.get("swatchNumerals",()) if m.get("originalSha256")==original_sha and any(
        m["legend"]=={key:row[key] for key in ("label","name","grade")} for row in roster[m["label"]]))
    groups = defaultdict(list)
    for mark in marks:
        groups[mark["label"]].append(mark)
    already = {line["label"] for line in reading["lines"]} | set(single_pitch_labels)
    wanted = [(label,group,pitch_grades(roster[label][0]["grade"])) for label,group in sorted(groups.items())
              if label not in already and len(group)>=2 and len(roster[label])==1 and roster[label][0].get("name")]
    wanted = [(label,group,grades) for label,group,grades in wanted if len(grades)==2]
    for index,(label,group,grades) in enumerate(wanted):
        group = sorted(group,key=lambda mark:-mark["y"])
        if index>=MAX_SEQUENCES:
            line,issue,evidence = None,"repeated_pitch_observation_limit",{}
        elif len(group)!=2 or len({mark["colour"] for mark in group})!=1:
            line,issue,evidence = None,"repeated_pitch_numerals_ambiguous",{}
        else:
            line,issue,evidence = read_sequence(rgb,{**reading,"originalSha256":original_sha},marks,group,grades)
        if line:
            reading["lines"].append(line)
        reading["held"] = [hold for hold in reading["held"] if hold.get("label")!=label or hold["code"] not in
                           ("unresolved_pitch_sequence","panorama_swatch_trace_unverified","disconnected_numbered_markers")]
        if issue:
            reading["held"].append({"code":issue,"label":label,"point":[group[0]["x"],group[0]["y"]],
                                    "originalSha256":original_sha,"numerals":group[:4],**evidence})
