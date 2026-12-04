"""Exhaustive omission evidence for a bounded, passive lettered-table PDF."""
from collections import defaultdict
from contextlib import closing
import ctypes
from hashlib import sha256
import re
import resource
import subprocess
from tempfile import TemporaryFile

import pypdfium2 as pdfium
from pypdfium2 import raw
from psycopg.types.json import Jsonb

from rockingest_engine import source_map_links
from rockingest_engine.db import foreground_unit
from rockingest_engine.fact_revisions import wire_digest
import lettered_boulder_pdf as table

POLICY = 'lettered-pdf-complete-text-evidence-v1'
UNIT = 'lettered_pdf_text_evidence'
ACCESS = 'sector_access'
ACCESS_GAPS = frozenset(('parking','approach','parking_connection'))
ACCESS_KIND = 'PARKING_AND_APPROACH_NOT_STATED'
ELEMENTS = frozenset(('photograph','location','guidebook_map',ACCESS))
MAX_BYTES = 8*1024**2
MAX_PAGES = 48
MAX_ROWS = 256
MAX_FONT_REPORT = 128*1024
PLAIN_WORDS = re.compile(r"[^\W\d_]+(?:[ '’\-–]+[^\W\d_]+)*\Z")
NON_TABLE_HEADING = re.compile(r'\b(?:contents|index|legend|copyright|appendix|credits?|parking|approach|map|overview)\b',re.I)
ACCESS_CLUE = re.compile(
    r'\b(?:access|approach\w*|directions?|arriv\w*|parking|park|car[ -]?parks?|walk\w*|hike\w*|'
    r'roads?|tracks?|trails?|paths?|footpaths?|footbridges?|crossings?|gates?|stairs?|trailheads?|'
    r'drive|driving|bus|shuttle|train|station|entrances?|exits?|'
    r'(?:follow|turn|head|go|cross|continue) (?:left|right|north|south|east|west|along|toward\w*|past|the)|'
    r'acessos?|accesos?|aproxima(?:ç|c|ci)\w*|estacion\w*|parque|percursos?|senderos?|trilhos?|'
    r'caminh\w*|caminos?|puertas?|portões?|port[aã]o|entradas?|saídas?|estradas?|carreteras?)\b',re.I)
TRAVEL_UNIT = (r'(?<![^\W\d_])(?:min(?:s?|utes?|utos?)|seconds?|segundos?|hours?|horas?|'
               r'kilomet(?:re|er)s?|(?:kil|quil)[oó]metros?|km|met(?:re|er|ro)s?|m|mi|miles?)\b')
TRAVEL_ORIGIN = r'\b(?:from|away|outside|beyond|desde|de|dos?|das?|del|a partir de|até|hasta)\b'
TRAVEL_CLUE = re.compile(rf'(?:{TRAVEL_UNIT}\.?\s+{TRAVEL_ORIGIN}|{TRAVEL_ORIGIN}.{{1,60}}{TRAVEL_UNIT})',re.I)
QUALIFIED_HEADING = re.compile(r'\s+[-–—]\s+|[;:|()]')
# Only the standalone area/sector labels use this grammar. Table columns
# already assign a role, and their climbing names and notes have their own rules.
NAME_PARTICLES = frozenset('a al à and au aux d da das de del des di do dos du e el et i la las le les los of o the y'.split())
HEADING_CLAUSE = re.compile(
    r'\b(?:is|are|was|were|has|have|had|can|must|should|will|shall|é|são|está|estão|es|son|hay)\s+\S+|'
    r'\bse\s+(?:chega\w*|accede\w*|llega\w*|encontra\w*)\b',re.I)
NOTE_WORDS = frozenset('sit seated stand standing low crouch start starts finish topout top out left right edge wall face slab arete arête corner mantle compression traverse overhang lip direct from on the high heel hook feet match middle central sloper jug ledge'.split())
SAFE_FONTS = {f'Helvetica{s}' for s in ('','-Bold','-Oblique','-BoldOblique')} | {
    f'Courier{s}' for s in ('','-Bold','-Oblique','-BoldOblique')} | {
    f'Times-{s}' for s in ('Roman','Bold','Italic','BoldItalic')}
