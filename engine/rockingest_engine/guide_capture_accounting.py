"""Reconcile immutable capture placements with the current source reading."""
from collections import Counter, defaultdict
from functools import lru_cache

from fastapi import HTTPException

from . import guide_historical_questions as historical
from . import guide_review_source
from .db import digest
from .guide_observer_evidence import MAX_TEXT, read_blob, sha
from .guide_proposal_semantics import LINE_FIELD, located_caption_rows, native_pdf_lines, pdf_fields

ACCOUNTING_VERSION = 'guide-capture-source-scopes-v8'
MAX_FACTS = 8192
MAX_PLACEMENTS = 80
FIELDS = {
    '#': ('printedNumber','source_label'), 'Sub Sector': ('place','location_description'),
    'Route Name': ('name','name'), 'Name': ('name','name'), 'Grade': ('grade','source_table_grade'),
    'Style': ('style','record_information'), 'Type': ('type','record_information'),
    'Opened by': ('firstAscentCredit','opened_by'), 'Date': ('firstAscentDate','opened_at'),
    'Rock Type': ('rockType','rock_type'), 'Quality': ('quality','quality'),
    'Bolt Conditions': ('equipment','equipment_condition'), 'Rebolted': ('equipment','equipment_condition'),
}
HOLD_FIELDS = {'place':{'location','physicalRock'},'name':{'name'},'grade':{'grade'},'style':{'style'},
               'type':{'type'},'equipment':{'equipment','equipment_condition'},
               'firstAscentCredit':{'firstAscentCredit','opened_by'},'firstAscentDate':{'firstAscentDate','opened_at'},
               'printedNumber':{'number','source_label'}}


def block_key(cite):
    if not isinstance(cite,dict) or not cite.get('sourceUrl') or not sha(cite.get('sourceSha256')) or not cite.get('block'):
        return None
    return tuple(cite.get(key) for key in ('sourceUrl','sourceSha256','block','domPath','stateSha256','stateRow'))


def disposition(item,field,status,reason,**location):
    return {'key':digest([item['key'],field,{k:v for k,v in location.items()
                                         if k not in ('readingIds','details','visualScope','reviewLiteral')}]),
            'field':field,'status':status,'reason':reason,**location}


def subject_for(row):
    return {'place':row.get('place'),'number':row.get('number'),'name':row.get('name')}


def exact_cell(label,value,fact):
    field = FIELDS[label][1]
    if fact['field']!=field:
        return False
    if field=='record_information':
        return fact['column']==label and isinstance(fact['value'],dict) and any(
            c.get('kind')==label.upper() and c.get('text')==value
            for c in fact['value'].get('classifications',[]) if isinstance(c,dict))
    if field=='equipment_condition':
        return fact['column'] in (None,label) and fact['value']==f'{label}: {value}'
    return fact['column'] in (None,label) and fact['value']==value


def native_key(locator):
    complete=block_key(locator)
    if not complete or not locator.get('domPath') or not sha(locator.get('stateSha256')) or type(locator.get('stateRow')) is not int:
        return None
    return (complete[0],complete[1],*complete[3:])


def publisher_id(record):
    if not isinstance(record,dict):
        return None
    identity=tuple(record.get(k) for k in ('collection','sourceSectorId','sourceRowId'))
    return identity if all(isinstance(value,str) and value for value in identity) else None


def verified_publisher(item,record):
    proof=item.get('publisherRecord')
    identity=publisher_id(proof)
    return bool(identity and identity==publisher_id(record) and record.get('datasetSha256') in proof.get('datasetShas',()))


