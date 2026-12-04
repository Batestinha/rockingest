"""Read rasterized PDF table cells independently of their searchable text."""
import csv
from functools import lru_cache
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
import re
import subprocess
import unicodedata

from PIL import Image, ImageOps, ImageStat

from . import proposal_protocol as protocol, review
from .__main__ import FeedError, packed, scope

KIND = 'pdfTableName'
POLICY = 'pdf-table-name-raster-v1'
LABEL, NAME, TEXT = 'printed-row-label', 'printed-name-cell', 'table-text'
HEADING = 'printed-table-heading'
CELL_PADDING = 12
MAX_PER_SCAN = 8
NAME_CONFIDENCE = (88,80)

SCHEMA = """
CREATE TABLE IF NOT EXISTS pdf_name_checks(
 key TEXT PRIMARY KEY, source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,
 item_key TEXT NOT NULL, inventory TEXT NOT NULL, snapshot TEXT NOT NULL,
 observed_at INTEGER NOT NULL, state TEXT NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pdf_name_checks_scope ON pdf_name_checks(source,edition,section,observed_at);
CREATE TABLE IF NOT EXISTS pdf_name_plans(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, basis TEXT NOT NULL,
 PRIMARY KEY(source,edition,section));
"""


def canon(value):
    return ' '.join(unicodedata.normalize('NFC',value).split())


def label(value):
    return canon(value).upper().replace('’',"'").replace('′',"'")


def unmarked(value):
    return ''.join(c for c in unicodedata.normalize('NFD',value) if not unicodedata.combining(c))


def name_shape(value):
    return ''.join(unmarked(value).casefold().split())


@lru_cache(maxsize=1)
def installed_languages():
    result = subprocess.run(['tesseract','--list-langs'],capture_output=True,timeout=4,check=True,text=True)
    return frozenset(result.stdout.splitlines()[1:])


def read_tesseract(raw,language,mode,form='tsv'):
    result = subprocess.run(['tesseract','stdin','stdout','-l',language,'--psm',str(mode),form],
                            input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=8,check=True,
                            env={**os.environ,'OMP_THREAD_LIMIT':'1'})
    if len(result.stdout)>16384:
        raise ValueError('raster_output_limit')
    return result.stdout.decode('utf-8')


def words(raw,language,mode):
    content = read_tesseract(raw,language,mode)
    cells = []
    lines = set()
    for row in csv.DictReader(StringIO(content),delimiter='\t',quoting=csv.QUOTE_NONE):
        if row.get('level')!='5' or not row.get('text','').strip():
            continue
        lines.add(tuple(row[k] for k in ('page_num','block_num','par_num','line_num')))
        cells.append((row['text'],float(row['conf']),int(row['left']),int(row['width']),int(row['height']),int(row['top'])))
    return cells if len(lines)==1 and len(cells)<=24 else []


def coherent(raw,language,modes,minimum,normal):
    reads = [words(raw,language,mode) for mode in modes]
    if not all(reads):
        return None
    literals = [normal(' '.join(word[0] for word in read)) for read in reads]
    scores = [min(word[1] for word in read) for read in reads]
    limits = minimum if isinstance(minimum,tuple) else (minimum,)*len(reads)
    if len(set(literals))!=1 or any(a<b for a,b in zip(scores,limits,strict=True)) or not 1<=len(literals[0])<=240:
        return None
    return literals[0],round(min(scores),1),reads[0]


def dark_pixels(raw):
    with Image.open(BytesIO(raw)) as image:
        if image.format!='PNG' or image.width>1224 or image.height>224:
            raise ValueError('pdf_name_raster_frame_invalid')
        return ImageOps.autocontrast(image.convert('L'),cutoff=1).point([255 if v<110 else 0 for v in range(256)])


def heading_reading(raw,language):
    # A colored heading can have light print. Tesseract needs the interior
    # polarity corrected separately from the white border on a signed cell.
    with Image.open(BytesIO(raw)) as image:
        pad = CELL_PADDING
        if image.format!='PNG' or not (2*pad<image.width<=1224 and 2*pad<image.height<=224):
            raise ValueError('pdf_name_raster_frame_invalid')
        inside = image.convert('L').crop((pad,pad,image.width-pad,image.height-pad))
        if ImageStat.Stat(inside).median[0]<150:
            adjusted = ImageOps.autocontrast(ImageOps.invert(inside),cutoff=1)
            output = BytesIO()
            ImageOps.expand(adjusted,border=pad,fill=255).save(output,format='PNG')
            raw = output.getvalue()
    return coherent(raw,language,(7,13),75,canon)


