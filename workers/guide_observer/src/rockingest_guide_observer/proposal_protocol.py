"""Small fixed proposal contract shared by the read-only observer and broker."""
from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID
from . import historical_protocol, line_protocol, pdf_name_vision, physical_rock, website_assessment

CONTRACT = 'rockingest.guide-proposal.v1'
BROKER_PATH = '/guide-proposals/v1/propose'
BUDGET_REASON = 'proposal_provider_attempt_budget'
ROUTE_WAIT_REASON = 'proposal_routes_temporarily_throttled'
DEFERRED = 'proposal_deferred'
UNCONFIRMED = 'proposal_native_attempt_unconfirmed'
MAX_REFERENCES = 6
MAX_TEXT = 18_000
MAX_IMAGES = 2
MAX_IMAGE_BYTES = 1024**2
SHA = re.compile(r'[0-9a-f]{64}\Z')
URL = re.compile(r'(?:https?://|ftp://|file:|www\.)\S+',re.I)
COMMAND = re.compile(r'(?:\b(?:curl|wget|ssh|sudo|bash|sh|powershell|python3?|node|rm|chmod|docker|kubectl|cat)\s+(?:[-/~$]|\S+\.(?:sh|py|js))|\$\(|`)',re.I)
FIELD_LABELS = {'name':('Route Name','Name'),'grade':('Grade',),'type':('Type',),'style':('Style',),
                'printedNumber':('#',),'place':('Sub Sector',),'equipment':('Bolt Conditions','Rebolted'),
                'firstAscentCredit':('Opened by',),'firstAscentDate':('Date',),'rockType':('Rock Type',),
                'quality':('Quality',)}
VISUAL = frozenset(('appearance','physicalRock','attachment','panel','printedKey','panelHeading',*historical_protocol.FIELDS))
PDF_FIELDS = frozenset(('pdfName','pdfGrade','pdfDescription','pdfSourceOmission'))
SEMANTIC = frozenset(('captionName','photoMembership','documentaryAttribution','panelHeading','printedKey',
                      'pdfName','pdfGrade','pdfDescription','pdfSourceOmission',*historical_protocol.FIELDS))
FIELDS = frozenset((*FIELD_LABELS,*VISUAL,*SEMANTIC,'photoCaption','galleryTitle','sourceCoverage','pageLiteral',
                    line_protocol.FIELD,pdf_name_vision.FIELD,*website_assessment.FIELDS))
LOCATION = frozenset(('captureItemKey','accountingKey','column','label','line','byteSpan','box','printedLabel','language',
                       'entryLine','endLine','omission','companionItemKeys','companionTruncated','originalSha256'))