def review_row(item,index,classification=None):
    """Bind the archived publisher row to a current inventory subject."""
    native = native_key(item['locator'])
    publisher = (classification or item).get('publisherRecord')
    if not native or not publisher_id(publisher) or not publisher.get('datasetShas') or not all(
            sha(ref) for ref in publisher['datasetShas']):
        return None
    sources = index['native_rows'][native]
    rows = index['native_entries'].get(native,())
    if sources!=1 or len(rows)>1:
        return {'status':'ambiguous_native_row'}
    if not rows or not rows[0].get('subjectId'):
        return {'status':'native_output_row_unavailable'}
    row, = rows
    subject = str(row['subjectId'])
    facts = index['native_facts'].get(native,())
    exact = [f for f in facts if verified_publisher(classification or item,f['publisher'])]
    competing = exact
    if classification:
        # A pitch may cite its route's row without becoming the catalogue
        # subject. Require its same-edition entity binding and immediate parent.
        cited = {f['id'] for f in exact}
        competing = [f for f in facts if f.get('kind') in ('route','pitch','problem') or f['id'] in cited]
        competing = [f for f in competing if not (f.get('kind')=='pitch' and f.get('parent')==subject)]
    if any(f['subject']!=subject for f in competing):
        return {'status':'ambiguous_native_subject'}
    locator = row['source']
    witness = {'status':'bound','sourceSubjectId':subject,'publisherRecord':publisher,
               'ordinaryLocator':{key:locator[key] for key in
                   ('sourceUrl','sourceSha256','block','domPath','stateSha256','stateRow')}}
    pending = {check.get('element') for check in row.get('pendingWork',[]) if isinstance(check,dict)}
    if parked:=[field for field,elements in sorted(HOLD_FIELDS.items()) if pending & elements]:
        witness['parkedFields'] = parked
    if root_facts := [f for f in exact if f['subject']==subject]:
        selected = min(root_facts,key=lambda f:f['id'])
        witness.update(factRevisionId=selected['id'],datasetSha256=selected['publisher']['datasetSha256'])
    return witness


def review_classifications(item,index):
    from .semantics import placeholder

    proof = item.get('_publisherClassifications')
    name = item.get('name')
    if not proof or not name or placeholder(name) or name.strip().casefold() in ('sem nome','—','–'):
        return None
    anchor = (item['locator']['sourceUrl'],publisher_id(proof['publisherRecord']))
    if index['classification_rows'][anchor]!=1:
        return None
    witness = review_row(item,index,proof)
    if witness and witness['status']=='bound':
        return {**witness,'columns':proof['columns']}


def review_information(item,index,accounted):
    proof = item.get('_publisherInformation')
    if not proof:
        return None
    anchor = (item['locator']['sourceUrl'],publisher_id(proof['publisherRecord']))
    if index['information_rows'][anchor]!=1:
        return {**proof,'status':'ambiguous_publisher_row'}
    bound = review_row(item,index,proof)
    if not bound:
        return None
    result = {**proof,**bound}
    conflicts = {cell['column'] for cell in accounted if cell['reason']=='conflicting_current_cell_reading'}
    if (conflicts and bound['status'] in ('bound','native_output_row_unavailable') and
            (agreed:=list(equivalent_information_readings(item,index,result,conflicts)))):
        result['equivalentCurrentReadings'] = agreed
    return result


def equivalent_information_readings(item,index,proof,conflicts):
    """Repeated facts can attest one literal on one verified publisher row."""
    # A translated page can have a distinct dataset blob. The normal
    # counterpart selector has already verified the facts against that peer.
    same_publisher = publisher_id(item.get('publisherRecord'))==publisher_id(proof['publisherRecord'])
    candidates = [(fact,same_publisher and reason=='independent_publisher_language_counterpart' or
                         verified_publisher(proof,fact['publisher']))
                  for facts,reason in row_facts(item,index) for fact in facts]
    for cell in proof['columns']:
        if cell['column'] not in conflicts or cell['label'] not in ('Bolt Conditions','Rebolted'):
            continue
        column,quote = cell['label'],cell['quote']
        observations = [fact for fact,verified in candidates if belongs_to_cell(fact,column) and verified]
        readings = {fact['id'] for fact in observations}
        if not 2<=len(readings)<=8 or any(not verified for fact,verified in candidates if belongs_to_cell(fact,column)):
            continue
        subjects = {fact['subject'] for fact in observations}
        subject = proof.get('sourceSubjectId')
        if len(subjects)!=1 or not all(subjects) or subject and subjects!={subject}:
            continue
        if all(exact_cell(column,quote,fact) for fact in observations):
            yield {**cell,'sourceSubjectId':next(iter(subjects)),'readingIds':sorted(readings)}


def belongs_to_cell(fact,label):
    field=FIELDS[label][1]
    return (fact['field']==field and fact['column'] in (None,label)
            and (field!='equipment_condition' or
                 isinstance(fact['value'],str) and fact['value'].startswith(f'{label}: ')))


