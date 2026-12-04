"""Read-only pairing of a held website row, a local historical key and a numbered trace."""

from collections import defaultdict
from io import BytesIO

from fastapi import HTTPException
from PIL import Image

from . import guide_capture_accounting as accounting, guide_capture_coverage as capture
from . import guide_capture_companions as companions, guide_website_assessment as website
from .db import canonical, digest
from .guide_historical_questions import region
from .guide_observer_evidence import preview, sha
from .web_sector_reading import normalized

FIELD = 'websitePhysicalRock'
RECIPE = 'numbered-local-physical-rock-v1'
HOLD = 'physical_rock_unresolved'
MAX_PACKETS = 64
MAX_POINTS = 100
ROW = 'physicalRockRow'
SHEET = 'physicalRockSheet'


def gallery_key(citation):
    return tuple(citation.get(key) for key in ('sourceUrl','sourceSha256','domPath','language'))


def native_rows(row, panel, tables):
    primary = accounting.native_key(row.get('source') or {})
    cited = panel.get('sourceNameCitations') or []
    keys = [accounting.native_key(cite) for cite in cited] if cited else [primary]
    if not primary or primary not in keys or None in keys or len(set(keys))!=len(keys) or len(keys)>4:
        return []
    matches = [tables[key][0] for key in keys if len(tables[key])==1]
    if len(matches)!=len(keys):
        return []
    identity = {accounting.publisher_id(item.get('publisherRecord')) for item,_ in matches}
    if (len(identity)!=1 or None in identity or len({item['locator']['sourceUrl'] for item,_ in matches})!=len(matches) or
            any(item['status']!='captured' or not item['publisherRecord']['datasetShas'] or
                (item.get('number'),item.get('name'))!=(row['number'],row['name']) for item,_ in matches)):
        return []
    return sorted(matches,key=lambda pair:pair[0]['key'])


def local_panel(row, view, galleries, tables):
    panel = view.get('panel')
    if not panel or view.get('number')!=row['number']:
        return None
    original,pixels,slot = panel.get('originalSha256'),panel.get('pixels'),view.get('slot')
    if (not sha(original) or original!=view.get('originalSha256') or slot!=panel.get('slot') or
            type(slot) is not int or slot<=0):
        return None
    frame = panel.get('panelBox')
    heading,numeral,printed = (panel.get(key) or {} for key in ('heading','numeral','printedLegendRow'))
    areas = [region(box,pixels) for box in (frame,panel.get('legendBox'),heading.get('box'),numeral.get('box'),printed.get('box'))]
    if (not all(areas) or panel.get('panelId')!=digest([original,frame]) or
            not heading.get('text') or len(heading['text'])>240 or heading.get('ocrConfidence',0)<75 or
            numeral.get('number')!=row['number'] or printed.get('number')!=row['number']):
        return None
    def inside(inner, outer):
        return outer[0]<=inner[0]<inner[2]<=outer[2] and outer[1]<=inner[1]<inner[3]<=outer[3]
    face,key,title,number,legend = areas
    if not (inside(title,key) and inside(legend,key) and inside(number,face) and
            face[0]<=key[0]<key[2]<=face[2] and (key[3]<=face[1] or face[3]<=key[1])):
        return None

    bindings = native_rows(row,panel,tables)
    if not bindings:
        return None
    printed_name = (printed.get('colourKeyName') or {}).get('name') if panel.get('sourceNameCitations') else printed.get('name')
    if not printed_name or normalized(printed_name)!=normalized(row['name']):
        return None

    primary = gallery_key(view.get('source') or {})
    cited = [gallery_key(cite) for cite in panel.get('galleryCitations',[])]
    if not primary[2] or primary not in cited or len(set(cited))!=len(cited) or len(cited)>4:
        return None
    captures = [galleries[key][0] for key in cited if len(galleries[key])==1]
    if len(captures)!=len(cited):
        return None
    sector = bindings[0][0]['publisherRecord']['sourceSectorId']
    for gallery,_ in captures:
        binding = gallery.get('binding') or ()
        if (len(binding)<2 or binding[1]!=sector or gallery.get('slot')!=slot or
                gallery.get('originalSha256')!=original or gallery.get('originalStatus')!='bound' or
                gallery['originalProvenance']['sourceUrl']!=panel.get('imageUrl') or
                gallery['originalProvenance']!=captures[0][0]['originalProvenance']):
            return None
    item,specs = captures[cited.index(primary)]
    image = [spec for spec in specs if spec['kind']=='source-preview' and spec.get('galleryProvenance')==item['originalProvenance']]
    if len(image)!=1:
        return None
    source_rows = [(entry,specs[0]) for entry,specs in bindings if len(specs)==1 and specs[0]['kind']=='capture-block']
    if len(source_rows)!=len(bindings):
        return None
    return {'panelId':panel['panelId'],'slot':slot,'pixels':pixels,'originalSha256':original,'panelBox':frame,
            'heading':{'text':heading['text'],'box':heading['box']},
            'number':{'label':row['number'],'box':numeral['box']},
            'legend':{'name':printed_name,'box':printed['box']},
            'galleryPlacements':[{'itemKey':entry['key'],'locator':entry['locator']} for entry,_ in captures],
            'sourceImage':item['originalProvenance']},(item,image[0]),source_rows


