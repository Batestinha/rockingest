"""Bind a numbered photograph to an independently titled, illustrated cliff face."""
import re
from collections import defaultdict
from itertools import combinations

import numpy as np

from rockingest_engine.web_sector_reading import cited, normalized, place_name
from rockingest_engine.website_pitch_capture import verified_route_records
from website_composite_strokes import RECIPE as STROKE_RECIPE, single_printed_span
from website_photo_sources import matched_views, visual_fields
from website_rock_faces import ink_on_one_surface, surface_samples, textured_rock


RECIPE = "publisher-described-numbered-cliff-v1"
ROUTE_TYPES = {'single', 'multipitch'}
DESCRIPTION = {
    "en": (r"\b(?:routes|climbs|lines) (?:begin|start) (?:midway|halfway) (?:up|on) (?:the|one) (?:wall|cliff|face)\b",
           r"\b(?:climb|climbing)\b[^.]{0,80}\btop of (?:the|that) (?:wall|cliff|face)\b"),
    "pt": (r"\bvias (?:comecam|iniciam|partem) (?:a meio|a meia altura) (?:da|do) (?:parede|falesia|penhasco)\b",
           r"\bescalar\b[^.]{0,80}\btopo d[ao] (?:parede|falesia|penhasco)\b"),
}
NAMED_FACE = re.compile(r"^(?:placa|parede|fal[eé]sia|penhasco|slab|wall|cliff|buttress)\s+\S", re.I)
JOINT_FACE = re.compile(r"\b(?:and|or|e|ou)\b|[/&]", re.I)
PANEL_TITLE = re.compile(r"[^\W\d_]+(?:[ ’'\-]+[^\W\d_]+){0,7}\Z")
CROSS_FACE = re.compile(r"\bpendul\w*\b|\b(?:cross\w*|travers\w*|atravess\w*)\b.{0,50}"
                        r"\b(?:other|another|adjacent|separate|two|outr[ao]|duas)\s+"
                        r"(?:walls?|faces?|cliffs?|buttress(?:es)?|paredes?|falesias?)\b")


def wall_descriptions(docs):
    if len(docs) != 2 or {doc['language'] for doc in docs} != set(DESCRIPTION):
        return None
    found = {}
    for doc in docs:
        heading = [b for b in doc['blocks'] if b['kind'] == 'heading' and len(b['headings']) == 1]
        begin, finish = DESCRIPTION[doc['language']]
        blocks = [b for b in doc['blocks'] if b['kind'] == 'text' and re.search(begin, normalized(b['text'])) and
                  re.search(finish, normalized(b['text']))]
        if len(heading) != 1 or len(blocks) != 1:
            return None
        block, = blocks
        found[doc['url']] = {'sector': heading[0]['text'], 'text': block['text'], 'citation': cited(block, doc)}
    if len({place_name(reading['sector']) for reading in found.values()}) != 1:
        return None
    return found