def row_facts(item,index):
    source=item['locator']
    exact=index['blocks'].get(block_key(source),())
    native=native_key(source)
    if exact:
        yield exact,'exact_current_cell_reading'
    if native and index['native_rows'][native]==1:
        corroborated=[f for f in index['native_facts'].get(native,()) if verified_publisher(item,f['publisher'])]
        if corroborated:
            yield corroborated,'native_witness_current_cell_reading'
    group=item.get('publisherLanguageGroup')
    identity=publisher_id(item.get('publisherRecord'))
    if group and identity and native and index['native_rows'][native]==1 and source.get('language'):
        peers=index['publisher_rows'].get((group,identity),())
        languages=Counter(peer['locator'].get('language') for peer in peers)
        if languages and all(lang and count==1 for lang,count in languages.items()):
            for peer in peers:
                if peer['key']==item['key']:
                    continue
                other=native_key(peer['locator'])
                if other and index['native_rows'][other]==1:
                    proven=[f for f in index['native_facts'].get(other,()) if verified_publisher(peer,f['publisher'])]
                    if proven:
                        yield proven,'independent_publisher_language_counterpart'


def table(item,index):
    if not item.get('cells'):
        return [disposition(item,'sourceCoverage','coverage_hold','capture_table_cells_unverified')]
    key = block_key(item['locator'])
    rows = index['rows'].get(key,())
    row = rows[0] if len(rows)==1 else {}
    field_holds = {hold.get('element') for hold in row.get('pendingWork',[])}
    candidates = list(row_facts(item,index))
    columns = Counter(c['label'] for c in item['cells'])
    result = []
    for cell in item['cells']:
        label,value = cell['label'],cell['text']
        field = FIELDS.get(label,('sourceCoverage',None))[0]
        location = {'column':cell['column'],'label':label}
        if field=='grade' and value and value.strip().startswith('?'):
            location['details'] = {'meaning':'printed_grade_uncertain'}
        if field=='equipment' and value and value.strip().casefold()=='unknown':
            location['details'] = {'meaning':'printed_equipment_condition_unknown'}
        if cell['status']!='captured':
            status,reason = 'coverage_hold','captured_cell_text_unavailable'
        elif not value or not value.strip():
            status,reason = 'ignore','printed_cell_blank'
        elif field not in ('printedNumber','grade') and value.strip() in ('?','—','-','–'):
            status,reason = 'ignore','printed_cell_placeholder'
        elif not label or columns[label]>1:
            status,reason = 'coverage_hold','captured_column_unlabelled_or_repeated'
        elif label not in FIELDS:
            status,reason = 'coverage_hold','reader_column_not_mapped'
        elif len(rows)>1:
            status,reason = 'coverage_hold','reading_row_subject_ambiguous'
        else:
            per_cell = [(reason,[f for f in facts if belongs_to_cell(f,label)]) for facts,reason in candidates]
            source_reason,alternatives=next(((reason,facts) for reason,facts in per_cell if facts),(None,[]))
            subjects={f['subject'] for f in alternatives}
            if row.get('subjectId'):
                subjects.add(str(row['subjectId']))
            matches = sorted({f['id'] for f in alternatives if exact_cell(label,value,f)})
            if len(subjects)>1:
                result.append(disposition(item,field,'coverage_hold','reading_row_subject_ambiguous',**location))
                continue
            if len(matches)==1 and len(alternatives)==1:
                result.append(disposition(item,field,'read',source_reason,**location,readingIds=matches))
                continue
            if matches or alternatives:
                status,reason = 'coverage_hold','conflicting_current_cell_reading'
            elif field_holds & HOLD_FIELDS.get(field,set()):
                status,reason = 'parked','reported_current_field_hold'
            else:
                status,reason = 'coverage_hold','exact_capture_cell_not_bound_to_reading'
        result.append(disposition(item,field,status,reason,**location))
    return result


def view_key(locator,slot,original):
    key = block_key(locator)
    return (key,slot,original) if key and type(slot) is int and sha(original) else None


