"""Bind a numbered photograph to an independently titled, illustrated cliff face."""
import re
from collections import defaultdict

import numpy as np

from rockingest_engine.web_sector_reading import cited, normalized, place_name
from rockingest_engine.website_pitch_capture import verified_route_records
from website_photo_sources import matched_views, visual_fields
from website_rock_faces import textured_rock


RECIPE = "publisher-described-numbered-cliff-v1"
DESCRIPTION = {
    "en": (r"\b(?:routes|climbs|lines) (?:begin|start) (?:midway|halfway) (?:up|on) (?:the|one) (?:wall|cliff|face)\b",
           r"\b(?:climb|climbing)\b[^.]{0,80}\btop of (?:the|that) (?:wall|cliff|face)\b"),
    "pt": (r"\bvias (?:comecam|iniciam|partem) (?:a meio|a meia altura) (?:da|do) (?:parede|falesia|penhasco)\b",
           r"\bescalar\b[^.]{0,80}\btopo d[ao] (?:parede|falesia|penhasco)\b"),
}
NAMED_FACE = re.compile(r"^(?:placa|parede|fal[eé]sia|penhasco|slab|wall|cliff|buttress)\s+\S", re.I)
JOINT_FACE = re.compile(r"\b(?:and|or|e|ou)\b|[/&]", re.I)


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
        if not proof or view['number'] != row['number']:
            continue
        slot = view['slot']
        plate = plates[slot]
        sheet = plate['reading']['compositePanels']
        original = plate['original']['original']
        heading, numeral, printed = (proof.get(key) or {} for key in ('heading','numeral','printedLegendRow'))
        printed_name = (printed.get('colourKeyName') or {}).get('name') if proof.get('sourceNameCitations') else printed.get('name')
        if (sheet.get('sharedLegend') or original != sheet['originalSha256'] or original != proof['originalSha256'] or
                heading.get('ocrConfidence', 0) < 75 or not numeral.get('nearbyPigmentBox') or
                printed.get('number') != row['number'] or normalized(printed_name or '') != normalized(row['name'])):
            continue
        frames = [panel for panel in sheet['panels'] if panel['id'] == proof['panelId'] and panel['box'] == proof['panelBox'] and
                  panel['legend']['heading'] == heading and numeral in panel['numerals']]
        if len(frames) != 1:
            continue
        citations = []
        for doc in documents:
            blocks = [block for block in doc['blocks'] if (item := block.get('galleryItem')) and item['index']+1 == slot and
                      item.get('assetUrl') == plate['original']['url'] and item.get('slug') == plate['gallery']['slug']]
            if len(blocks) == 1:
                citations.append(cited(blocks[0], doc))
        if len(citations) != len(documents) or citations != proof['galleryCitations']:
            continue
        placements.append({'name': heading['text'], 'slot': slot, 'pixelBox': proof['panelBox'],
                           'pixels': sheet['pixels'],
                           'originalSha256': original, 'heading': heading, 'panelId': proof['panelId'],
                           'numberedKey': printed, 'numeral': numeral, 'sources': citations})
    return placements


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


def authored_cliffs(docs, entries, rows, plates, composite, primary, original_rgb, *, established=()):
    descriptions = wall_descriptions(docs)
    if not descriptions:
        return []
    urls = {doc['url'] for doc in docs}
    sector = place_name(descriptions[primary]['sector'])
    subjects = {(entry['place'],entry['label'],entry['name']):entry for entry in entries}
    scopes = defaultdict(list)
    for row in rows:
        key = row['place'],row['number'],row['name']
        if (key[:2] in established or not key[2] or place_name(key[0]) != sector or
                not (entry := subjects.get(key)) or not (records := verified_route_records(entry,urls)) or
                any(r['fields']['Type'].casefold() not in ('single','multipitch') for r in entry['table'])):
            continue
        panels = local_panel_evidence(row,composite,docs)
        declared = {normalized(panel['name']) for panel in panels}
        modern = modern_placements(entry,plates,docs,primary,records[0]['sourceSectorId'],original_rgb)
        if (len(declared) != 1 or not panels or not NAMED_FACE.match(panels[0]['name']) or
                JOINT_FACE.search(panels[0]['name'])):
            reason = 'conflicting_named_cliff_panels' if len(declared)>1 else 'photographed_cliff_local_name_unverified'
        elif len(modern) != 1:
            reason = 'photographed_cliff_numbered_surface_unverified'
        else:
            name, = declared
            scopes[key[0],name].append((row,entry,panels,modern[0]))
            continue
        row['physicalRockHold'] = {'code':reason,'authorDescriptions':descriptions,'panels':panels,
                                   'photographedSurfaces':modern}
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