def trace_for(row, view, panel, requirement):
    if view.get('trace')!='verified' or not requirement or requirement['state']!='verified':
        return {'state':'trace_unavailable'}
    stroke = view['panel'].get('solidStroke') or {}
    basis,receipt = requirement['input'],requirement['receipt'] or {}
    geometry = basis.get('geometrySha256')
    number = row['number']
    expected = (panel['originalSha256'],panel['panelId'],panel['panelBox'])
    if (tuple(stroke.get(key) for key in ('originalSha256','panelId','panelBox'))!=expected or
            tuple(basis.get(key) for key in ('originalSha256','panelId','panelBox'))!=expected or
            stroke.get('number')!=number or basis.get('number')!=number or basis.get('subjectId')!=row['subjectId'] or
            stroke.get('numeralBox')!=panel['number']['box'] or stroke.get('printedKeyBox')!=panel['legend']['box'] or
            basis.get('solidStroke')!=stroke or stroke.get('pigment')!=view['panel']['numeral'].get('pigment') or
            not sha(geometry) or receipt.get('geometrySha256')!=geometry or receipt.get('originalSha256')!=expected[0]):
        return {'state':'trace_binding_unverified'}
    points = stroke.get('points')
    w,h = panel['pixels']
    if (not isinstance(points,list) or not 2<=len(points)<=MAX_POINTS or any(
            not isinstance(p,list) or len(p)!=2 or not all(type(v) in (float,int) for v in p) or
            not (0<=p[0]<w and 0<=p[1]<h) for p in points) or points[0]==points[-1]):
        return {'state':'trace_binding_unverified'}
    x0,y0,x1,y1 = panel['panelBox']
    state = 'confined_to_panel' if all(x0<=x<x1 and y0<=y<y1 for x,y in points) else 'leaves_panel'
    proof = {'state':state,'points':points,'requirementId':str(requirement['id']),'geometrySha256':geometry}
    if shared := stroke.get('sharedLower'):
        point = shared.get('point')
        if (not shared.get('peerNumber') or shared['peerNumber']==number or
                not isinstance(point,list) or len(point)!=2 or not all(type(v) in (int,float) for v in point) or
                not (x0<=point[0]<x1 and y0<=point[1]<y1)):
            return {'state':'trace_binding_unverified'}
        proof['sharedLower'] = {'peerNumber':shared['peerNumber'],'point':point}
    return proof