def source_placements(entries,inventory):
    views,keys,questions = defaultdict(dict),defaultdict(dict),defaultdict(list)
    for row in entries:
        for view in row.get('appearances',[]):
            panel = view.get('panel') or {}
            if not isinstance(panel,dict):
                panel = {}
            loc = view.get('source') or {}
            if anchor := view_key(loc,view.get('slot'),view.get('originalSha256')):
                reading = {'slot':view['slot'],'panelId':panel.get('panelId'),'number':view.get('number'),
                           'subject':subject_for(row),'box':panel.get('panelBox'),'trace':view.get('trace'),
                           'id':view.get('traceRequirementId'),'quote':view.get('quote')}
                views[anchor][digest(reading)] = reading
                if panel.get('legendBox') or panel.get('printedLegendRow') or panel.get('printedKeyRow'):
                    label=historical.number(view.get('number')) or historical.number(row.get('number'))
                    catalogue=label if not view.get('number') else None
                    observed={**panel,'number':label} if label else panel
                    frames,numbers,known,key=historical.observation(observed,catalogue=catalogue)
                    if label and not catalogue:
                        known.add(label)
                    questions[anchor].append((frames,numbers,known,key,catalogue))
    row_holds=[(issue,row) for row in entries for issue in row.get('appearanceHolds',[])]
    section_holds=[(issue,None) for issue in (*inventory.get('unresolved',[]),*inventory.get('documentaryMediaHolds',[]))]
    for issue,row in [*section_holds,*row_holds]:
        field = 'printedKey' if any(k in issue for k in ('printedLegendRow','printedKeyRow','legendBox')) else 'attachment'
        printed = issue.get('printedLegendRow') or issue.get('printedKeyRow') or {}
        for cite in (issue.get('source'),*(issue.get('galleryCitations') or [])):
            if anchor := view_key(cite,issue.get('slot'),issue.get('originalSha256')):
                if field=='printedKey' or issue.get('code','').startswith('composite_'):
                    catalogue=historical.number(row.get('number')) if row else None
                    questions[anchor].append((*historical.observation(issue,catalogue=catalogue),catalogue))
                if row is not None:
                    continue
                reading = {'field':field,'slot':issue['slot'],'panelId':issue.get('panelId'),
                           'box':printed.get('box') or issue.get('legendBox'),'printedLabel':printed.get('number'),
                           'code':issue.get('code') or 'source_placement_unresolved'}
                # The observed OCR string can change without changing this source placement.
                keys[anchor][digest(reading)] = reading
                panels = issue.get('panels') or ([issue] if issue.get('panelId') else [])
                heading = (issue.get('coverageScope') or {}).get('printedHeading') or {}
                for panel in panels:
                    if box:=panel.get('panelBox'):
                        item = {'field':'panelHeading','slot':issue['slot'],'panelId':panel.get('panelId'),
                                'box':heading.get('box') if len(panels)==1 and heading.get('box') else box,
                                'printedLabel':None,'code':'historical_panel_heading_unchecked'}
                        keys[anchor][digest(item)] = item
    return views,keys,questions