def local_panel_evidence(row, plates, documents):
    """The sheet's shared key cannot establish a separate panel's name."""
    placements = []
    for view in row['appearances']:
        proof = view.get('panel')
        if not proof or view.get('number') != row.get('number'):
            continue
        slot = view.get('slot')
        plate = plates.get(slot) or {}
        sheet = (plate.get('reading') or {}).get('compositePanels') or {}
        capture = plate.get('original') or {}
        gallery = plate.get('gallery') or {}
        original, url, slug = capture.get('original'), capture.get('url'), gallery.get('slug')
        if (not original or not url or not slug or not sheet.get('pixels') or
                original != sheet.get('originalSha256') or original != proof.get('originalSha256') or
                url != proof.get('imageUrl') or sheet.get('sharedLegend')):
            continue
        heading, numeral, printed = (proof.get(key) or {} for key in ('heading','numeral','printedLegendRow'))
        printed_name = (printed.get('colourKeyName') or {}).get('name') if proof.get('sourceNameCitations') else printed.get('name')
        if (not heading.get('text') or type(heading.get('ocrConfidence')) not in (int,float) or
                heading['ocrConfidence'] < 75 or not numeral.get('nearbyPigmentBox') or
                printed.get('number') != row['number'] or normalized(printed_name or '') != normalized(row['name'])):
            continue
        frames = [panel for panel in sheet.get('panels', ()) if panel.get('id') == proof.get('panelId')]
        if len(frames) != 1:
            continue
        frame, = frames
        legend = frame.get('legend') or {}
        if (not proof.get('panelBox') or not proof.get('legendBox') or frame.get('box') != proof['panelBox'] or
                legend.get('heading') != heading or legend.get('box') != proof['legendBox'] or
                numeral not in (frame.get('numerals') or ()) or printed not in (legend.get('rows') or ())):
            continue
        citations, gallery_titles = [], {}
        for doc in documents:
            blocks = [block for block in doc['blocks'] if (item := block.get('galleryItem')) and
                      type(item.get('index')) is int and item['index']+1 == slot and
                      item.get('assetUrl') == url and item.get('slug') == slug]
            if len(blocks) == 1:
                citations.append(cited(blocks[0], doc))
                gallery_titles[doc['language']] = blocks[0]['galleryItem'].get('title') or ''
        if len(citations) != len(documents) or citations != proof.get('galleryCitations'):
            continue
        placement = {'name': heading['text'], 'slot': slot, 'pixelBox': proof['panelBox'],
                     'pixels': sheet['pixels'], 'originalSha256': original, 'heading': heading,
                     'panelId': proof['panelId'], 'numberedKey': printed, 'numeral': numeral, 'sources': citations}
        title_scope = {place_name(row['place']),place_name(heading['text'])}
        if (sheet.get('analysisPixels')==sheet['pixels'] and
                all(title and place_name(title) in title_scope for title in gallery_titles.values()) and
                (stroke := local_stroke(proof, frame, placement))):
            placement.update(solidStroke=stroke,galleryTitles=gallery_titles)
        placements.append(placement)
    return placements


def authored_route_types(table):
    kinds = [(row.get('fields') or {}).get('Type') for row in table]
    return bool(kinds) and all(isinstance(kind,str) and kind.strip().casefold() in ROUTE_TYPES for kind in kinds)


def local_stroke(proof, frame, panel):
    """Rebind the native itinerary to the same photograph, glyph and local key."""
    stroke = proof.get('solidStroke')
    numeral, key = panel['numeral'], panel['numberedKey']
    if (not stroke or proof.get('solidStrokeHold') or
            frame.get('solidStrokes', []).count(stroke) != 1 or not single_printed_span(key) or
            CROSS_FACE.search(normalized(key['text'].partition(',')[2])) or
            (stroke['recipe'],stroke['originalSha256'],stroke['panelId'],stroke['panelBox'],
             stroke['number'],stroke['numeralBox'],stroke['printedKeyBox'],stroke['pigment']) !=
            (STROKE_RECIPE,panel['originalSha256'],panel['panelId'],panel['pixelBox'],
             key['number'],numeral['box'],key['box'],numeral.get('pigment'))):
        return None
    points = stroke['points']
    left, top, right, bottom = panel['pixelBox']
    if (len(points) >= 2 and points[0] == stroke['stationStart']['centre'] and
            points[-1] == stroke['stationFinish']['centre'] and
            all(left < x < right and top < y < bottom for x,y in points)):
        return stroke
    return None


