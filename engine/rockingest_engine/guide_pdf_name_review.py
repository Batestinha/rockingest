"""Scoped, answer-free raster evidence for retained PDF table name readings."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from math import ceil, floor
import re

from fastapi import HTTPException
from PIL import Image

from .db import digest
from .guide_observer_evidence import MAX_SOURCE_IMAGE, MAX_TEXT, pdf_name_page, read_blob, sha
from .guide_observer_projection import MAX_PDF_ITEMS

KIND = 'pdfTableName'
RECIPE = 'captured-pdf-table-name-v1'
LAYOUT = 'lettered_boulder_table'
RASTER_LAYOUTS = frozenset(('scanned_lettered_boulder_table','fading_lettered_boulder_table'))
ROLES = ('table-text', 'printed-row-label', 'printed-name-cell')
HEADING = 'printed-table-heading'


def box(value):
    if not isinstance(value,dict):
        return None
    coords = [value.get(k) for k in ('x','y','width','height')]
    if any(type(n) not in (int,float) or not 0<=n<=1 for n in coords):
        return None
    x,y,w,h = coords
    return [x,y,x+w,y+h] if w and h and x+w<=1.00001 and y+h<=1.00001 else None


def inside(outer,inner):
    return (outer[0]-.00002<=inner[0]<inner[2]<=outer[2]+.00002 and
            outer[1]-.00002<=inner[1]<inner[3]<=outer[3]+.00002)


def literal(value):
    return isinstance(value,str) and 0<len(value)<=240 and bool(value.strip())


def normalized_label(value):
    return value.upper().replace('’',"'").replace('′',"'")


def observations(data):
    retained = set()
    for row in data.get('entries',()):
        source = row.get('source') or {}
        proof = source.get('table') or {}
        if proof.get('layout')==LAYOUT:
            retained.add(digest([source.get('page'),proof.get('rowRegion'),proof.get('cells'),proof.get('pageImageSha256')]))
            yield source.get('page'),row.get('number'),row.get('name'),row.get('subjectId'),proof,None
    for issue in data.get('unresolved',()):
        reason = issue.get('code','')
        if reason in ('lettered_table_sector_context_unverified','lettered_table_second_read_disagrees',
                      'lettered_table_name_unverified','lettered_table_row_alignment_unverified'):
            if digest([issue.get('page'),issue.get('rowRegion'),issue.get('cells'),issue.get('pageImageSha256')]) in retained:
                continue
            name = ((issue.get('cells') or {}).get('name') or {}).get('text')
            yield issue.get('page'),issue.get('number'),name,None,issue,reason


def row_packet(edition,section,reading,pages):
    number,label,name,subject,proof,reason = reading
    page = pages.get(number) if type(number) is int else None
    row = box(proof.get('rowRegion') or proof.get('region'))
    if not page or not row:
        return None
    loc = dict(page['locator'])
    loc['rowRegion'] = row
    printed = proof.get('cells') or {}
    def cell(role):
        value = printed.get(role) or {}
        return {'text':value.get('text'),'box':box(value.get('region'))}
    label_cell,name_cell = cell('label'),cell('name')
    row_key = digest([str(edition['id']),section,RECIPE,loc['pageId'],row])
    page_state = page['_capture']
    matching = (str(proof.get('pageId'))==loc['pageId'] and sha(loc['expectedTextSha256']) and
                proof.get('textSha256')==loc['expectedTextSha256']==page_state['blob']==page_state['captured_sha'])
    image = page_state.get('originalImageSha256')
    source_layout = proof.get('sourceLayout')
    raster = source_layout in RASTER_LAYOUTS
    panel,heading = box(proof.get('panelRegion')),box(proof.get('headingRegion'))
    heading_text = proof.get('heading')
    anchored = (panel and heading and inside(panel,row) and inside(panel,heading) and heading[3]<row[1]
                and literal(heading_text) and proof.get('secondTextReading')=='tesseract-panel'
                and all(sha(proof.get(k)) for k in ('visualReadingSha256','headingReadingSha256')))
    bound = (matching and sha(image) and proof.get('pageImageSha256')==image and
             page_state.get('captureKind')=='foreground_capture' and
             (anchored if raster else source_layout is None and page_state.get('nativeGeometry')))
    paired = (all(c['box'] and inside(row,c['box']) and literal(c['text']) for c in (label_cell,name_cell))
              and literal(label) and re.fullmatch(r"[A-Z]'?",normalized_label(label))
              and normalized_label(label_cell['text'])==normalized_label(label)
              and label_cell['box'][2]<name_cell['box'][0]
              and max(label_cell['box'][1],name_cell['box'][1])<min(label_cell['box'][3],name_cell['box'][3]))
    usable = bound and paired and literal(name)
    item = {'kind':KIND,'key':row_key,'locator':loc,
            'status':'bound' if usable else 'pdf_table_name_geometry_unverified' if bound else 'pdf_table_name_capture_unverified',
            'number':label if literal(label) else None,'name':name if literal(name) else None,
            'sourceSubjectId':str(subject) if subject else None,'retention':'unassigned' if reason or not subject else 'inventory',
            'attention':reason or ('source_name_unassigned' if not subject else
                                   'potential_joined_name' if literal(name) and len(name)>=12 and not any(c.isspace() for c in name) else None),
            'tableName':name_cell['text'] if literal(name_cell['text']) else None,
            'textOrigin':'capture_raster_ocr' if raster else 'capture_pdf_text'}
    if not usable:
        return item,[]
    heading_cell = {'text':heading_text,'box':heading} if raster else None
    item['sourceBasis'] = digest([image,loc,label_cell,name_cell,item['retention'],source_layout,panel,heading_cell,
                                 proof.get('visualReadingSha256'),proof.get('headingReadingSha256'),
                                 item['sourceSubjectId'],item['name']])
    common = {'pdfNameItem':row_key,'sourceBasis':item['sourceBasis'],'page':number,'pageId':loc['pageId'],
              'expectedTextSha256':loc['expectedTextSha256'],'imageSha256':image,'textOrigin':item['textOrigin']}
    specs = [{'kind':'page-text','role':ROLES[0],**common},
             *({'kind':'pdf-table-cell','role':role,'cell':value,**common}
               for role,value in zip(ROLES[1:],(label_cell,name_cell),strict=True))]
    if heading_cell:
        specs.append({'kind':'pdf-table-cell','role':HEADING,'cell':heading_cell,**common})
    return item,specs


def packets(edition,section,data,captured):
    pages = defaultdict(list)
    for item,_ in captured:
        if item['kind']=='pdfPage':
            pages[item['locator']['page']].append(item)
    unique = {number:matches[0] for number,matches in pages.items() if len(matches)==1}
    result = {}
    for reading in observations(data):
        if not (packet:=row_packet(edition,section,reading,unique)):
            continue
        item,specs = packet
        key = item['key']
        if previous:=result.get(key):
            result[key] = ({**previous[0],'status':'pdf_table_name_row_ambiguous'},[])
        else:
            if len(result)>=MAX_PDF_ITEMS:
                raise HTTPException(422,'pdf_table_name_inventory_limit')
            result[key] = (item,specs)
    return list(result.values())


def captured_page(row):
    locator = {'page':row['number'],'pageId':str(row['id']),'expectedTextSha256':row['sha256']}
    return {'kind':'pdfPage','locator':locator,'_capture':{
        'blob':row['blob'],'captured_sha':row['captured_sha'],'originalImageSha256':row['image_blob'] if (
            row['image_blob']==row['image_sha']) else None,'nativeGeometry':row.get('native_geometry'),
        'captureKind':row.get('capture_kind')}}


def native_witness(geometry,expected,specs):
    if not isinstance(geometry,dict):
        return False
    layers = geometry.get('layers') or []
    first = layers[0] if len(layers)==1 else {}
    text,spans = first.get('text'),first.get('spans')
    if (not isinstance(text,str) or not isinstance(spans,list) or len(spans)>6000 or
            sha256(text.encode()).hexdigest()!=expected):
        return False
    for spec in specs[1:]:
        region = spec['cell']['box']
        selected = []
        for span in spans:
            r = box(span.get('box'))
            a,b = span.get('start'),span.get('end')
            if (r and inside(region,r) and span.get('rotation')==0 and
                    type(a) is int and type(b) is int and 0<=a<b<=len(text)):
                selected.append((r[0],text[a:b]))
        if ' '.join(s for _,s in sorted(selected))!=spec['cell']['text']:
            return False
    return True


def read(db,edition,inventory,section,item_key,spec):
    page = pdf_name_page(db,edition,spec)
    captured = captured_page(page)
    if (page['image_blob']!=spec['imageSha256'] or captured['_capture']['originalImageSha256']!=spec['imageSha256'] or
            (page['geometry'] or {}).get('imageSha256')!=spec['imageSha256']):
        raise HTTPException(409,'pdf_name_review_page_changed')
    data = db.execute("""SELECT input FROM units WHERE id=%s AND version_id=%s AND kind='source_entry_inventory'""",
                      (inventory,edition['id'])).fetchone()
    defined = packets(edition,section,(data or {}).get('input') or {},[(captured,[])])
    matching = [(item,refs) for item,refs in defined if item['key']==item_key]
    if len(matching)!=1:
        raise HTTPException(409,'pdf_name_review_row_unverified')
    item, refs = matching[0]
    if (not any({**r,'id':digest([item_key,r])}==spec for r in refs) or
            spec['textOrigin']=='capture_pdf_text' and not native_witness(page['geometry'],spec['expectedTextSha256'],refs)):
        raise HTTPException(409,'pdf_name_review_row_unverified')
    scope = {'row':item['locator']['rowRegion'],'label':item['number']}
    text = read_blob(spec['expectedTextSha256'],MAX_TEXT)
    if spec['role']==ROLES[0]:
        return text,'text/plain',spec['expectedTextSha256'],scope
    raw = read_blob(spec['imageSha256'],MAX_SOURCE_IMAGE)
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.size!=(page['width'],page['height']) or max(image.size)>3000 or getattr(image,'n_frames',1)!=1:
                raise HTTPException(409,'pdf_name_review_frame_unverified')
            w,h = image.size
            x0,y0,x1,y1 = spec['cell']['box']
            x0,y0,x1,y1 = floor(x0*w),floor(y0*h),ceil(x1*w),ceil(y1*h)
            if not (4<=x1-x0<=1200 and 5<=y1-y0<=200):
                raise HTTPException(422,'pdf_name_review_cell_limit')
            cell = image.crop((x0,y0,x1,y1)).convert('L')
            canvas = Image.new('L',(cell.width+24,cell.height+24),color=255)
            canvas.paste(cell,(12,12))
            output = BytesIO()
            canvas.save(output,format='PNG')
    except (OSError,ValueError,Image.DecompressionBombError) as error:
        raise HTTPException(409,'pdf_name_review_frame_unverified') from error
    return output.getvalue(),'image/png',spec['imageSha256'],scope