def whitespace_between(ink,left,right):
    _,_,x,width,height,y = left
    _,_,next_x,_,next_height,next_y = right
    start,end = x+width,next_x
    top,bottom = min(y,next_y),max(y+height,next_y+next_height)
    minimum = max(2,round(min(height,next_height)*.18))
    if not (0<=start<end<=ink.width and 0<=top<bottom<=ink.height and end-start>=minimum):
        return False
    mask = ink.load()
    span = 0
    for column in range(start,end):
        dark = sum(bool(mask[column,row]) for row in range(top,bottom))
        span = span+1 if dark<=1 else 0
        if span>=minimum:
            return True
    return False


def printed_spacing(retained,visible,words,ink):
    # Corroborate added boundaries with blank columns of original raster ink.
    old = retained.split()
    new = visible.split()
    if len(new)<=len(old) or len(new)!=len(words):
        return False
    existing = {sum(len(s) for s in old[:i]) for i in range(1,len(old))}
    expected = {sum(len(s) for s in new[:i]) for i in range(1,len(new))}
    return existing<=expected and all(whitespace_between(ink,left,right) for i,(left,right) in
            enumerate(zip(words,words[1:]),1) if sum(len(s) for s in new[:i]) not in existing)


def printed_marks(retained,visible,raw,language,ink):
    old,new = [list(''.join(v.split())) for v in (retained,visible)]
    if len(old)!=len(new):
        return False
    changed = [i for i,(before,after) in enumerate(zip(old,new)) if before.casefold()!=after.casefold()]
    if not changed or any(unmarked(new[i]).casefold()!=old[i].casefold() for i in changed):
        return False
    glyphs = []
    for row in read_tesseract(raw,language,7,'makebox').splitlines():
        char,x0,y0,x1,y1,_ = row.rsplit(maxsplit=5)
        glyphs.append((char,int(x0),int(y0),int(x1),int(y1)))
    if ''.join(g[0] for g in glyphs)!=''.join(new):
        return False
    # A recognized accented letter must have visible ink extending above a
    # comparable plain letter on the same baseline. Unsupported marks stay open.
    for index in changed:
        g = glyphs[index]
        baseline,top = g[2],g[4]
        comparable = [q for q in glyphs if q[0]==unmarked(g[0]) and abs(q[2]-baseline)<=2]
        if not comparable:
            return False
        base_top = max(q[4] for q in comparable)
        if not (0<=g[1]<g[3]<=ink.width and 0<=baseline<base_top<top<=ink.height and
                top-base_top>=max(2,(top-baseline)*.12)):
            return False
        cap = ink.crop((g[1],ink.height-top,g[3],ink.height-base_top))
        if cap.histogram()[255]<3:
            return False
    return True


def compare(retained,found,raw,language):
    visible,confidence,word_geometry = found
    original = canon(retained)
    if visible.casefold()==original.casefold():
        return 'match','same_raster_and_retained_name',visible,confidence
    if name_shape(original)!=name_shape(visible):
        return 'unverified','raster_name_disagreement',visible,confidence
    spacing = unmarked(original).casefold()!=unmarked(visible).casefold()
    accents = ''.join(original.casefold().split())!=''.join(visible.casefold().split())
    ink = dark_pixels(raw)
    if spacing and not printed_spacing(original,visible,word_geometry,ink):
        return 'unverified','raster_word_boundary_unverified',visible,confidence
    if accents and not printed_marks(original,visible,raw,language,ink):
        return 'unverified','raster_diacritic_shape_unverified',visible,confidence
    return 'mismatch','raster_spacing_and_diacritics' if spacing and accents else (
        'raster_word_boundary' if spacing else 'raster_additional_diacritic'),visible,confidence