def gallery(item,index):
    slot = item.get('slot')
    origin = item.get('originalSha256')
    anchor = view_key(item['locator'],slot,origin)
    views = list(index['views'].get(anchor,{}).values())
    holds = list(index['keys'].get(anchor,{}).values())
    docs = index['documentary'].get(anchor,())
    result = []
    if not anchor:
        result.append(disposition(item,'attachment','coverage_hold',item.get('originalStatus') or 'capture_binding_unverified',slot=slot))
    elif not views and not docs:
        result.append(disposition(item,'attachment','coverage_hold','captured_original_has_no_exact_reader_placement',slot=slot))
    else:
        ids = sorted({r['id'] for r in views if r['id']} | {r['id'] for r in docs})
        result.append(disposition(item,'attachment','read','original_bound_to_current_placement',slot=slot,readingIds=ids))
    captions = [r for r in docs if r['caption']==item['caption']]
    if item['status']!='captured':
        result.append(disposition(item,'photoCaption','coverage_hold','gallery_caption_binding_unverified',slot=slot))
    elif captions:
        result.append(disposition(item,'photoCaption','read','exact_current_documentary_caption',slot=slot,
                                  readingIds=sorted({r['id'] for r in captions})))
    elif not item['caption'].strip():
        result.append(disposition(item,'photoCaption','ignore','publisher_caption_blank',slot=slot))
    else:
        for line,value in enumerate(item['caption'].splitlines()[:MAX_PLACEMENTS],1):
            bound = [v for v in views if v['quote']==value]
            subjects = {digest(v['subject']):v['subject'] for v in bound}
            result.append(disposition(item,'photoCaption',
                'ignore' if not value.strip() else 'read' if len(subjects)==1 else 'coverage_hold',
                'publisher_caption_line_blank' if not value.strip() else 'exact_current_caption_line' if len(subjects)==1
                else 'caption_line_not_bound_to_unique_current_reading',slot=slot,line=line,
                subject=next(iter(subjects.values())) if len(subjects)==1 else None,
                readingIds=sorted({v['id'] for v in bound if v['id']})))
        if len(item['caption'].splitlines())>MAX_PLACEMENTS:
            result.append(disposition(item,'photoCaption','coverage_hold','caption_line_accounting_limit',slot=slot))
    if item['status']=='captured' and item['caption'].strip():
        entries = located_caption_rows(item['caption'])
        for printed in entries[:MAX_PLACEMENTS]:
            valid = [v for v in views if v['quote']==printed['quote']]
            for field in ('captionName','photoMembership',*((LINE_FIELD,) if anchor else ())):
                available = valid if field!=LINE_FIELD else [v for v in valid if v['trace']=='verified' and v['id']]
                result.append(disposition(item,field,'read' if available else 'coverage_hold',
                    ('numbered_caption_reading_present' if available else 'numbered_caption_binding_not_recorded')
                    if field!=LINE_FIELD else ('source_trace_available_for_independent_sampling' if available
                                               else 'numbered_photo_path_requires_independent_read'),
                    slot=slot,line=printed['line'],printedLabel=printed['label'],
                    subject={'number':printed['label']},readingIds=sorted({v['id'] for v in valid if v['id']})))
        if not entries:
            # Even scene-only captions can yield a documented unassigned result.
            # Ambiguous numbered rows never enter the documentary classifier.
            from .web_sector_reading import caption_rows
            if not any(caption_rows(item['caption'])):
                result.append(disposition(item,'documentaryAttribution','read' if docs else 'coverage_hold',
                    'documentary_caption_has_current_binding' if docs else 'documentary_caption_not_attributed',
                    slot=slot,readingIds=sorted({r['id'] for r in docs})))
    native_caption_numbers = [printed['label'] for printed in located_caption_rows(item['caption'] or '')]
    if anchor and (available:=index['visual_questions'].get(anchor)):
        scoped,limited=historical.scopes(available,[n for n in native_caption_numbers if historical.number(n)])
        for label,field,visual_scope in scoped:
            result.append(disposition(item,field,'parked','historical_numbered_source_reading_unverified',
                slot=slot,subject={'number':label},visualScope=visual_scope))
        if limited:
            result.append(disposition(item,'sourceCoverage','coverage_hold','historical_numbered_question_limit',slot=slot))
    if item.get('title'):
        result.append(disposition(item,'galleryTitle','coverage_hold','published_gallery_title_not_independently_bound',slot=slot))
    elif item.get('title')=='':
        result.append(disposition(item,'galleryTitle','ignore','publisher_gallery_title_blank',slot=slot))
    def order(row):
        return digest(row)
    for r in sorted(views,key=order)[:MAX_PLACEMENTS]:
        location = {key:r[key] for key in ('slot','panelId','box','subject')}
        field = 'panel' if r['panelId'] else 'appearance'
        result.append(disposition(item,field,'read' if r['trace']=='verified' and r['id'] else 'parked',
             'current_source_trace_recorded' if r['trace']=='verified' and r['id'] else 'appearance_trace_not_verified',
             **location,printedLabel=r['number'],readingIds=[r['id']] if r['id'] else []))
    for r in sorted(holds,key=order)[:MAX_PLACEMENTS]:
        result.append(disposition(item,r['field'],'parked',r['code'],slot=slot,panelId=r['panelId'],
                                  box=r['box'],printedLabel=r['printedLabel']))
    count = max(0,len(views)-MAX_PLACEMENTS)+max(0,len(holds)-MAX_PLACEMENTS)
    if count:
        result.append(disposition(item,'sourceCoverage','coverage_hold','placement_accounting_limit',details={'omitted':count}))
    return list({r['key']:r for r in result}.values())


