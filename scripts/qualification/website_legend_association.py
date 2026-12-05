"""Read an explicitly listed climb on a locally titled, already bound cliff panel."""
import re
from unicodedata import normalize

from rockingest_engine.db import digest
from rockingest_engine.guide_historical_questions import region
from rockingest_engine.web_sector_reading import normalized
from rockingest_engine.website_pitch_capture import verified_route_records
from website_authored_cliff import authored_route_types, local_panel_evidence


FRENCH_GRADE = r'[1-9][abc][+-]?\??'


def within(inner,outer):
    return bool(inner and outer and outer[0]<=inner[0]<inner[2]<=outer[2] and outer[1]<=inner[1]<inner[3]<=outer[3])


def literal_name(value):
    return ' '.join(normalize('NFC',value).casefold().split())


def literal_panel(row,view,local):
    panel = view['panel']
    size = local['pixels']
    if panel.get('pixels') != size:
        return None
    face,key,title,legend,number = (panel['panelBox'],panel['legendBox'],panel['heading'].get('box'),
                                   panel['printedLegendRow'].get('box'),panel['numeral'].get('box'))
    if not (all(region(box,size) for box in (face,key,title,legend,number)) and
            within(title,key) and within(legend,key) and within(number,face) and
            face[0]<=key[0]<key[2]<=face[2] and (key[3]<=face[1] or face[3]<=key[1]) and
            (title[3]<=legend[1] or legend[3]<=title[1])):
        return None
    printed = panel['printedLegendRow']
    observed = printed.get('colourKeyName') or {}
    reading = observed.get('name') if panel.get('sourceNameCitations') else printed.get('name')
    raw = printed.get('text') or ''
    # Bind the number as an exact label and the whole route name separately.
    # Grade, length and fragmentary strokes have no role in the association.
    prefix = re.match(r'^\s*([^\s]+)\s*[-–—]\s*(.+?)(?:,\s*\d|$)',raw)
    if (not prefix or prefix[1]!=row['number'] or reading is None or
            literal_name(reading)!=literal_name(row['name']) or literal_name(prefix[2])!=literal_name(row['name']) or
            type(printed.get('ocrConfidence')) not in (int,float) or printed['ocrConfidence']<75 or
            panel['panelId']!=digest([local['originalSha256'],panel['panelBox']])):
        return None
    bounds = {'panelBox':face,'legendBox':key,'headingBox':title,'routeRowBox':legend,'numeralBox':number}
    return {**bounds,'originalSha256':local['originalSha256'],'pixels':size,'imageUrl':panel['imageUrl'],
            'panelId':panel['panelId'],'slot':view['slot'],'heading':panel['heading']['text'],
            'printedRow':{'number':prefix[1],'name':reading,'text':raw},'galleryCitations':local['sources']}


def same_titled_panel(cliff,evidence,sector):
    if cliff.get('kind')!='cliff' or cliff.get('parent_key')!=sector['key']:
        return False
    authored = ((cliff.get('citation') or {}).get('locator') or {}).get('photographedCliff') or {}
    existing = authored.get('panel') or {}
    return (literal_name(cliff.get('name') or '')==literal_name(evidence['heading']) and
            (existing.get('panelId'),existing.get('originalSha256'),existing.get('slot'),existing.get('pixelBox'))==
            (evidence['panelId'],evidence['originalSha256'],evidence['slot'],evidence['panelBox']) and
            existing.get('sources')==evidence['galleryCitations'])


def association(row,entry,plates,docs,context,sector_id):
    if (not row.get('subjectId') or row.get('rock') or not row.get('name') or not context or not sector_id or
            (row['place'],row['number'],row['name'])!=(entry['place'],entry['label'],entry['name'])):
        return None
    records = verified_route_records(entry,{doc['url'] for doc in docs})
    if (not records or records[0]['sourceSectorId']!=sector_id or not all(record.get('datasetSha256') for record in records) or
            not authored_route_types(entry['table'])):
        return None
    local = local_panel_evidence(row,plates,docs)
    if len(local)!=1:
        return None
    views = [view for view in row['appearances'] if (view.get('panel') or {}).get('panelId')==local[0]['panelId']]
    if len(views)!=1:
        return None
    view, = views
    evidence = literal_panel(row,view,local[0])
    if not evidence or normalized(evidence['heading']) in (normalized(row['place']),normalized(context['sector']['name'])):
        return None
    established = {cliff['sourceSubjectId']:cliff for cliff in (*context['rocks'].values(),*context['captionedBoulders'].values(),
            context.get('mainCliff')) if cliff and normalized(cliff.get('name') or '')==normalized(evidence['heading'])}
    if len(established)!=1:
        return None
    cliff, = established.values()
    if not same_titled_panel(cliff,evidence,context['sector']):
        return None
    evidence['traceRequirementId'] = view.get('traceRequirementId')
    evidence['trace'] = view.get('trace')
    return {'sourceSubjectId':row['subjectId'],'number':row['number'],'name':row['name'],'place':row['place'],
            'cliffName':cliff['name'],'cliffSourceSubjectId':cliff['sourceSubjectId'],
            'sectorSourceSubjectId':context['sector']['sourceSubjectId'],'publisherSectorId':sector_id,
            'original':evidence,'publisherRows':[{'locator':source['citation'],'record':record}
                 for source,record in zip(entry['table'],records,strict=True)]},cliff