ACTIVE_NAMES = set(b'''
    ObjStm XRef Encrypt Prev XRefStm EmbeddedFile EmbeddedFiles Filespec EF AF AFRelationship
    Annots AcroForm XFA RichMedia OpenAction AA JavaScript JS URI URL Launch GoToR GoToE
    SubmitForm ImportData Rendition Collection Reference Ref F FFilter FDecodeParms Metadata
    OCG OCGs OCProperties Type3 CharProcs Pattern Shading XObject Image Form ExtGState SMask
    ActualText Alt StructTreeRoot StructParent Properties Names Dests
'''.split())
FONT_ROW = re.compile(r'^(\S+)\s+Type 1\s+(Standard|WinAnsi)\s+no\s+no\s+no\s+\d+\s+\d+$')
EXPECTED = {'photograph':'rock photograph','location':'measured or estimated position for the climb or its rock',
            'guidebook_map':'guidebook map covering this container',
            ACCESS:'parking, approach directions or connection from a parking origin to this sector'}


def place_label(text):
    """A standalone title is a bounded proper label or remains unaccounted source prose."""
    if not plain(text) or HEADING_CLAUSE.search(text,text.find(' ')+1):
        return False
    labels = [word.strip("'’") for word in re.split(r"[ \-–]+",text)]
    def named(word):
        return word[0].isupper() or (len(word)>2 and word[:2] in ("d'","d’","l'","l’") and word[2].isupper())
    return bool(labels and all(labels) and len(labels)<=12 and named(labels[-1]) and
                all(named(word) or word in NAME_PARTICLES for word in labels))


def access_clue(pages):
    """Potential access wording in any native source role, including titles and table cells."""
    for page in pages[:MAX_PAGES]:
        lines=[line.strip() for line in page['text'].splitlines() if line.strip()]
        for line in lines:
            match=ACCESS_CLUE.search(line) or TRAVEL_CLUE.search(line)
            code='lettered_pdf_access_clue_unresolved'
            if not match and len(lines)==1:
                # The text-only heading grammar does not interpret qualifiers.
                # Keep any such statement as context still needing a reading.
                match=QUALIFIED_HEADING.search(line)
                title=line[5:] if page['number']==1 and line.startswith('AREA ') else line
                if not match and not place_label(title):
                    code='lettered_pdf_access_heading_unaccounted'
            if match or code=='lettered_pdf_access_heading_unaccounted':
                start=max(0,match.start()-80) if match else 0
                return {'code':code,'page':page['number'],'pageId':str(page['id']),
                        'textSha256':sha256(page['text'].encode()).hexdigest(),'quote':line[start:start+200]}
    return None


def report_limit():
    resource.setrlimit(resource.RLIMIT_FSIZE,(MAX_FONT_REPORT,MAX_FONT_REPORT))
    resource.setrlimit(resource.RLIMIT_AS,(400_000_000,400_000_000))


def base_fonts(path):
    with TemporaryFile() as output:
        try:
            result = subprocess.run(['pdffonts',str(path)],stdout=output,stderr=subprocess.DEVNULL,
                                    timeout=12,preexec_fn=report_limit)
        except (OSError,subprocess.TimeoutExpired):
            return None
        if result.returncode or output.tell()>=MAX_FONT_REPORT:
            return None
        output.seek(0)
        rows = output.read(MAX_FONT_REPORT).decode('ascii',errors='replace').splitlines()[2:]
    fonts = [FONT_ROW.fullmatch(line.strip()) for line in rows]
    return sorted({m[1] for m in fonts}) if fonts and all(m and m[1] in SAFE_FONTS for m in fonts) else None


def passive_document(path, expected):
    with path.open('rb') as stream:
        body=stream.read(MAX_BYTES+1)
    if len(body)>MAX_BYTES:
        return 'lettered_text_scope_byte_limit'
    if sha256(body).hexdigest()!=expected:
        return 'lettered_text_scope_original_changed'
    end = re.search(rb'\nstartxref\s+(\d{1,12})\s+%%EOF\s*\Z',body)
    if not end or body.count(b'%%EOF')!=1 or not body[int(end[1]):].startswith(b'xref'):
        return 'lettered_text_scope_pdf_structure_unverified'
    # Restricted to classic cross references. Decode PDF name escapes before
    # excluding package features not covered by the page-object census.
    for token in re.finditer(rb'/([^\x00\t\n\f\r ()<>\[\]{}/%]+)',body):
        name=re.sub(rb'#([0-9a-fA-F]{2})',lambda m:bytes([int(m[1],16)]),token[1])
        if name in ACTIVE_NAMES:
            return 'lettered_text_scope_active_or_embedded_content'
    return None


def plain(text):
    return bool(1<len(text)<=140 and PLAIN_WORDS.fullmatch(text))