def pdf_regions(regions):
    for raw in regions:
        if not isinstance(raw,dict):
            continue
        coords = [raw.get(k) for k in ('x','y','width','height')]
        if len(coords)!=4 or any(type(v) not in (int,float) or not 0<=v<=1 for v in coords):
            continue
        x,y,w,h = coords
        if w and h and x+w<=1.00001 and y+h<=1.00001:
            yield [x,y,min(1,x+w),min(1,y+h)]


def nearby(a,b):
    return len(a)==len(b)==4 and max(abs(x-y) for x,y in zip(a,b))<=0.00002


@lru_cache(maxsize=32)
def native_lines(ref):
    return native_pdf_lines(read_blob(ref,MAX_TEXT))


def pdf(item,index):
    locator = item['locator']
    ref,page = locator['expectedTextSha256'],locator['page']
    meta = item['_capture']
    result = []
    if not sha(ref) or ref!=meta['blob'] or ref!=meta['captured_sha']:
        result.append(disposition(item,'pageLiteral','coverage_hold','pdf_page_text_digest_unverified'))
    else:
        try:
            lines,truncated = native_lines(ref)
        except (HTTPException,UnicodeDecodeError):
            result.append(disposition(item,'pageLiteral','coverage_hold','pdf_page_text_unavailable_or_unverified'))
        else:
            counts = Counter(raw.strip() for _,raw,_ in lines if raw.strip())
            facts = index['quotes'].get((locator['pageId'],ref),{})
            if not lines:
                result.append(disposition(item,'pageLiteral','ignore','pdf_captured_native_text_empty'))
            for line,raw,span in lines:
                text=raw.strip()
                matched = sorted(facts.get(text,())) if counts[text]==1 else []
                result.append(disposition(item,'pageLiteral','read' if matched else 'coverage_hold' if text else 'ignore',
                    'unique_pdf_native_line_cited_in_current_fact' if matched else
                    'pdf_native_line_not_bound_to_current_reading' if text else 'pdf_native_text_line_blank',
                    line=line,byteSpan=span,readingIds=matched))
            if not truncated:
                readings=list(pdf_fields(lines))
                paragraph_counts=Counter(' '.join(r['quote'].split()) for r in readings
                                         if r['field']=='pdfDescription' and r['quote'])
                for reading in readings:
                    field,quote=reading['field'],reading['quote']
                    accepted={'pdfGrade':'grade','pdfName':'name','pdfDescription':'description'}.get(field)
                    value=reading['value']
                    count=counts[quote]
                    if field=='pdfDescription' and quote:
                        value=quote=' '.join(quote.split())
                        count=paragraph_counts[quote]
                    matched=sorted(index['pdf_fields'].get((locator['pageId'],ref,quote,accepted,value),())) if count==1 else []
                    loc={key:reading[key] for key in ('entryLine','line','endLine','byteSpan','subject','omission') if reading[key] is not None}
                    review = {'reviewLiteral':{'value':reading['value'],'quote':reading['quote']}} if (
                        accepted and count==1 and not reading.get('limited') and not reading.get('uncertain')
                        and not reading.get('projectMarker') and (field!='pdfDescription' or reading.get('whole'))) else {}
                    result.append(disposition(item,field,'read' if matched else 'coverage_hold',
                        'scoped_pdf_entry_reading_retained' if matched else
                        'native_pdf_paragraph_exceeds_proposal_limit' if reading.get('limited') else 'native_pdf_entry_reading_unchecked',
                        **loc,**review,readingIds=matched,details={'meaning':'printed_grade_uncertain'} if reading.get('uncertain') else
                        {'meaning':'printed_project_marker'} if reading.get('projectMarker') else {}))
            if truncated:
                result.append(disposition(item,'pageLiteral','coverage_hold','pdf_native_line_accounting_limit'))
    regions = meta['regions']
    if not isinstance(regions,list):
        result.append(disposition(item,'panel','coverage_hold','pdf_image_object_inventory_not_retained'))
        return result
    verified = [r for r in index['panels'].get(page,()) if r['state']=='verified']
    boxes = list(pdf_regions(regions[:MAX_PLACEMENTS]))
    for box in boxes:
        hits = [r for r in verified if nearby(box,r['input']['frame'])]
        identities = {(r['input']['panel'],r['input']['originalSha256']) for r in hits}
        supported = len(identities)==1
        result.append(disposition(item,'panel','read' if supported else 'coverage_hold',
            'embedded_pdf_object_bound_to_current_panel_trace' if supported else 'embedded_pdf_object_not_bound_to_one_panel',
            box=box,panelId=str(next(iter(identities))[0]) if supported else None,
            readingIds=sorted({str(r['id']) for r in hits}) if supported else []))
    if len(regions)>MAX_PLACEMENTS or len(boxes)<min(len(regions),MAX_PLACEMENTS):
        result.append(disposition(item,'panel','coverage_hold','pdf_image_object_accounting_limit_or_invalid_frame',
                                  details={'reported':len(regions),'accounted':len(boxes)}))
    return result


