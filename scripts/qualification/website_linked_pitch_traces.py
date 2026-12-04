"""Record independently visible intervals of an unresolved, linked multipitch itinerary."""
from collections import defaultdict

import cv2
import numpy as np
from scipy.spatial import cKDTree

from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import normalized
from website_cross_view_wall import foreign_wall_mark
from website_panorama import GRADE, source_ink
from website_pitch_topo import ink_graph, segment_options, simplified
from website_printed_grades import grade_key
from website_repeated_pitches import arc, direct_leg, stroke_words
from website_station_spans import through_directions


RECIPE = "linked-repeated-numeral-sections-v1"
MAX_ROUTES = 6
MAX_VIEWS = 4
MAX_NUMERALS = 5
MAX_STATIONS_PER_SIDE = 6
CONTACT_KINDS = {"shared_start","shared_belay","finishes_at_belay","joins_pitch","joins_at_pitch_end",
                 "joins_after_pitch","shared_pitches","shared_final_pitch","shared_part_with_exception"}


def shared_prefix(paths, radius):
    """Stop when any plausible painted arm leaves the observed common stroke."""
    if not paths:
        return None
    primary = min(paths,key=lambda path:arc(path)[-1])
    limit = len(primary)
    for path in paths:
        distances = cKDTree(path).query(primary[:limit])[0]
        if len(escaped := np.flatnonzero(distances>max(1.5,.32*radius))):
            limit = int(escaped[0])
    prefix = primary[:limit]
    return prefix if len(prefix)>=2 and arc(prefix)[-1]>=2.5*radius else None


def section_legs(net, number, height, ink, *, below):
    nodes,starts = net[:2]
    choices = segment_options(net,number,height,descending=below,traverses=True)
    radius = nodes[number][2]
    foreign = [nodes[i] for group in starts.values() for i in group if i!=number]
    choices = [(end,path) for end,path in choices
               if not any(np.linalg.norm(path-[x,y],axis=1).min()<.85*r for x,y,r in foreign)]
    if not choices or len(choices)>MAX_STATIONS_PER_SIDE:
        return []
    width = 2*max(1,round(.3*radius))+1
    near_ink = cv2.dilate(ink.astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(width,width)))!=0
    results = []
    found_direct = False
    for end,candidate in choices:
        start,finish = (end,number) if below else (number,end)
        path,ambiguous = direct_leg(net,start,finish,minimum_check_span=4)
        if ambiguous:
            return []
        # A lateral or bent arm can contradict a direct interpretation. It
        # can shorten the common ink but cannot establish it on its own.
        if path is None:
            path = candidate
            direct = False
        else:
            if below:
                path = path[::-1]
            direct = True
        lengths = arc(path)
        # Each retained leg has independent pigment between the two painted
        # symbols. Their white openings can occur on that same authored ink.
        observed = path[(lengths>1.15*radius)&(lengths<lengths[-1]-1.15*nodes[end][2])]
        if len(observed) and near_ink[observed[:,1],observed[:,0]].mean()>=.92:
            results.append((end,path))
            found_direct |= direct
    return results if found_direct else []