def packets(db, edition, inventory, section, found, entries):
    if edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):
        return []
    galleries,tables = defaultdict(list),defaultdict(list)
    for item,specs in found:
        if item['kind']=='gallery':
            galleries[gallery_key(item['locator'])].append((item,specs))
        elif item['kind']=='tableRow' and (key:=accounting.native_key(item['locator'])):
            tables[key].append((item,specs))

    candidates = []
    subjects = defaultdict(int)
    for row in entries:
        subjects[row.get('subjectId')] += 1
        if not row.get('subjectId') or HOLD not in row.get('assemblyErrors',[]) or not row.get('name'):
            continue
        choices = [(view,local_panel(row,view,galleries,tables)) for view in row.get('appearances',[]) if view.get('panel')]
        if len(choices)==1 and choices[0][1]:
            view,(panel,image,publisher_rows) = choices[0]
            candidates.append((row,view,panel,image,publisher_rows))
    if not candidates or len(candidates)>min(MAX_PACKETS,capture.MAX_ITEMS-len(found)):
        return []
    trace_ids = [view['traceRequirementId'] for _,view,*_ in candidates
                 if view.get('trace')=='verified' and view.get('traceRequirementId')]
    traces = {str(r['id']):r for r in db.execute("""SELECT id,input,state,receipt FROM climb_requirements
        WHERE version_id=%s AND kind='source_appearance_trace' AND id=ANY(%s::uuid[])""",
        (edition['id'],trace_ids)).fetchall()} if trace_ids else {}
    output = []
    for row,view,panel,image,publisher_rows in candidates:
        if subjects[row['subjectId']]!=1:
            continue
        panel['trace'] = trace_for(row,view,panel,traces.get(view.get('traceRequirementId')))
        parts = [(website.IMAGE,SHEET,*image),*((website.TEXT,ROW,*p) for p in publisher_rows)]
        details = {'panel':panel,'sourceSubjectId':row['subjectId'],
                   'publisherRows':[{'itemKey':entry['key'],'publisherRecord':entry['publisherRecord'],
                                     'locator':entry['locator']} for entry,_ in publisher_rows]}
        common = {'contract':website.CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
                  'editionSha256':edition['sha256'],'inventoryId':str(inventory),'section':section,'field':FIELD,
                  'name':row['name'],'number':row['number'],'place':row['place']}
        question = digest([RECIPE,edition['sha256'],section,details,parts])
        key = digest([RECIPE,question])
        identity = {**{k:common[k] for k in ('field','name','number','place')},'key':key,'kind':website.KIND,
                    'questionKey':question,'scopeSha256':question,'targeted':True,'slot':panel['slot'],'panelId':panel['panelId'],
                    'sourceSubjectId':row['subjectId']}
        selectors = [{'kind':kind,'role':role,'page':None,'sha256':entry['originalSha256'] if kind==website.IMAGE else
                      entry['locator']['sourceSha256'],'physicalRockItem':key,'archiveItemKey':entry['key'],
                      'archiveEvidenceId':digest([entry['key'],spec])} for kind,role,entry,spec in parts]
        manifest = {**common,'complete':True,'questionKey':question,'scopeSha256':question,
                    'originalsSha256':digest(selectors),'sourceProof':details,
                    'originals':[{'id':digest([key,spec]),**spec} for spec in selectors]}
        evidence = [*selectors,{'kind':website.MANIFEST,'role':'inspectionScope','page':None,
                                'physicalRockItem':key,'sha256':question}]
        output.append((identity,evidence,manifest))
    return output


def read(db, edition, inventory, section, item, selector, entries, found):
    matches = [(refs,manifest) for entry,refs,manifest in packets(db,edition,inventory,section,found,entries)
               if entry['key']==item]
    selected = {**selector}
    evidence_id = selected.pop('id')
    if len(matches)!=1 or selected not in matches[0][0] or evidence_id!=digest([item,selected]):
        raise HTTPException(409,'physical_rock_scope_stale')
    _, manifest = matches[0]
    ref = selected['sha256']
    if selected['kind']==website.MANIFEST:
        return canonical(manifest),'application/json',ref

    sources = [spec for entry,refs in found for spec in refs if entry['key']==selected['archiveItemKey'] and
               digest([entry['key'],spec])==selected['archiveEvidenceId']]
    if len(sources)!=1:
        raise HTTPException(409,'physical_rock_original_stale')
    source, = sources
    if selected['kind']==website.TEXT:
        return capture.block_evidence(edition,source)
    raw = companions.reopen(source['galleryProvenance'])
    try:
        with Image.open(BytesIO(raw)) as image:
            if list(image.size)!=manifest['sourceProof']['panel']['pixels']:
                raise HTTPException(409,'physical_rock_original_frame_changed')
    except (OSError,ValueError,Image.DecompressionBombError):
        raise HTTPException(409,'physical_rock_original_frame_unverified') from None
    return preview(raw,ref,retained_gallery=True),'image/jpeg',ref