def table_rows(reading, expected):
    panels,issues,covered = table.parse(reading)
    if issues or not panels or len(covered)!=len(reading):
        return False
    measured = [(panel['rock'],entry['printedNumber'],entry['header']) for panel in panels for entry in panel['entries']]
    if sorted(measured)!=sorted((item['rock'],item['printedNumber'],item['header']) for item in expected):
        return False
    return all((not panel['rockName'] or plain(panel['rockName'])) and panel['entries'] and all(
        entry['grade'] and plain(entry['name']) and (not entry['description'] or
        set(entry['description'].lower().split())<=NOTE_WORDS) for entry in panel['entries']) for panel in panels)


def text_objects(page):
    if raw.FPDFPage_GetAnnotCount(page):
        return None
    left,bottom,right,top=page.get_bbox()
    count=0
    for obj in page.get_objects(max_depth=1):
        clip = raw.FPDFPageObj_GetClipPath(obj)
        if (obj.type!=raw.FPDF_PAGEOBJ_TEXT or raw.FPDFTextObj_GetTextRenderMode(obj)!=0 or
                raw.FPDFPageObj_GetMarkedContentID(obj)!=-1 or
                clip and raw.FPDFClipPath_CountPaths(clip)>0):
            return None
        l,b,r,t=obj.get_bounds()
        color=[ctypes.c_uint() for _ in range(4)]
        if not (left<=l<r<=right and bottom<=b<t<=top and
                raw.FPDFPageObj_GetFillColor(obj,*(ctypes.byref(c) for c in color)) and
                color[-1].value==255 and max(c.value for c in color[:3])<=200):
            return None
        count+=1
    return count or None


def examine(path, original, pages, readings, secondary):
    """Cover every source page, both text readings and every visible PDF object."""
    def held(code,page=None):
        return {'policy':POLICY,'code':code,**({'page':page} if page else {})}
    if not 3<=len(pages)<=MAX_PAGES or not secondary:
        return held('lettered_text_scope_page_limit_or_unread')
    if not 1<=len(readings)<=MAX_ROWS:
        return held('lettered_text_scope_row_limit')
    if code:=passive_document(path,original):
        return held(code)
    fonts = base_fonts(path)
    if not fonts:
        return held('lettered_text_scope_unsupported_font')
    accepted = defaultdict(list)
    for entry in readings:
        accepted[entry['page']].append(entry)
    sectors = {item['sector'] for item in readings}
    second_pages=secondary[:-1] if secondary[-1]=='' else secondary
    census, sector = [], None
    with pdfium.PdfDocument(path) as document:
        if (len(document)!=len(pages) or not raw.FPDF_DocumentHasValidCrossReferenceTable(document) or
                raw.FPDFDoc_GetAttachmentCount(document)!=0 or raw.FPDFDoc_GetJavaScriptActionCount(document)!=0 or
                raw.FPDF_GetFormType(document)!=0 or raw.FPDF_GetSecurityHandlerRevision(document)!=-1 or
                len(second_pages)!=len(pages)):
            return held('lettered_text_scope_pdf_structure_unverified')
        for number, page in enumerate(pages,1):
            primary = table.rows(page)
            geometric = [table.quote(row) for row in primary]
            measured = [' '.join(line.split()) for line in second_pages[number-1].splitlines() if line.strip()]
            if (page['number']!=number or not geometric or geometric!=measured or
                    ' '.join(geometric)!=' '.join(page['text'].split())):
                return held('lettered_text_scope_page_readings_disagree',number)
            with closing(document[number-1]) as pdf_page, closing(pdf_page.get_textpage()) as text:
                objects=text_objects(pdf_page)
                if not objects or ' '.join(text.get_text_range().split())!=' '.join(geometric):
                    return held('lettered_text_scope_unexamined_page_objects',number)
            if number==1 and len(geometric)==1 and geometric[0].startswith('AREA ') and plain(geometric[0][5:]):
                kind='area'
            elif (len(geometric)==1 and geometric[0] in sectors and plain(geometric[0]) and
                  not NON_TABLE_HEADING.search(geometric[0])):
                kind,sector='sector',geometric[0]
            elif (accepted[number] and sector and all(row['sector']==sector for row in accepted[number]) and
                  table_rows(primary,accepted[number])):
                kind='lettered_table'
            else:
                return held('lettered_text_scope_unrecognized_page_content',number)
            census.append({'number':number,'id':str(page['id']),'kind':kind,'textObjects':objects,
                           'textSha256':sha256(page['text'].encode()).hexdigest(),'imageSha256':page['image_blob'],
                           'orderedReadingSha256':wire_digest(measured)})
    clue=access_clue(pages)
    return {'policy':POLICY,'originalSha256':original,'fonts':fonts,'pages':census,
            'accessCoverage':clue or {'status':'NO_ACCESS_CLUE'}}