def visible_sections(rgb, reading, numerals, marks):
    colour = numerals[0]['colour']
    pigments = reading['panorama']['pigments']
    size = np.array(rgb.shape[1::-1])
    if list(size)!=reading['pixels'] or colour not in pigments:
        return None
    radius = float(np.median([mark['radiusPixels'] for mark in numerals]))
    if not 6<=radius<=90:
        return None
    anchors = np.asarray([[m['x'],m['y']] for m in numerals])*size
    if np.min(anchors[:-1,1]-anchors[1:,1])<4*radius:
        return None
    lo = np.maximum(0,np.rint(anchors.min(0)-[20*radius,18*radius]).astype(int))
    hi = np.minimum(size,np.rint(anchors.max(0)+[18*radius,8*radius]).astype(int))
    span = hi-lo
    frame = np.rint(span*min(1.,10/radius)).astype(int)
    if np.min(frame)<40 or np.prod(span)>7_000_000 or np.prod(frame)>900_000:
        return None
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
        if mark['colour']!=colour:
            continue
        center = np.rint(local([mark['x'],mark['y']])).astype(int)
        r = max(2,round(mark['radiusPixels']*scale.mean()))
        if (center>=r).all() and (center<frame-r).all():
            discs.append((*center,r,mark['label']))
    words = [(word,local(np.array(word['box']).reshape(2,2))) for word in reading['printing']]
    words = [(word,box) for word,box in words if (box>=0).all() and (box<frame).all()]
    printing = [{'box':(box/frame).reshape(-1).tolist()} for _,box in words]
    ink = source_ink(tile,{colour:pigments[colour]},radius,int(frame[0]))!=0
    other = {key:value for key,value in pigments.items() if key!=colour}
    overprint = source_ink(tile,other,radius,int(frame[0]))!=0 if other else None
    net = ink_graph(plate,colour,discs,printing=printing,observed_ink=ink,observed_overprint=overprint,
        grade_boxes=[box for word,box in words if word.get('recognized') and GRADE.fullmatch(word['text'])])
    label = numerals[0]['label']
    if net is None or len(net[1].get(label,()))!=len(numerals):
        return None
    nodes,starts = net[:2]
    ordered = sorted(starts[label],key=lambda i:-nodes[i][1])
    sections, unresolved = [], []
    for ordinal,number in enumerate(ordered,1):
        radius_here = nodes[number][2]
        lower = section_legs(net,number,frame[1],ink,below=True)
        upper = section_legs(net,number,frame[1],ink,below=False)
        lower_common = shared_prefix([path for _,path in lower],radius_here)
        upper_common = shared_prefix([path for _,path in upper],radius_here)
        location = {'numeralOrdinalFromFoot':ordinal,
            'lowerStations':[original(np.array(nodes[end][:2])) for end,_ in lower],
            'upperStations':[original(np.array(nodes[end][:2])) for end,_ in upper]}
        if lower_common is None or upper_common is None:
            unresolved.append({**location,'reason':'bounded_station_ink_unverified'})
            continue
        if not through_directions(lower_common,upper_common,radius_here):
            unresolved.append({**location,'reason':'through_stroke_at_numeral_unverified'})
            continue
        stroke = np.vstack((lower_common[::-1],upper_common[1:]))
        points = [original(point*frame) for point in np.asarray(simplified(stroke,frame))]
        bounds = ['station' if len(legs)==1 else 'common_ink_before_competing_stations' for legs in (lower,upper)]
        word, = stroke_words(rgb,[stroke],words,radius_here)
        if not word:
            unresolved.append({**location,'reason':'printed_grade_not_bound_to_stroke',
                               'ungradedInk':{'points':points,'bounds':bounds}})
            continue
        sections.append({**location,'points':points,'photographedGrade':word,'bounds':bounds})
    if not sections:
        return None
    return {'recipe':RECIPE,'number':label,'originalSha256':reading['originalSha256'],'numerals':numerals,
            'sourcePixelBox':[*lo.tolist(),*hi.tolist()],'sections':sections,'unresolvedNumerals':unresolved}


def linked_itinerary(entry):
    candidates = entry.get('linkedPitchReadings') or []
    if len(candidates)!=1 or not entry.get('name'):
        return None
    reading, = candidates
    identity = reading.get('routeIdentity')
    if not identity or (identity['place'],identity['number'],normalized(identity['name']))!=(
            entry['place'],entry['label'],normalized(entry['name'])):
        return None
    pitches = reading['pitches']
    if (not 2<=len(pitches)<=8 or [p['ordinal'] for p in pitches]!=list(range(1,len(pitches)+1))
            or not all(p['lines'] for p in pitches)):
        return None
    relations = [{'pitchOrdinal':pitch['ordinal'],**relation} for pitch in pitches
                 for relation in pitch['relationships'] if relation['kind'] in CONTACT_KINDS]
    if not relations or len(relations)>12:
        return None
    return {'documentSha256':reading['document']['sha256'],'heading':reading['heading'],
            'routeIdentity':identity,'pitches':[{'ordinal':p['ordinal'],'grade':p['grade'],
                'sourceRegion':p['lines'][0]} for p in pitches],
            'publishedRelationships':relations}