def read_refs(db,feed,row,item):
    evidence = item['evidence']
    refs = {ref['role']:ref for ref in evidence}
    roles = (TEXT,HEADING,LABEL,NAME) if item['textOrigin']=='capture_raster_ocr' else (TEXT,LABEL,NAME)
    if len(evidence)!=len(roles) or set(refs)!=set(roles):
        raise ValueError('pdf_name_packet_invalid')
    first = refs[TEXT]
    if any((ref['pdfNameItem'],ref['sourceBasis'],ref['pageId'],ref['page'],ref['imageSha256'],ref['expectedTextSha256'])!=(
            item['key'],item['sourceBasis'],item['locator']['pageId'],item['locator']['page'],
            first['imageSha256'],item['locator']['expectedTextSha256']) or ref['textOrigin']!=item['textOrigin'] for ref in evidence):
        raise ValueError('pdf_name_packet_invalid')
    receipts = []
    reads = {}
    for role in roles:
        ref = refs[role]
        stored = db.execute("""SELECT capability,locator FROM observed_evidence WHERE
          (source,edition,section,item_key,id,snapshot)=(?,?,?,?,?,?)""",
                            (*scope(row),item['key'],ref['id'],row['capture_snapshot'])).fetchone()
        if (not stored or json.loads(stored['locator'])!=ref):
            raise ValueError('pdf_name_packet_not_observed')
        raw,headers = feed.evidence(row['source'],row['edition'],row['inventory'],item['key'],ref['id'],
                                    row['capture_snapshot'],stored['capability'])
        expected = ref['expectedTextSha256'] if role==TEXT else ref['imageSha256']
        if (headers.get('X-Evidence-Source-Sha256')!=expected or headers.get('X-Evidence-Role')!=role or
                headers.get('X-Evidence-Representation')!=ref['kind'] or
                headers.get('X-Evidence-Edition-Sha256')!=row['original_sha'] or
                headers.get('X-Evidence-Page')!=str(ref['page']) or
                headers.get_content_type()!=('text/plain' if role==TEXT else 'image/png') or
                role==TEXT and sha256(raw).hexdigest()!=expected):
            raise ValueError('pdf_name_evidence_mismatch')
        reads[role] = raw
        receipts.append({'role':role,'evidenceId':ref['id'],'sourceSha256':expected,
                         'readSha256':sha256(raw).hexdigest(),'cell':ref.get('cell',{}).get('box')})
    if len({r['readSha256'] for r in receipts})!=len(roles):
        raise ValueError('pdf_name_evidence_duplicate')
    return reads,receipts,refs


def inspect(db,feed,row,item,language,previous=None):
    if item['status']!='bound':
        return {'state':'unverified','reason':item['status']}
    try:
        reads,receipts,refs = read_refs(db,feed,row,item)
    except FeedError as error:
        return {'state':'unverified','reason':error.reason}
    except (ValueError,TypeError,KeyError):
        return {'state':'unverified','reason':'pdf_name_signed_evidence_unverified'}
    checks = {'rasterReader':'local_tesseract','language':language,'readReceipts':receipts,'textOrigin':item['textOrigin']}
    try:
        if not {'eng',*language.split('+')}<=installed_languages():
            return {**checks,'state':'unverified','reason':'pdf_name_raster_language_unavailable'}
        if HEADING in reads:
            heading = heading_reading(reads[HEADING],language)
            if not heading or heading[0].casefold()!=canon(refs[HEADING]['cell']['text']).casefold():
                return {**checks,'state':'unverified','reason':'pdf_name_raster_table_heading_unverified'}
        anchor = coherent(reads[LABEL],'eng',(7,10),85,label)
        if not anchor or anchor[0]!=label(item['number']):
            return {**checks,'state':'unverified','reason':'pdf_name_raster_row_label_unverified'}
        found = coherent(reads[NAME],language,(7,13),NAME_CONFIDENCE,canon)
        if not found or not any(c.isalpha() for c in found[0]):
            return {**checks,'state':'unverified','reason':'pdf_name_raster_name_unverified'}
        state,reason,value,confidence = compare(item['name'],found,reads[NAME],language)
        if item['textOrigin']=='capture_raster_ocr' and state=='match':
            if previous and compare(previous,found,reads[NAME],language)[0]=='mismatch':
                reason = 'raster_shape_confirms_corrected_retained_name'
            else:
                state,reason = 'unverified','pdf_name_same_raster_engine_agreement'
    except FileNotFoundError:
        return {**checks,'state':'unverified','reason':'pdf_name_raster_reader_unavailable'}
    except (subprocess.SubprocessError,OSError,UnicodeError,ValueError,KeyError):
        return {**checks,'state':'unverified','reason':'pdf_name_raster_read_failed'}
    return {**checks,'state':state,'reason':reason,'rasterName':value,'confidence':confidence,
            'observedName':item['name'],'retainedTableName':item['tableName'],'rasterLabel':anchor[0],
            'rasterEvidenceId':refs[NAME]['id']}


def record(db,row,item,key,result,now):
    result = {**result,'originalSha256':row['original_sha'],'outputSnapshot':row['output_snapshot'],
              'row':{k:item[k] for k in ('locator','number','name','retention','textOrigin','sourceBasis') if k in item}}
    db.execute('INSERT INTO pdf_name_checks VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING',
               (key,*scope(row),item['key'],row['inventory'],row['capture_snapshot'],now,result['state'],packed(result)))
    if result['state'] not in ('mismatch','match'):
        return
    refs = {ref['role']:ref for ref in item['evidence']}
    field = KIND
    asserted = {'value':item['name'],'retainedTableName':item['tableName'],'retention':item['retention'],
                'sourceSubjectId':item.get('sourceSubjectId'),'observedInventoryId':row['inventory']}
    in_scope = {**item,'editionSha256':row['original_sha'],
                'locator':{**item['locator'],'sourceSha256':refs[NAME]['imageSha256']}}
    recorded = review.assessment(row,in_scope,refs[NAME],field=field,placement=item['key'],
                  source_value=result['rasterName'],target=in_scope,checks=(POLICY,result),
                  additional_evidence=tuple(refs[role] for role in (TEXT,LABEL,HEADING) if role in refs),
                  comparison=(asserted,result['state']=='match'))
    if recorded:
        review.persist(db,row,recorded,now)