def rock_samples(rgb, line, radius):
    """Sample both sides of the drawn ink on the original photographic surface."""
    h, w = rgb.shape[:2]
    points = np.asarray(line, dtype=float)*[w,h]
    distances = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points,axis=0),axis=1))]
    if distances[-1] < .16*h:
        return []
    radius = max(6,round(radius*.58))
    observations = []
    for position in (.26,.42,.57,.70):
        targets = distances[-1]*np.array([position-.025, position, position+.025])
        start, centre, end = np.stack([np.interp(targets,distances,points[:,k]) for k in (0,1)],axis=1)
        dx,dy = end-start
        step = np.hypot(dx,dy)
        if not step:
            continue
        normal = np.array([-dy,dx])/step
        samples = []
        for direction in (-1,1):
            x,y = np.rint(centre+normal*direction*2.7*radius).astype(int).tolist()
            if not (radius <= x < w-radius and radius <= y < h-radius):
                continue
            pixels = rgb[y-radius:y+radius+1,x-radius:x+radius+1].astype(float)
            if textured_rock(pixels):
                samples.append([x,y])
        if len(samples) == 2:
            observations.append(samples)
    return observations


def modern_placements(entry, plates, docs, primary, sector_id, original_rgb):
    urls = {doc['url'] for doc in docs}
    found = []
    for slot, ref, marks in matched_views(entry,plates,primary,{doc['language'] for doc in docs}):
        plate = plates[slot]
        immutable = plate['original']
        gallery = plate['gallery']
        reading = plate['reading']
        number = entry['label']
        refs = [row for row in entry['legends'] if row['slot'] == slot]
        if (len(marks) != 1 or ref['label'] != number or plate.get('renumbered') or
                place_name(gallery['title']) != place_name(entry['place']) or len(gallery.get('binding', ())) < 2 or
                gallery['binding'][1] != sector_id or
                gallery.get('assetUrl') != immutable.get('url') or immutable['original'] != reading['originalSha256'] or
                len(refs) != len(urls) or {row['citation']['sourceUrl'] for row in refs} != urls or
                any(row['label'] != number or normalized(row.get('name') or '') != normalized(entry['name']) for row in refs)):
            continue
        lines = [line for line in reading['lines'] if line['label'] == number and line.get('originalSha256') == immutable['original']]
        if len(lines) != 1:
            continue
        citations = []
        for doc in docs:
            blocks = [b for b in doc['blocks'] if b.get('galleryItem') == gallery and
                      any(cited(b,doc) == row['citation'] for row in refs)]
            if len(blocks) == 1:
                citations.append(cited(blocks[0],doc))
        if len(citations) != len(docs):
            continue
        rgb = original_rgb(slot)
        page = {'id': immutable['original'], 'version_id': immutable['original'],
                'number': plate['pageNumber'], 'sha256': immutable['original'],
                'url': immutable['url'], 'image_blob': immutable['image']}
        cite, fields = visual_fields(page,plate,ref,marks,rgb)
        if 'topo_line' not in fields:
            continue
        samples = rock_samples(rgb,lines[0]['points'],marks[0]['radiusPixels'])
        if len(samples) >= 3:
            found.append({'slot':slot,'originalSha256':immutable['original'],'sources':citations,
                          'numeral':marks[0],'rockSamples':samples,'inkCoverage':cite['locator']['originalInkCoverage']})
    return found


def local_surfaces(members, original_rgb):
    """Check each numbered path and the rock between independently readable paths."""
    panel = members[0][2][0]
    original = original_rgb(panel['slot'])
    if tuple(panel['pixels']) != (original.shape[1], original.shape[0]):
        return []
    left, top, right, bottom = panel['pixelBox']
    if not (0 <= left < right <= original.shape[1] and 0 <= top < bottom <= original.shape[0]):
        return []
    frame = right-left,bottom-top
    rgb = original[top:bottom,left:right]
    paths, checked = [], []
    for row,entry,panels in members:
        local, = panels
        stroke = local['solidStroke']
        points = ((np.asarray(stroke['points'])-[left,top])/frame).tolist()
        _, y, _, end = local['numeral']['box']
        samples = rock_samples(rgb,points,end-y)
        if len(samples) < 3:
            continue
        paths.append({'label':row['number'],'points':points})
        photo = {**local,'surfaceBasis':'local_numbered_panel','extent':'photographed_ink_only',
                 'rockSamples':[[[x+left,y+top] for x,y in pair] for pair in samples]}
        checked.append((row,entry,panels,photo))
    witnesses = surface_samples(frame,paths)
    if not ink_on_one_surface(rgb,witnesses):
        return []
    native = [np.asarray(witness['interior'])*frame for witness in witnesses]
    if any((np.linalg.norm(a-b,axis=1) >= max(3,.035*frame[0])).sum() < 2 for a,b in combinations(native,2)):
        return []
    return checked