TASKS = {
         'captionName':'Transcribe only the climb name in the exact numbered caption row. Quote that complete row, or abstain if none is printed.',
         'photoMembership':'For the specified number and photo, use listed_only for a caption listing alone, wait for a visible matching numeral or attributable path before proposing visible, or abstain. Cite the numbered caption row. Cite a separate image box if you claim visible.',
         'documentaryAttribution':'Does this photo caption identify a specific climb? Propose its exact name only when both the authored action caption and a unique named catalogue row support it. Use unassigned or abstain for scene-only, credit-only, ambiguous or alias wording. Cite the caption and catalogue separately. An attachment alone cannot establish identity.',
         'legendRowForNumber':'Find the requested number in the photographed legend and transcribe that complete printed row. Cite a box around the row in the supplied original. If the number cannot be located uniquely or matches only a catalogue number, abstain.',
         'panelHeadingForNumber':'Find the requested number and the printed heading of its corresponding photo panel. Transcribe just that heading and cite its image box. If the number cannot be mapped confidently to one headed panel, abstain. Do not assign a physical rock or a route line.',
         'panelHeading':'Transcribe the actual printed heading in the specified historical panel, using an image box. Do not infer the climbing surface or assign individual routes.',
         'pdfName':'Read only the printed name for the numbered or lettered entry in the exact native PDF line. Quote that complete line.',
         'pdfGrade':'Transcribe the grade for this exact PDF entry, preserving literal uncertainty or project notation. Quote the full source line.',
         'pdfDescription':'Read the literal description for this entry. Quote the full displayed paragraph including any wrapped lines.',
         'pdfSourceOmission':'If the indicated printed field is missing from this entry, use name_not_stated_in_entry or description_not_stated_in_entry as applicable and cite the entry header. Otherwise abstain. Never infer a book-wide or physical omission.',
         'equipment':'Read the printed equipment cell literally. Unknown is evidence of uncertainty about condition, and does not attest equipment.',
         'pageLiteral':'Read the exact full printed line at the selected page and line. Do not interpret it as a route.',
         'attachment':'Describe what is actually visible in the selected original photo, including whether it carries a topo or key. Caption text alone is insufficient.',
         'panel':'Inspect the selected photo panel. Report only observed marks and scope, and leave the drawing pending.',
         'physicalRock':'Compare the exact numbered route and its photographed rock surface. Describe a face, crossing, '
                        'or uncertainty as an observation. Cite supporting text and the visible surface. Do not assign a '
                        'physical parent, suggest an owner record or infer a geographic position.',
         'printedKey':'Read the selected printed key row from the attached original. A number or OCR hypothesis alone cannot establish the route.',
         'appearance':'Describe the actually visible markings of this view, with any uncertain parts. Leave the drawing pending.'}
CITE = {'type':'object','additionalProperties':False,'required':['evidenceId','quote','box'],
        'properties':{'evidenceId':{'type':'string'},'quote':{'type':['string','null']},
                      'box':{'type':['array','null'],'items':{'type':'number'}}}}