def persist(db,version,proof,readings):
    if not proof.get('pages') or version['sha256']!=proof['originalSha256'] or version['original_blob']!=version['sha256']:
        return None
    problems, containers, parents = set(),set(),defaultdict(set)
    for reading in readings:
        if reading.get('layout')!=table.LAYOUT:
            return None
        subject,kind=reading['subjectId'],reading['subjectKind']
        if kind=='problem':
            problems.add(subject)
        if kind in ('sector','area'):
            containers.add(subject)
        if reading['field']=='subject_relation':
            parents[subject].add(reading['value']['targetSourceSubjectId'])
    bindings={}
    for problem in sorted(problems):
        branch=[problem]
        for _ in range(3):
            targets = parents[branch[-1]]
            if len(targets)!=1 or targets.intersection(branch):
                return None
            branch.append(next(iter(targets)))
        if set(branch[-2:])<=containers:
            bindings[problem]=branch
    if len(bindings)!=len(problems) or not bindings:
        return None
    source = {'policy':POLICY,'proof':proof,'bindings':bindings,
              'versionId':str(version['id']),'sourceId':str(version['source_id'])}
    input_key = wire_digest(source)
    pages = db.execute('SELECT id,number,url,title FROM pages WHERE version_id=%s ORDER BY number',(version['id'],)).fetchall()
    # The ordinary PDF link reader also sees the original. With only approved text objects
    # and standard unembedded fonts on every page, there is no image or drawing to QR-scan.
    maps = source_map_links.links({'captured':[],'original':version['original_blob'],'pages':pages},resolve=False)
    if maps['documents']!=len(proof['pages']) or maps['linkCount']!=0:
        return None
    prior = source_map_links.receipt(db,version['id'])
    if prior and (not prior['complete'] or prior.get('linkCount') or prior.get('documents')!=len(pages)
                  or (prior.get('qr') or {}).get('detections')):
        return None
    link_id=foreground_unit(db,version['id'],source_map_links.UNIT_KIND,source_map_links.UNIT_VERSION,
                            {'stage':source_map_links.STAGE})
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL AND workflow_id IS NULL',
               (Jsonb({**maps,'wholeTextEvidenceSha256':input_key}),link_id))
    key=foreground_unit(db,version['id'],UNIT,input_key,source)
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',
               (Jsonb({'sourceEvidenceSha256':input_key}),key))
    return {'id':key,'sha256':input_key,'subjects':sorted(bindings)}


def scope(db,version,candidate,target):
    """Recover the same complete, current edition for planning or revalidating a sealed envelope."""
    pointer=candidate.get('_letteredTextOnly')
    if not pointer or not candidate.get('_foreground') or not version['capture_closed'] or version['media_type']!='application/pdf':
        return None
    row=db.execute('SELECT input,receipt FROM units WHERE id=%s AND version_id=%s AND kind=%s',
                   (pointer['id'],version['id'],UNIT)).fetchone()
    if not row or row.get('receipt')!={'sourceEvidenceSha256':pointer['sha256']} or wire_digest(row['input'])!=pointer['sha256']:
        return None
    data=row['input']
    if ((data['policy'],data['versionId'],data['sourceId'],data['proof']['originalSha256'])!=
            (POLICY,str(version['id']),str(version['source_id']),version['sha256']) or version['sha256']!=version['original_blob']):
        return None
    records=candidate['records']
    def subjects(record):
        return {s['subjectId'] for s in record['fields'].get('sources',[]) if s['sourceId']==data['sourceId']}
    if target=='guidebook_map':
        allowed={s for branch in data['bindings'].values() for s in branch[-2:]}
        if len(records)!=1 or len(subjects(records[0]))!=1 or not subjects(records[0])<=allowed:
            return None
    else:
        branch=data['bindings'].get(candidate.get('subjectId'))
        if not branch or records[0]['fields']['kind']!='PROBLEM':
            return None
        climb=records[0]['fields']['climb']
        projected = [records[0]['id'],climb['rockId'],climb['sectorId'],climb['areaId']]
        record_ids={record['id']:record for record in records}
        if any(identifier not in record_ids or subjects(record_ids[identifier])!={subject}
               for identifier,subject in zip(projected,branch,strict=True)):
            return None
    pages=db.execute('SELECT id,number,sha256,image_blob,text,title,url FROM pages WHERE version_id=%s ORDER BY number',
                     (version['id'],)).fetchall()
    observed=[(str(p['id']),p['number'],sha256(p['text'].encode()).hexdigest(),p['image_blob']) for p in pages]
    if observed!=[(p['id'],p['number'],p['textSha256'],p['imageSha256']) for p in data['proof']['pages']]:
        return None
    if target==ACCESS and (data['proof'].get('accessCoverage')!={'status':'NO_ACCESS_CLUE'} or access_clue(pages)):
        return None
    return pointer['sha256'],pages