def printed_grade_discrepancy(proof,entry):
    """Keep the printed photograph's reading distinct from website text."""
    original = proof['original']
    literal = original['printedRow']['text']
    prefix = r'^\s*'+re.escape(proof['number'])+r'\s*[-–—]\s*[^,]+,\s*'
    length = r'(?P<length>\d{1,3}\s*m(?:\s*\+\s*\d{1,3}\s*m){1,5})'
    cell = r'[LP]\s*(\d{1,2})\s*:\s*('+FRENCH_GRADE+r')'
    parsed = re.fullmatch(prefix+length+r',\s*(?P<grades>'+cell+r'(?:\s*,\s*'+cell+r'){1,5})\s*;?\s*',
                          literal,re.I)
    if not parsed:
        return None
    labels = re.findall(cell,parsed['grades'],re.I)
    if [index for index,_ in labels]!=[str(i+1) for i in range(len(labels))] or (
            len(parsed['length'].split('+'))!=len(labels)):
        return None
    table = entry['table'][0]['fields'].get('Grade')
    if not isinstance(table,str) or not 1<=len(table)<=500:
        return None
    alternatives = [part.strip().casefold() for part in re.sub(r'\[[^,\[\]]{1,80}\]\s*,','',table).split(',')]
    figure = [grade.casefold() for _,grade in labels]
    if (len(alternatives)!=len(figure) or any(not re.fullmatch(FRENCH_GRADE,part) for part in alternatives) or
            [grade.rstrip('?') for grade in figure]==[grade.rstrip('?') for grade in alternatives]):
        return None
    website = [{'reading':ref['printedGrade'],'source':ref['citation'],'slot':ref['slot']}
               for ref in entry.get('legends',()) if not ref.get('embeddedKey') and
               ref.get('label')==proof['number'] and literal_name(ref.get('name') or '')==literal_name(proof['name']) and
               ref.get('printedGrade')==table and ref.get('citation')]
    return {'code':'printed_panel_grade_discrepancy','number':proof['number'],'originalSha256':original['originalSha256'],
            'slot':original['slot'],'panelId':original['panelId'],'sourcePixelBox':original['routeRowBox'],
            'source':original['galleryCitations'][0],
            'printedPhotoLegend':{'text':literal,'length':parsed['length'],'grade':parsed['grades']},
            'websiteTable':{'reading':table,'rows':[ref['locator'] for ref in proof['publisherRows']]},
            'websiteCaptions':website[:4]}


def local_named_grade_discrepancy(scope,row,entry,version):
    """Retain one printed historical route-grade reading beside current website text.

    This is a literal conflict, never an effective grade or pitch-count
    election. Association must already be independently established by the
    ordinary reader. A usable alternate colour read must independently name
    the *whole* route on the same numbered row; malformed OCR does not become
    a second vote.
    """
    from rockingest_engine.reader_local_cliff_pending import panel_source
    source=panel_source(scope,row,version['id'])
    if (not source or (row['place'],row['number'],row['name'])!=(entry['place'],entry['label'],entry['name'])):
        return None
    tables=entry['table']; records=verified_route_records(entry,{p['url'] for p in scope['pages']})
    if (not records or set(map(digest,source['tableCitations']))!={digest(t['citation']) for t in tables} or
            any(r['sourceSectorId']!=source['citation']['locator']['publishedSectorRecord'] or
                not r.get('datasetSha256') for r in records)):
        return None
    printed=source['photo']['numberedKey']; readings=[]
    options=[{'name':printed.get('name'),'text':printed.get('text'),'confidence':printed.get('ocrConfidence')}]
    options.extend({'name':r.get('name'),'text':r.get('text'),'confidence':r.get('nameConfidence'),'channel':r.get('channel')}
                   for r in (printed.get('colourKeyName') or {}).get('observations',()))
    prefix=r'^\s*'+re.escape(row['number'])+r'\s*[-–—]\s*(?P<name>[^,]+),\s*'
    for option in options:
        if (not isinstance(option['text'],str) or not isinstance(option['name'],str) or
                type(option['confidence']) not in (int,float) or option['confidence']<75 or
                literal_name(option['name'])!=literal_name(row['name'])):
            continue
        parsed=re.fullmatch(prefix+r'(?P<length>\d{1,3}\s*m),\s*(?P<grade>'+FRENCH_GRADE+r')\s*[.;]?\s*',option['text'],re.I)
        if not parsed or literal_name(parsed['name'])!=literal_name(row['name']):
            continue
        readings.append({**option,'length':parsed['length'],'grade':parsed['grade']})
    if not readings or len({(reading['length'].replace(' ',''),reading['grade'].casefold()) for reading in readings})!=1:
        return None
    reading=max(readings,key=lambda r:r['confidence'])
    table=tables[0]['fields'].get('Grade')
    if (not isinstance(table,str) or not 1<=len(table)<=500 or
            re.sub(r'\s+','',table).rstrip('.;').casefold()==reading['grade'].casefold()):
        return None
    website=[{'reading':ref['printedGrade'],'source':ref['citation'],'slot':ref['slot']}
             for ref in entry.get('legends',()) if not ref.get('embeddedKey') and ref.get('label')==row['number'] and
             literal_name(ref.get('name') or '')==literal_name(row['name']) and isinstance(ref.get('printedGrade'),str) and
             ref['printedGrade'] and ref.get('citation')]
    photo=source['photo']
    return {'code':'printed_panel_grade_discrepancy','number':row['number'],'originalSha256':photo['originalSha256'],
            'slot':photo['slot'],'panelId':photo['panelId'],'sourcePixelBox':printed['box'],'source':source['view']['source'],
            'printedPhotoLegend':{'text':reading['text'],'length':reading['length'],'grade':reading['grade'],
                                  'opticalReadings':readings},
            'websiteTable':{'reading':table,'rows':[t['citation'] for t in tables]},'websiteCaptions':website[:4]}