def authored_cliffs(docs, entries, rows, plates, composite, primary, original_rgb, *, established=()):
    descriptions = wall_descriptions(docs)
    if not descriptions:
        return []
    urls = {doc['url'] for doc in docs}
    sector = place_name(descriptions[primary]['sector'])
    subjects = {(entry['place'],entry['label'],entry['name']):entry for entry in entries}
    route_names = {normalized(entry['name']) for entry in entries if entry['name']}
    scopes = defaultdict(list)
    local_candidates = defaultdict(list)
    local_panels = defaultdict(set)
    for row in rows:
        key = row['place'],row['number'],row['name']
        if (key[:2] in established or not key[2] or place_name(key[0]) != sector or
                not (entry := subjects.get(key)) or not (records := verified_route_records(entry,urls)) or
                not authored_route_types(entry['table'])):
            continue
        panels = local_panel_evidence(row,composite,docs)
        declared = {normalized(panel['name']) for panel in panels}
        modern = modern_placements(entry,plates,docs,primary,records[0]['sourceSectorId'],original_rgb)
        for panel in panels:
            local_panels[key[0],normalized(panel['name'])].add((panel['originalSha256'],panel['panelId']))
        reason = 'conflicting_named_cliff_panels' if len(declared)>1 else 'photographed_cliff_local_name_unverified'
        if len(declared)==1 and not JOINT_FACE.search(panels[0]['name']):
            name, = declared
            title = panels[0]['name']
            if NAMED_FACE.match(title):
                if len(modern)==1:
                    scopes[key[0],name].append((row,entry,panels,modern[0]))
                    continue
                reason = 'photographed_cliff_numbered_surface_unverified'
            if PANEL_TITLE.fullmatch(title) and name not in route_names and place_name(title)!=sector:
                reason = 'photographed_cliff_local_surface_unverified'
                if (len(panels)==1 and panels[0].get('solidStroke') and
                        not any(CROSS_FACE.search(normalized(source['fields'].get('Grade',''))) for source in entry['table'])):
                    local_candidates[key[0],name].append((row,entry,panels))
        row['physicalRockHold'] = {'code':reason,'authorDescriptions':descriptions,'panels':panels,
                                   'photographedSurfaces':modern}
    for identity,members in local_candidates.items():
        if len({row['number'] for row,_,_ in members}) < 2 or len(local_panels[identity]) != 1:
            continue
        for row,entry,panels,photo in local_surfaces(members,original_rgb):
            row.pop('physicalRockHold',None)
            scopes[identity].append((row,entry,panels,photo))
    proofs = []
    for (subsection, name), members in scopes.items():
        originals = {panel['panelId']:panel for _,_,panels,_ in members for panel in panels}
        if len(originals) != 1:
            for row,_,panels,modern in members:
                row['physicalRockHold'] = {'code':'named_cliff_panel_identity_requires_registration',
                                           'authorDescriptions':descriptions,'panels':panels,'photographedSurfaces':[modern]}
            continue
        panel, = originals.values()
        proofs.append({'recipe':RECIPE,'kind':'cliff','name':panel['name'],'subsection':subsection,'sourceKey':name,
                       'panel':panel,'routes':[row['number'] for row,_,_,_ in members], 'descriptions':descriptions,
                       'rows':{row['number']:{'name':row['name'],'photo':modern,
                                             'tableCitations':[source['citation'] for source in entry['table']]}
                               for row,entry,_,modern in members}})
    return proofs