def current_inputs(db,edition,inventory,found):
    data = db.execute("SELECT input FROM units WHERE id=%s AND version_id=%s AND kind='source_entry_inventory'",
                      (inventory,edition['id'])).fetchone()['input']
    data = data if isinstance(data,dict) else {}
    entries = data.get('entries',[])
    pdf_input = edition['media_type']=='application/pdf'
    urls = sorted({item['locator']['sourceUrl'] for item,_ in found if item['locator'].get('sourceUrl')})
    facts = db.execute("""SELECT f.field,f.value,r.id,r.payload->>'sourceSubjectId' AS subject,
           coalesce(r.payload->>'subjectKind',f.subject_kind) AS kind,
           CASE WHEN pitch_binding.source_subject_id::text=r.payload->>'sourceSubjectId'
                THEN pitch_parent.source_subject_id::text END AS parent,
           f.citation->>'pageId' AS page_id,f.citation->>'sourceText' AS quote,
           f.citation#>'{locator,sourceBlock}' AS block,f.citation#>>'{locator,sourceColumn}' AS source_column,
           f.citation#>'{locator,publisherRecord}' AS publisher,
           f.citation#>>'{locator,sourceSha256}' AS text_sha,f.citation#>'{locator,documentaryPhoto}' AS photo
       FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.fact_id=f.id
       LEFT JOIN entities pitch ON pitch.key=f.subject_key AND pitch.version_id=f.version_id AND pitch.kind='pitch'
       LEFT JOIN source_entity_bindings pitch_binding ON pitch_binding.entity_key=pitch.key
       LEFT JOIN entities route ON route.key=pitch.parent_key AND route.version_id=f.version_id AND route.kind='route'
       LEFT JOIN source_entity_bindings pitch_parent ON pitch_parent.entity_key=route.key
       WHERE f.version_id=%s AND f.ready AND NOT f.removed AND NOT f.superseded AND NOT f.uncertain
         AND r.sha256=f.fact_sha256 AND r.payload->>'sourceVersionId'=%s AND r.payload->>'operation'='upsert'
         AND r.payload->'value'=f.value AND r.payload->'citation'=f.citation
         AND (%s OR f.citation#>>'{locator,sourceBlock,sourceUrl}'=ANY(%s::text[])
              OR (f.field='source_documentary_photo' AND EXISTS (SELECT 1 FROM
                  jsonb_array_elements(coalesce(f.citation#>'{locator,documentaryPhoto,placements}','[]')) placement
                  WHERE placement#>>'{citation,sourceUrl}'=ANY(%s::text[]))))
       ORDER BY r.id LIMIT %s""",(edition['id'],str(edition['id']),pdf_input,urls,urls,MAX_FACTS+1)).fetchall()
    limit = len(facts)>MAX_FACTS
    index = {name:defaultdict(dict if name=='quotes' else list)
             for name in ('rows','blocks','documentary','quotes','panels','pdf_fields','native_facts','native_entries','publisher_rows')}
    table_rows=[item for item,_ in found if item['kind']=='tableRow']
    index['entries']=entries
    if pdf_input:
        index['pdf_name_inventory'] = data
    index['review_galleries']=guide_review_source.index(found)
    index['native_rows']=Counter(native_key(item['locator']) for item in table_rows)
    index['classification_rows']=Counter((item['locator']['sourceUrl'],publisher_id(proof['publisherRecord']))
                                         for item in table_rows if (proof:=item.get('_publisherClassifications')))
    index['information_rows']=Counter((item['locator']['sourceUrl'],publisher_id(proof['publisherRecord']))
                                      for item in table_rows if (proof:=item.get('_publisherInformation')))
    for item in table_rows:
        if (group:=item.get('publisherLanguageGroup')) and (identity:=publisher_id(item.get('publisherRecord'))):
            index['publisher_rows'][group,identity].append(item)
    index['views'],index['keys'],index['visual_questions'] = source_placements(entries,data)
    for row in entries:
        if key := block_key(row.get('source')):
            index['rows'][key].append(row)
        if native:=native_key(row.get('source')):
            index['native_entries'][native].append(row)
    for f in facts[:MAX_FACTS]:
        identity = str(f['id'])
        if key := block_key(f['block']):
            reading={'id':identity,'field':f['field'],'value':f['value'],'column':f['source_column'],
                     'subject':f['subject'],'publisher':f.get('publisher'),'kind':f.get('kind'),'parent':f.get('parent')}
            index['blocks'][key].append(reading)
            if native:=native_key(f['block']):
                index['native_facts'][native].append(reading)
        if proof := f['photo']:
            for placement in proof.get('placements',[]):
                if key := view_key(placement.get('citation'),proof.get('slot'),proof.get('originalSha256')):
                    index['documentary'][key].append({'id':identity,'caption':placement.get('caption')})
        if pdf_input and sha(f['text_sha']) and (quote := f['quote']):
            index['quotes'][f['page_id'],f['text_sha']].setdefault(quote,set()).add(identity)
            if isinstance(f['value'],str):
                key=f['page_id'],f['text_sha'],quote,f['field'],f['value']
                index['pdf_fields'][key].append(identity)
    traces = {v['traceRequirementId']:v for row in entries for v in row.get('appearances',[])
              if v.get('traceRequirementId') and v.get('trace')=='verified'} if pdf_input else {}
    if traces:
        for r in db.execute("""SELECT id,input,state,receipt FROM climb_requirements
                   WHERE version_id=%s AND kind='source_appearance_trace' AND id=ANY(%s::uuid[]) ORDER BY id""",
                            (edition['id'],list(traces))).fetchall():
            source=r['input']
            view=traces[str(r['id'])]
            frame,receipt=source.get('frame'),r['receipt'] or {}
            if (isinstance(frame,list) and len(frame)==4 and all(type(v) in (float,int) and 0<=v<=1 for v in frame)
                    and (source.get('page'),source.get('panel'),source.get('originalSha256'))==
                        (view.get('page'),view.get('slot'),view.get('originalSha256')) and sha(view.get('originalSha256'))
                    and receipt.get('originalSha256')==source['originalSha256']
                    and sha(receipt.get('geometrySha256')) and receipt['geometrySha256']==source.get('geometrySha256')):
                index['panels'][source['page']].append(r)
    basis = digest([str(inventory),[(str(f['id']),f.get('parent')) for f in facts],
                    [(str(r['id']),r['state']) for rs in index['panels'].values() for r in rs]])
    return index,basis,limit


def account(item,index,limited):
    renderer = {'tableRow':table,'gallery':gallery,'pdfPage':pdf}.get(item['kind'])
    out = {k:v for k,v in item.items() if k not in ('_capture','_publisherClassifications','_publisherInformation')}
    if limited:
        return out | {'accounting':[
            disposition(item,'sourceCoverage','coverage_hold','current_reading_index_limit')]}
    result = renderer(item,index) if renderer else [
        disposition(item,'attachment' if item['kind']=='uncataloguedImage' else 'sourceCoverage','coverage_hold',
                    item['status'] if item['status']!='captured' else 'section_capture_has_no_exact_reading')]
    out['accounting'] = result
    if item['kind']=='gallery' and 'review_galleries' in index and (
            proof:=guide_review_source.documentary(item,index['review_galleries'])):
        out['reviewSource'] = proof
    if item['kind']=='tableRow' and (witness:=review_row(item,index)):
        out['reviewRow'] = witness
    if item['kind']=='tableRow' and (witness:=review_classifications(item,index)):
        out['reviewClassifications'] = witness
    if item['kind']=='tableRow' and (witness:=review_information(item,index,result)):
        out['reviewPublisherInformation'] = witness
    return out
