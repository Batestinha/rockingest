"""Small fixed proposal contract shared by the read-only observer and broker."""
from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID

CONTRACT = 'rockingest.guide-proposal.v1'
BROKER_PATH = '/guide-proposals/v1/propose'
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
VISUAL = frozenset(('appearance','physicalRock','attachment','panel','printedKey'))
FIELDS = frozenset((*FIELD_LABELS,*VISUAL,'photoCaption','galleryTitle','sourceCoverage','pageLiteral'))
LOCATION = frozenset(('captureItemKey','accountingKey','column','label','line','byteSpan','box','printedLabel','language'))
TASKS = {'pageLiteral':'Read the exact full printed line at the selected page and line. Do not interpret it as a route.',
         'attachment':'Describe what is actually visible in the selected original photo, including whether it carries a topo or key. Caption text alone is insufficient.',
         'panel':'Inspect the selected photo panel. Report only observed marks and scope, and leave the drawing pending.',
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
            not value.keys()<={'contract','case','evidence','retryOf'} or value['contract']!=CONTRACT):
        raise ValueError('proposal_request_invalid')
    retry_of(value)
    item = value['case']
    required = {'sourceId','editionId','editionSha256','inventoryId','section','place','number','name','page',
                'slot','panelId','kind','field','holdCode','targetKey'}
    if not isinstance(item,dict) or set(item)-required not in (set(),{'sourceLocation'}) or not required<=item.keys():
        raise ValueError('proposal_case_invalid')
    loc = item.get('sourceLocation',{})
    if not isinstance(loc,dict) or not loc.keys()<=LOCATION:
        raise ValueError('proposal_locator_invalid')
    if any(key in loc for key in ('captureItemKey','accountingKey')) and not all(
            checksum(loc.get(key)) for key in ('captureItemKey','accountingKey')):
        raise ValueError('proposal_capture_locator_invalid')
    for key in ('column','line'):
        if key in loc and not slot(loc[key]):
            raise ValueError('proposal_locator_invalid')
    for key in ('label','printedLabel','language'):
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
    refs = value['evidence']
    if not isinstance(refs,list) or not 1<=len(refs)<=MAX_REFERENCES:
        raise ValueError('proposal_evidence_limit')
    seen = set()
    for ref in refs:
        if (not isinstance(ref,dict) or set(ref)!={'itemKey','evidenceId','snapshot','capability'} or
                not all(checksum(ref[key]) for key in ('itemKey','evidenceId','snapshot')) or
                not re.fullmatch(r'[A-Za-z0-9_-]+\.[a-f0-9]{64}',text(ref['capability'],7000)) or
                ref['evidenceId'] in seen):
            raise ValueError('proposal_evidence_invalid')
        seen.add(ref['evidenceId'])
    return item,refs


def proposal_key(item, refs):
    stable = {key:value for key,value in item.items() if key!='inventoryId'}
    return digest([CONTRACT,stable,sorted((ref['itemKey'],ref['evidenceId']) for ref in refs)])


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
        if kind=='tableRow':
            units = [(f'column:{cell["column"]}',cell['label'] or '',cell['text'])
                     for cell in parsed.get('cells',[]) if cell['status']=='captured']
        elif kind=='gallery':
            units = [(key,key,parsed.get(key)) for key in ('title','caption')]
        else:
            units = [('text','text',parsed.get('text'))]
        parts = [{'key':key,'label':label,'text':source} for key,label,source in units if isinstance(source,str) and len(source)<=MAX_TEXT]
        attributes = {key:parsed.get(key) for key in ('place','number','name','slot','row')}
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
              'place':('place',),'printedKey':('number','name'),'attachment':('name',),'panel':('name',)}
    for key in hidden.get(case['field'],()):
        context.pop(key,None)
    location = {key:sanitized(value) if isinstance(value,str) else value
                for key,value in case.get('sourceLocation',{}).items() if key in ('column','label','line','box','language')}
    return {'subject':context,'sourceLocation':location,'task':TASKS.get(case['field'],
            'Read only the requested field and quote its literal source when it is present.'),'evidence':selected}


def subject_match(case,evidence):
    attributes = evidence['attributes']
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
        if exact_item and observed['itemKey']!=exact_item:
            findings.append({**origin,'check':'wrong_capture_placement'})
            continue
        if cite['box'] is not None:
            if observed['kind']!='image' or case['field'] not in VISUAL:
                findings.append({**origin,'check':'wrong_evidence_kind'})
            else:
                findings.append({**origin,'check':'box_in_read_frame_only','box':cite['box'],'subject':target})
            continue
        quote = cite['quote']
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
        if (case['field']=='pageLiteral' and observed['kind']=='pdfText' and exact_item==observed['itemKey'] and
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
    if output['decision']=='abstain':
        status = 'abstained'
    elif any(f['check'] in ('citation_not_supplied','wrong_evidence_kind','wrong_capture_placement','quote_not_unique_in_reopened_bytes','field_binding_mismatch') or
             f.get('subject')=='conflicting' for f in findings):
        status = 'failed_deterministic_check'
    elif len(values)>1:
        status = 'conflicting_source_values'
    elif groundings and output['decision']=='propose':
        status = 'literal_supported'
    else:
        status = 'partial_requires_independent_review'
    return {'status':status,'citations':findings,'conflictingValues':sorted(values) if len(values)>1 else [],
            'linePending':case['field'] in VISUAL}