def cited_views(entry, plates):
    table = entry.get('table') or []
    grade = {row['fields'].get('Grade','').strip() for row in table}

    def publisher(citation):
        return citation['language'],citation['sourceUrl'],citation['sourceSha256']

    editions = {publisher(row['citation']) for row in table}
    if (len(grade)!=1 or len({language for language,_,_ in editions})<2 or any(
            row['fields'].get('Type','').casefold()!='multipitch' for row in table)):
        return {}
    refs = defaultdict(list)
    for ref in entry['legends']:
        if (ref['slot'] in plates and ref['label']==entry['label'] and ref.get('name') and
                normalized(ref['name'])==normalized(entry['name']) and grade=={ref['grade'].strip()}):
            refs[ref['slot']].append(ref['citation'])
    return {slot:refs for slot,refs in refs.items() if len(refs)==len(editions) and {publisher(ref) for ref in refs}==editions}


def repeated_numerals(reading, label):
    marks = [m for m in reading['marks'] if verified_number(m) and not foreign_wall_mark(reading,m)]
    numerals = sorted((m for m in marks if m['label']==label),key=lambda m:-m['y'])
    if (not 2<=len(numerals)<=MAX_NUMERALS or len({m['colour'] for m in numerals})!=1 or
            not reading.get('panorama') or any(l['label']==label for l in reading['lines'])):
        return [],[]
    return numerals,marks


def recover_linked_pitch_sections(entries, plates, original_rgb):
    """Add source-only evidence and leave missing full geometry actionable per view."""
    touched = set()
    eligible = 0
    for entry in entries:
        if not (document:=linked_itinerary(entry)):
            continue
        references = cited_views(entry,plates)
        ready = {}
        for slot,citations in references.items():
            plate = plates[slot]
            reading = plate['reading']
            if reading.get('originalSha256')!=plate['original']['original']:
                continue
            numerals,marks = repeated_numerals(reading,entry['label'])
            if numerals:
                ready[slot] = (reading,numerals,marks,citations)
        if len({item[0]['originalSha256'] for item in ready.values()})<2:
            continue
        if len(ready)>MAX_VIEWS or eligible>=MAX_ROUTES:
            for slot,(reading,numerals,_,_) in ready.items():
                issue = {'code':'linked_repeated_pitch_observation_limit','label':entry['label'],
                         'point':[numerals[0]['x'],numerals[0]['y']],'originalSha256':reading['originalSha256']}
                holds = reading.setdefault('sourceHolds',[])
                if issue not in holds:
                    holds.append(issue)
                touched.add(slot)
            continue
        eligible += 1
        observations = {}
        for slot,(reading,numerals,marks,citations) in ready.items():
            if measured:=visible_sections(original_rgb(slot),reading,numerals,marks):
                observations[slot] = {**measured,'captionCitations':citations}
        for slot,(reading,numerals,_,_) in ready.items():
            own = observations.get(slot)
            if not own:
                continue
            peers = [other for other in observations.values()
                     if other['originalSha256']!=own['originalSha256'] and len(other['numerals'])==len(numerals)]
            measured = []
            for section in own['sections']:
                photographed = grade_key(section['photographedGrade']['grade']).casefold()
                matches = {peer['originalSha256'] for peer in peers if any(
                    part['numeralOrdinalFromFoot']==section['numeralOrdinalFromFoot'] and
                    grade_key(part['photographedGrade']['grade']).casefold()==photographed for part in peer['sections'])}
                measured.append({**section,'corroboratingOriginals':sorted(matches),
                    'appearsInLinkedPitchGrades':any(photographed==grade_key(p['grade'] or '').casefold() for p in document['pitches'])})
            # A genuinely visible section does not establish its pitch number
            # or grant traversal through the linked neighbour's other arms.
            observation = {**own,'sections':measured,'linkedItinerary':document,
                'catalogue':[{'grade':row['fields']['Grade'],'citation':row['citation']} for row in entry['table']]}
            anchor = numerals[measured[0]['numeralOrdinalFromFoot']-1]
            code = ('linked_repeated_pitch_sections_do_not_establish_complete_itinerary' if any(
                section['corroboratingOriginals'] for section in measured) else 'linked_repeated_pitch_section_peer_unverified')
            issue = {'code':code,'label':entry['label'],'point':[anchor['x'],anchor['y']],
                     'originalSha256':own['originalSha256'],'linkedPitchSectionObservation':observation}
            holds = reading.setdefault('sourceHolds',[])
            if issue not in holds:
                holds.append(issue)
            touched.add(slot)
    return touched