def ready(db,policy,selected=None):
    state = """SELECT s.source,s.edition,s.section,s.inventory,i.original_sha,i.snapshot AS output_snapshot,
      a.complete_snapshot AS capture_snapshot, ? || s.inventory || i.snapshot || a.complete_snapshot AS basis
      FROM sections s JOIN capture_scans a USING(source,edition,section)
      JOIN review_item_scans i USING(source,edition,section)
      WHERE i.inventory=s.inventory AND a.inventory=s.inventory AND a.complete_snapshot IS NOT NULL
        AND s.status='active' AND a.cursor=0 AND s.cursor=0 AND a.error IS NULL AND s.error IS NULL"""
    if selected:
        return db.execute(state+' AND (s.source,s.edition,s.section)=(?,?,?)',(policy,*scope(selected))).fetchone()
    return db.execute(f"""WITH scoped AS ({state}) SELECT r.* FROM scoped r
      LEFT JOIN pdf_name_plans p USING(source,edition,section)
      WHERE r.basis IS NOT p.basis AND EXISTS (SELECT 1 FROM capture_items c
        WHERE (c.source,c.edition,c.section,c.inventory,c.snapshot,c.kind)=
             (r.source,r.edition,r.section,r.inventory,r.capture_snapshot,?))
      ORDER BY r.source,r.edition,r.section LIMIT 1""",(policy,KIND)).fetchone()


def step(db,feed,now,language='spa+por+eng'):
    """One read per poll. Revisit active findings first, then sample each stable scope."""
    policy = protocol.digest([POLICY,language])
    row = ready(db,policy)
    if not row:
        return
    candidates = [json.loads(r['item']) for r in db.execute("""SELECT item FROM capture_items
         WHERE (source,edition,section,inventory,snapshot,kind)=(?,?,?,?,?,?)""",
         (*scope(row),row['inventory'],row['capture_snapshot'],KIND))]
    prior = {r['key'] for r in db.execute("""SELECT key FROM pdf_name_checks
             WHERE (source,edition,section,inventory,snapshot)=(?,?,?,?,?)""",
             (*scope(row),row['inventory'],row['capture_snapshot']))}
    known = {r[0]:r[1] for r in db.execute("""SELECT json_extract(h.observation,'$.itemKey'),
          json_extract(h.observation,'$.hold.detail.currentAssertion.value') FROM holds h
          JOIN review_findings f USING(key) WHERE (h.source,h.edition,h.section)=(?,?,?)
          AND json_extract(h.observation,'$.hold.detail.field')=? AND h.state IN ('open','review_pending')""",
                                      (*scope(row),KIND))}
    ranked = sorted(candidates,key=lambda item:protocol.digest([POLICY,row['original_sha'],item['key']]))
    urgent = [item for item in ranked if item['key'] in known]
    sample = ranked[:3]
    reserved = {item['key'] for item in (*urgent,*sample)}
    attention = [item for item in ranked if item['key'] not in reserved and (
                 item.get('attention') or item['status']!='bound')]
    planned = {item['key']:item for item in (*urgent,*attention[:MAX_PER_SCAN-3],*sample)}
    for item in planned.values():
        key = protocol.digest([row['basis'],*scope(row),item['key']])
        if key in prior:
            continue
        result = inspect(db,feed,row,item,language,known.get(item['key']))
        with db:
            current = ready(db,policy,row)
            if current and current['basis']==row['basis']:
                record(db,row,item,key,result,now)
        return
    with db:
        db.execute("""INSERT INTO pdf_name_plans VALUES(?,?,?,?) ON CONFLICT(source,edition,section)
                    DO UPDATE SET basis=excluded.basis WHERE basis IS NOT excluded.basis""",(*scope(row),row['basis']))


def export(db,limit):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='pdf_name_checks'").fetchone():
        return []
    return [{**dict(row),'result':json.loads(row['result'])} for row in db.execute(
        'SELECT * FROM pdf_name_checks ORDER BY observed_at DESC,key LIMIT ?',(limit,))]