SCHEMA = {'type':'object','additionalProperties':False,'required':['decision','value','reason','citations'],
          'properties':{'decision':{'type':'string','enum':['propose','partial','abstain']},'value':{'type':['string','null']},
                        'reason':{'type':'string'},'citations':{'type':'array','items':CITE}}}


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def checksum(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def identifier(value):
    return str(UUID(value))


def text(value,max_length):
    if not isinstance(value,str) or len(value)>max_length:
        raise ValueError('proposal_text_invalid')
    try:
        value.encode()
    except UnicodeEncodeError as error:
        raise ValueError('proposal_text_invalid') from error
    return value


def protected(value):
    return URL.search(value) or COMMAND.search(value)


def sanitized(value):
    return '\n'.join('[source command-like text omitted]' if COMMAND.search(line) else URL.sub('[source link]',line)
                     for line in value.split('\n'))


def normalized(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split())


def slot(value):
    return type(value) is int and 0<value<=10000


def retry_of(value):
    if 'retryOf' not in value:
        return None
    attempt = value['retryOf']
    if not isinstance(attempt,str) or identifier(attempt)!=attempt:
        raise ValueError('proposal_retry_identity_invalid')
    return attempt


def request(value):
    if (not isinstance(value,dict) or not {'contract','case','evidence'}<=value.keys() or
            not value.keys()<={'contract','case','evidence','retryOf','physicalUpgradeOf'} or value['contract']!=CONTRACT):
        raise ValueError('proposal_request_invalid')
    retry_of(value)
    item = value['case']
    required = {'sourceId','editionId','editionSha256','inventoryId','section','place','number','name','page',
                'slot','panelId','kind','field','holdCode','targetKey'}
    if not isinstance(item,dict) or set(item)-required not in (set(),{'sourceLocation'}) or not required<=item.keys():
        raise ValueError('proposal_case_invalid')
    loc = item.get('sourceLocation',{})
    pdf_vision = item['field']==pdf_name_vision.FIELD
    location_fields = LOCATION | {'pageId','cellBox'} if pdf_vision else LOCATION
    if not isinstance(loc,dict) or not loc.keys()<=location_fields:
        raise ValueError('proposal_locator_invalid')
    if any(key in loc for key in ('captureItemKey','accountingKey')) and not all(
            checksum(loc.get(key)) for key in ('captureItemKey','accountingKey')):
        raise ValueError('proposal_capture_locator_invalid')
    companions = loc.get('companionItemKeys',[])
    if (not isinstance(companions,list) or len(companions)>4 or not all(checksum(i) for i in companions) or
            len(set(companions))!=len(companions) or loc.get('captureItemKey') in companions or
            'companionTruncated' in loc and type(loc['companionTruncated']) is not bool):
        raise ValueError('proposal_capture_locator_invalid')
    for key in ('column','line','entryLine','endLine'):
        if key in loc and not slot(loc[key]):
            raise ValueError('proposal_locator_invalid')
    for key in ('label','printedLabel','language','omission'):
        if key in loc and loc[key] is not None:
            text(loc[key],240)
    for key,length in (('box',4),('byteSpan',2)):
        if key in loc and loc[key] is not None and (not isinstance(loc[key],list) or len(loc[key])!=length or
                any(type(v) not in (int,float) or not 0<=v<=100_000 for v in loc[key])):
            raise ValueError('proposal_locator_invalid')
    for key in ('sourceId','editionId','inventoryId'):
        if identifier(item[key])!=item[key]:
            raise ValueError('proposal_scope_invalid')
    if not checksum(item['editionSha256']) or not checksum(item['targetKey']) or item['field'] not in FIELDS:
        raise ValueError('proposal_scope_invalid')
    if item['kind'] not in ('held','sample'):
        raise ValueError('proposal_kind_invalid')
    for key in ('section','place','number','name','panelId','holdCode'):
        value_at = item[key]
        if value_at is not None:
            text(value_at,2048 if key=='section' else 240)
    if any(item[key] is not None and not slot(item[key]) for key in ('page','slot')):
        raise ValueError('proposal_placement_invalid')
    if item['field']==line_protocol.FIELD:
        if (not checksum(loc.get('originalSha256')) or not checksum(loc.get('captureItemKey')) or
                not slot(loc.get('line')) or not slot(item['slot']) or
                not isinstance(item['number'],str) or not 0<len(item['number'])<=24 or companions):
            raise ValueError('proposal_line_scope_invalid')
    elif item['field'] in historical_protocol.FIELDS:
        if (not checksum(loc.get('originalSha256')) or not checksum(loc.get('captureItemKey')) or
                not checksum(loc.get('accountingKey')) or not slot(item['slot']) or
                not historical_protocol.number(item['number']) or
                historical_protocol.number(item['number'])!=item['number'] or companions or
                not loc.keys()<={'originalSha256','captureItemKey','accountingKey','language'}):
            raise ValueError('proposal_numbered_visual_scope_invalid')
    elif pdf_vision:
        if (set(loc)!={'captureItemKey','accountingKey','pageId','originalSha256','box','cellBox'} or
                not isinstance(loc['pageId'],str) or identifier(loc['pageId'])!=loc['pageId'] or
                not checksum(loc['originalSha256']) or not pdf_name_vision.box(loc['box']) or
                not pdf_name_vision.box(loc['cellBox']) or not pdf_name_vision.inside(loc['box'],loc['cellBox']) or
                not slot(item['page']) or item['slot'] is not None or any(item[k] is not None for k in ('place','name','panelId')) or
                not isinstance(item['number'],str) or not re.fullmatch(r"[A-Z]'?",item['number']) or not item['section'] or
                item['holdCode'] not in pdf_name_vision.AUDIT_REASONS or item['kind']!='sample' or 'retryOf' in value):
            raise ValueError('proposal_pdf_name_vision_scope_invalid')
    elif 'originalSha256' in loc:
        raise ValueError('proposal_locator_invalid')
    refs = value['evidence']
    website = item['field'] in website_assessment.FIELDS
    limit = website_assessment.MAX_REFS if website else MAX_REFERENCES
    if not isinstance(refs,list) or not 1<=len(refs)<=limit:
        raise ValueError('proposal_evidence_limit')
    seen = set()
    for ref in refs:
        if (not isinstance(ref,dict) or set(ref)!={'itemKey','evidenceId','snapshot','capability'} or
                not all(checksum(ref[key]) for key in ('itemKey','evidenceId','snapshot')) or
                not re.fullmatch(r'[A-Za-z0-9_-]+\.[a-f0-9]{64}',text(ref['capability'],7000)) or
                ref['evidenceId'] in seen):
            raise ValueError('proposal_evidence_invalid')
        seen.add(ref['evidenceId'])
    paired_scope = item['field']==line_protocol.FIELD or item['field'] in historical_protocol.FIELDS
    if paired_scope and (len(refs)!=2 or {ref['itemKey'] for ref in refs}!={loc['captureItemKey']}
                         or len({ref['snapshot'] for ref in refs})!=1):
        raise ValueError('proposal_line_scope_invalid' if item['field']==line_protocol.FIELD else
                         'proposal_numbered_visual_scope_invalid')
    if website and (set(loc)!={'captureItemKey','accountingKey'} or
                    {ref['itemKey'] for ref in refs}!={loc['captureItemKey']} or
                    len({ref['snapshot'] for ref in refs})!=1 or 'retryOf' in value):
        raise ValueError('proposal_website_assessment_scope_invalid')
    if pdf_vision and (len(refs) not in (3,4) or {ref['itemKey'] for ref in refs}!={loc['captureItemKey']} or
                       len({ref['snapshot'] for ref in refs})!=1):
        raise ValueError('proposal_pdf_name_vision_scope_invalid')
    if 'physicalUpgradeOf' in value and (
            item['field']!=physical_rock.FIELD or identifier(value['physicalUpgradeOf'])!=value['physicalUpgradeOf']):
        raise ValueError('proposal_physical_upgrade_identity_invalid')
    return item,refs


def proposal_key(item, refs, *, legacy_historical=False, legacy_physical=False):
    if item['field']==pdf_name_vision.FIELD:
        loc = item['sourceLocation']
        return digest([CONTRACT,pdf_name_vision.STRATEGY,*[item[k] for k in ('sourceId','editionId','editionSha256','section','page')],
                       *[loc[k] for k in ('pageId','captureItemKey','originalSha256','box','cellBox')]])
    stable = {key:value for key,value in item.items() if key!='inventoryId'}
    if item['field'] in website_assessment.FIELDS:
        stable.pop('kind')
        stable.pop('holdCode')
    identity = [CONTRACT,stable,sorted((ref['itemKey'],ref['evidenceId']) for ref in refs)]
    if item['field'] in website_assessment.FIELDS:
        identity.append(website_assessment.CONTRACT)
    if item['field']==physical_rock.FIELD and not legacy_physical:
        identity.append(physical_rock.STRATEGY)
    if not legacy_historical and item['field'] in historical_protocol.FIELDS:
        from . import historical_native
        identity.append(historical_native.CONTRACT)
    return digest(identity)


def budget_reset(now):
    return now-now%86400+86400


def legacy_budget_refusal(receipt):
    failures = receipt.get('routeFailures')
    return (receipt.get('status')=='provider_unavailable' and receipt.get('provider') is None
            and receipt.get('output') is None and receipt.get('attempts')==[]
            and isinstance(failures,list) and bool(failures)
            and all(isinstance(f,dict) and f.get('reason')==BUDGET_REASON for f in failures))


def successful_canary(call):
    return (isinstance(call,dict) and call.get('kind') in (
            'canary','line_canary','historical_canary','website_assessment_canary','website_physical_sheet_canary')
            and bool(call.get('attemptId')) and checksum(call.get('nativeResponseSha256'))
            and call.get('visionAndStructured') is True and not call.get('outcome'))


def deferred_until(receipt,now):
    deadline = receipt.get('nextEligibleAt')
    attempts = receipt.get('attempts')
    reason = receipt.get('reason')
    if (receipt.get('status')==DEFERRED and reason in (BUDGET_REASON,ROUTE_WAIT_REASON)
            and receipt.get('provider') is None and receipt.get('output') is None
            and isinstance(attempts,list) and all(successful_canary(call) for call in attempts)
            and type(deadline) is int and now-30<=deadline<=now+90000
            and (reason!=BUDGET_REASON or deadline%86400==0)):
        return deadline


def parsed(value):
    if (not isinstance(value,dict) or set(value)!=set(SCHEMA['required']) or
            value['decision'] not in ('propose','partial','abstain') or
            not isinstance(value['citations'],list) or len(value['citations'])>MAX_REFERENCES):
        raise ValueError('proposal_response_invalid')
    proposed = value['value']
    if proposed is not None and (not text(proposed,1500).strip() or protected(proposed)):
        raise ValueError('proposal_value_invalid')
    if value['decision']=='propose' and (not proposed or not value['citations']):
        raise ValueError('proposal_value_missing')
    if value['decision']=='abstain' and proposed is not None:
        raise ValueError('proposal_abstention_has_value')
    text(value['reason'],1200)
    seen = set()
    for citation in value['citations']:
        if not isinstance(citation,dict) or set(citation)!=set(CITE['required']) or not checksum(citation['evidenceId']):
            raise ValueError('proposal_citation_invalid')
        if citation['evidenceId'] in seen:
            raise ValueError('proposal_citation_repeated')
        seen.add(citation['evidenceId'])
        quote,box = citation['quote'],citation['box']
        if quote is not None and (not text(quote,1500).strip() or protected(quote)):
            raise ValueError('proposal_citation_quote_invalid')
        if box is not None and (not isinstance(box,list) or len(box)!=4 or
                any(type(v) not in (int,float) or not 0<=v<=1 for v in box) or not(box[0]<box[2] and box[1]<box[3])):
            raise ValueError('proposal_citation_box_invalid')
        if (quote is None)==(box is None):
            raise ValueError('proposal_citation_needs_exactly_one_location')
    return value


def representation(raw,mime):
    if mime=='application/json':
        parsed = json.loads(raw)
        kind = parsed.get('kind')
        if kind==historical_protocol.KIND:
            return kind,[],{'visualScope':parsed}
        if kind=='tableRow':
            units = [(f'column:{cell["column"]}',cell['label'] or '',cell['text'])
                     for cell in parsed.get('cells',[]) if cell['status']=='captured']
        elif kind=='gallery':
            units = [(key,key,parsed.get(key)) for key in ('title','caption')]
        else:
            units = [('text','text',parsed.get('text'))]
        parts = [{'key':key,'label':label,'text':source} for key,label,source in units if isinstance(source,str) and len(source)<=MAX_TEXT]
        attributes = {key:parsed.get(key) for key in ('place','number','name','slot','row','slug','binding')}
        attributes['language'] = (parsed.get('locator') or {}).get('language')
        return kind or 'capturedDom',parts,attributes
    if mime=='text/plain':
        return 'pdfText',[{'key':'text','label':'page text','text':raw.decode('utf-8')}],{}
    if mime in ('image/png','image/jpeg','image/webp'):
        return 'image',[],{}
    raise ValueError('proposal_evidence_format_invalid')


def pdf_literal_part(raw,location):
    offset = 0
    for number,line in enumerate(raw.decode('utf-8').splitlines(keepends=True),1):
        content = line.rstrip('\r\n')
        end = offset+len(content.encode())
        if number==location.get('line'):
            if [offset,end]!=location.get('byteSpan'):
                return []
            value = content.strip()
            start = offset+len(content[:len(content)-len(content.lstrip())].encode())
            return [{'key':f'line:{number}','label':'native page line','text':value,'pageByteOffset':start}] if value else []
        offset += len(line.encode())
    return []


def prompt_context(case,extracted):
    selected,remaining = [],MAX_TEXT
    for item in extracted:
        parts = []
        for paragraph in item['parts']:
            content = sanitized(paragraph['text'])
            remaining -= len(content)
            if remaining<0:
                raise ValueError('proposal_evidence_text_limit')
            parts.append({'key':paragraph['key'],'text':content,'label':sanitized(paragraph['label'])})
        selected.append({'evidenceId':item['evidenceId'],'kind':item['kind'],'parts':parts,
                         **({'attachment':item['attachment']} if item.get('attachment') else {})})
    context = {key:sanitized(value) if isinstance(value,str) else value for key,value in case.items() if key in
               ('place','number','name','page','slot','panelId','kind','field','holdCode')}
    hidden = {'name':('name',),'photoCaption':('name',),'printedNumber':('number',),'physicalRock':('place',),
              'place':('place',),'printedKey':('number','name'),'attachment':('name',),'panel':('name',),
              'captionName':('name',),'photoMembership':('name',),'documentaryAttribution':('name','place','number'),
              'panelHeading':('name','place','number'),'pdfName':('name',),'pdfDescription':('name',),
              'pdfSourceOmission':('name',),line_protocol.FIELD:('name',),
              **{field:('name','place','panelId','holdCode') for field in historical_protocol.FIELDS}}
    for key in hidden.get(case['field'],()):
        context.pop(key,None)
    location = {key:sanitized(value) if isinstance(value,str) else value
                for key,value in case.get('sourceLocation',{}).items() if key in ('column','label','line','box','language','entryLine','endLine','omission')}
    return {'subject':context,'sourceLocation':location,'task':TASKS.get(case['field'],
            'Read only the requested field and quote its literal source when it is present.'),'evidence':selected}


def subject_match(case,evidence):
    attributes = evidence['attributes']
    if case['field']=='documentaryAttribution':
        return 'matched' if attributes.get('documentaryWitness') else 'unverified'
    name,place,number = (case.get(key) for key in ('name','place','number'))
    if evidence['kind']=='tableRow':
        for key,want in (('place',place),('number',number),('name',None if case['field']=='name' else name)):
            if want and attributes.get(key) and normalized(want)!=normalized(attributes[key]):
                return 'conflicting'
        identified = number and attributes.get('number') and ((name and attributes.get('name')) or (place and attributes.get('place')))
        return 'matched' if identified else 'unverified'
    if evidence['kind']=='gallery':
        if case.get('slot') and attributes.get('slot')!=case['slot']:
            return 'conflicting'
        caption = next((p['text'] for p in evidence['parts'] if p['key']=='caption'),'')
        if not number or not name:
            return 'unverified'
        pattern = r'^\s*'+re.escape(number)+r'(?:[\s.)\-–:]+)'+re.escape(name)+r'(?:$|[\s,;:])'
        return 'matched' if any(re.match(pattern,line,re.I) for line in caption.splitlines()) else 'unverified'
    return 'unverified'


def check(case,output,extracted):
    output = parsed(output)
    fields = FIELD_LABELS.get(case['field'],())
    location = case.get('sourceLocation',{})
    exact_item,column = (location.get(key) for key in ('captureItemKey','column'))
    semantic = case['field'] in SEMANTIC
    numbered_visual = case['field'] in historical_protocol.FIELDS
    visual_binding = historical_protocol.bind(case,extracted) if numbered_visual else None
    def field_part(part):
        return part['label'] in fields and (not column or part['key']==f'column:{column}')
    refs = {item['evidenceId']:item for item in extracted}
    findings, groundings = [], []
    for cite in output['citations']:
        observed = refs.get(cite['evidenceId'])
        if not observed:
            findings.append({'evidenceId':cite['evidenceId'],'check':'citation_not_supplied'})
            continue
        target = subject_match(case,observed)
        origin = {key:observed[key] for key in ('evidenceId','itemKey','readSha256','sourceSha256','representation')}
        if observed.get('readFrame'):
            origin['readFrame'] = observed['readFrame']
        companions = location.get('companionItemKeys',[]) if case['field']=='documentaryAttribution' else ()
        if exact_item and observed['itemKey']!=exact_item and observed['itemKey'] not in companions:
            findings.append({**origin,'check':'wrong_capture_placement'})
            continue
        if numbered_visual:
            if not visual_binding or cite['evidenceId']!=visual_binding['frameEvidenceId'] or not cite['box']:
                findings.append({**origin,'check':'numbered_visual_requires_bound_original_box'})
            elif visual_binding['candidateAreas'] and not any(
                    historical_protocol.overlaps(cite['box'],area) for area in visual_binding['candidateAreas']):
                findings.append({**origin,'check':'box_outside_scoped_historical_area'})
            else:
                findings.append({**origin,'check':'box_in_read_frame_only','box':cite['box'],'subject':'number_query_only'})
            continue
        if cite['box'] is not None:
            if observed['kind']!='image' or case['field'] not in (VISUAL|{'photoMembership','documentaryAttribution'}):
                findings.append({**origin,'check':'wrong_evidence_kind'})
            else:
                findings.append({**origin,'check':'box_in_read_frame_only','box':cite['box'],'subject':target})
            continue
        quote = cite['quote']
        # A model may render CRLF as LF when transcribing a native paragraph.
        # Bind the full equivalent text back to the exact raw source bytes.
        if len(observed['parts'])==1:
            native=observed['parts'][0]['text']
            if case['field']=='pdfDescription' and observed['kind']=='pdfText' and (
                    quote.replace('\r\n','\n')==native.replace('\r\n','\n')):
                quote=native
            if case['field'] in ('captionName','photoMembership') and observed['attributes'].get('selectedSemantic') and (
                    [s.strip() for s in quote.splitlines() if s.strip()]==
                    [s.strip() for s in native.splitlines() if s.strip()]):
                quote=native
        parts = [p for p in observed['parts'] if observed['kind']!='tableRow' or not column or p['key']==f'column:{column}']
        matches = [(p,p['text'].find(quote)) for p in parts if p['text'].count(quote)==1]
        if len(matches)!=1:
            wrong_column = (column and observed['kind']=='tableRow' and not matches and
                            any(p['key']!=f'column:{column}' and p['text']==quote for p in observed['parts']))
            findings.append({**origin,'check':'field_binding_mismatch' if wrong_column else 'quote_not_unique_in_reopened_bytes'})
            continue
        part,start = matches[0]
        stop = start+len(quote)
        offset = part.get('pageByteOffset',0)
        finding = {**origin,'part':part['key'],
                   'byteSpan':[offset+len(part['text'][:start].encode()),offset+len(part['text'][:stop].encode())],
                   'quote':quote,'subject':target,'check':'literal_quote_bound'}
        expected = observed['attributes'].get('selectedSemantic')
        if semantic and expected and part['key']==expected['part'] and quote==part['text']:
            field = case['field']
            value = output['value']
            supported = (value==expected.get('value') or field=='photoMembership' and value in ('listed_only','visible')
                         or field=='pdfDescription' and isinstance(value,str)
                         and value.replace('\r\n','\n')==expected.get('value'))
            finding['check'] = 'semantic_literal_bound' if supported else 'field_binding_mismatch'
            if supported:
                finding['subject'] = 'matched'
                if expected.get('printedPlace'):
                    finding['printedPlace']=expected['printedPlace']
                if expected.get('projectMarker'):
                    finding['printedMeaning']='printed_project_marker'
                if field!='photoMembership' or value=='listed_only':
                    groundings.append(finding)
        elif semantic and case['field'] in (PDF_FIELDS|{'captionName','photoMembership'}):
            finding['check'] = 'field_binding_mismatch'
        elif (case['field']=='pageLiteral' and observed['kind']=='pdfText' and exact_item==observed['itemKey'] and
                part['key']==f"line:{location.get('line')}" and output['value']==quote==part['text']):
            finding['check'] = 'literal_page_line_bound'
            groundings.append(finding)
        elif (target=='matched' and observed['kind']=='tableRow' and field_part(part) and
                output['value']==part['text'] and quote==part['text']):
            finding['check'] = 'literal_field_and_subject_bound'
            groundings.append(finding)
        elif target=='matched' and observed['kind']=='tableRow' and fields and output['decision']=='propose':
            finding['check'] = 'field_binding_mismatch'
        findings.append(finding)
    values = {part['text'] for observed in extracted if subject_match(case,observed)=='matched' for part in observed['parts']
              if (not exact_item or observed['itemKey']==exact_item) and
                  observed['kind']=='tableRow' and field_part(part) and part['text']}
    documentary_checks=[]
    if case['field']=='documentaryAttribution':
        caption_groups={}
        catalogue_citations=[]
        for r in extracted:
            witness=r['attributes'].get('documentaryWitness')
            if not witness:
                continue
            hits=[f for f in findings if f['check']=='literal_quote_bound' and
                  (f['evidenceId'],f.get('part'))==(r['evidenceId'],witness['part'])]
            if witness['role']=='caption':
                chosen=[f for f in hits if any(phrase in f['quote'] for phrase in witness['phrases'])]
                caption_groups.setdefault(witness['captionSha256'],[]).extend(chosen)
            else:
                chosen=[f for f in hits if f['quote']==witness['value']==output['value']]
                catalogue_citations.extend(chosen)
            documentary_checks.append({'evidenceId':r['evidenceId'],'role':witness['role'],
                                       'language':r['attributes'].get('language'),
                                       'completeSourceCited':bool(chosen),'sourceSha256':r['sourceSha256']})
        if catalogue_citations and caption_groups and all(caption_groups.values()):
            groundings.extend([*catalogue_citations,*(f for group in caption_groups.values() for f in group)])
    if (case['field']=='photoMembership' and output['decision']=='propose' and output['value']=='visible' and
            not (any(f['check']=='semantic_literal_bound' for f in findings) and
                 any(f['check']=='box_in_read_frame_only' for f in findings))):
        findings.append({'check':'visual_membership_needs_caption_and_photo_location'})
    if (numbered_visual and output['decision']!='abstain' and output['value'] and
            not any(f['check']=='box_in_read_frame_only' for f in findings)):
        findings.append({'check':'numbered_visual_requires_bound_original_box'})
    if output['decision']=='abstain':
        status = 'abstained'
    elif any(f['check'] in ('citation_not_supplied','wrong_evidence_kind','wrong_capture_placement','quote_not_unique_in_reopened_bytes','field_binding_mismatch',
                             'visual_membership_needs_caption_and_photo_location','numbered_visual_requires_bound_original_box',
                             'box_outside_scoped_historical_area') or
             f.get('subject')=='conflicting' for f in findings):
        status = 'failed_deterministic_check'
    elif len(values)>1:
        status = 'conflicting_source_values'
    elif groundings and output['decision']=='propose':
        status = 'literal_supported'
    else:
        status = 'partial_requires_independent_review'
    return {'status':status,'citations':findings,'conflictingValues':sorted(values) if len(values)>1 else [],
            'linePending':case['field'] in VISUAL,
            **({'documentaryChecks':documentary_checks} if documentary_checks else {}),
            **({'visualMembershipPending':True} if case['field']=='photoMembership' else {}),
            **({'physicalParentPending':True} if numbered_visual or case['field'] in ('panelHeading','printedKey') else {}),
            **(physical_rock.pending('independent_physical_parent_required') if case['field']=='physicalRock' else {}),
            **({'visualQuestion':visual_binding} if numbered_visual and visual_binding else {}),
            **({'printedMeaning':'uncertain_grade'} if case['field'] in ('grade','pdfGrade') and isinstance(output['value'],str)
                and output['value'].startswith('?') else {}),
            **({'printedMeaning':'unknown_equipment_condition'} if case['field']=='equipment'
                and isinstance(output['value'],str) and output['value'].casefold()=='unknown' else {})}