def sector_access_omission(db, version, candidate, owner, *, plan=True):
    """Settle one shared sector question using the exact current, exhaustive PDF evidence."""
    access=candidate.get('access') or {}
    if (not ACCESS_GAPS<=set(access.get('missing',[])) or access.get('complete') or access.get('parkingIds') or
            access.get('approachIds') or not candidate.get('_letteredTextOnly') or
            any(r['fields']['kind'] in ('PARKING','APPROACH','PATH_SEGMENT') for r in candidate['records'])):
        return None
    sector=next((r for r in candidate['records'] if r['id']==access['sectorId']),None)
    if not sector or 'referenceRevision' in sector or sector['fields']['kind']!='SECTOR' or sector['fields'].get('generated'):
        return None
    aliases=dict(owner.get('aliases') or ())
    sector_id=aliases.get(sector['id'],sector['id'])
    for stated in owner['records']:
        record=stated['record']
        if record.get('stage')=='ARCHIVED':
            continue
        if (record['kind']=='PARKING' and sector_id in record.get('sectorIds',[]) or
                record['kind']=='APPROACH' and record.get('sectorId')==sector_id):
            return None
    fields=sector['fields']
    if fields.get('approachNotStated') or any(m['kind']=='SOURCE_MAP' for m in fields.get('media',[])):
        return None
    subjects={s['subjectId'] for s in fields['sources'] if s['sourceId']==str(version['source_id'])}
    if len(subjects)!=1 or not sector['evidenceIds']:
        return None
    subject,=subjects
    if db.execute("""SELECT 1 FROM facts WHERE version_id=%s AND NOT superseded AND NOT removed
           AND (field IN ('served_by_parking','approach_route') OR subject_kind IN ('parking','approach'))
           UNION ALL
           SELECT 1 FROM climb_requirements WHERE version_id=%s AND resource_key=ANY(%s)
           AND kind IN ('omission:approach','approach-routing') AND state NOT IN ('verified','absent')
           LIMIT 1""",(version['id'],version['id'],[sector['id'],subject])).fetchone():
        return None
    if not (proof:=scope(db,version,candidate,ACCESS)):
        return None
    digest,pages=proof
    from rockingest_engine import source_map_links
    links=source_map_links.receipt(db,version['id'])
    if not links or not links['complete'] or links.get('linkCount') or links.get('documents')!=len(pages) or (links.get('qr') or {}).get('detections'):
        return None
    from rockingest_engine.climb_assessment import ask
    reduced={'id':sector['id'],'records':[sector],'_foreground':True,'errors':candidate['errors'],
             **{k:candidate[k] for k in ('_workId','_generation') if k in candidate}}
    entry=ask(db,version,reduced,{'elements':[ACCESS],'pages':pages,'subjectIds':[subject],
                                  'sourceScopeSha256':digest},plan=plan)
    if plan:
        candidate['errors']=reduced['errors']
    if entry:
        return {'kind':ACCESS_KIND,'sourceSubjectId':subject,'wholeSourceEvidenceSha256':digest,
                'assessment':{k:v for k,v in entry.items() if k!='element'}}


def assess(unit, proof, original):
    data = unit['input']
    element, = data['elements']
    expected = [(p['id'],p['number'],p['textSha256'],p['imageSha256']) for p in proof['pages']]
    if (element not in ELEMENTS or not data['sourceCaptureClosed'] or proof['originalSha256']!=original or
            expected!=[(p['id'],p['number'],p['sha256'],p['imageSha256']) for p in data['scopeManifest']] or
            not data['evidence'] or any(p.get('originalLinks') or
                (p['id'],p['number'],p['sha256'],p['imageSha256']) not in expected for p in data['evidence'])):
        return None
    if element==ACCESS and proof.get('accessCoverage')!={'status':'NO_ACCESS_CLUE'}:
        return None
    method = 'poppler-whole-text-layout' if unit['kind']=='climb_verify_absence' else 'pdfium-whole-object-census'
    return {'method':method,'originalSha256':original,'wholeSourceEvidenceSha256':data['sourceScopeSha256'],
            'assessments':[{'element':element,'status':'ABSENT','pageIds':list(dict.fromkeys(p['id'] for p in data['evidence'])),
                'reason':f'All {len(expected)} original pages contain only the cited title, sector headings and climbing tables. '
                         f'The source gives no {EXPECTED[element]}.'}]}
