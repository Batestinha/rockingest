"""Scoped source questions for the observer, with no route-delivery authority."""
from collections import Counter
from hashlib import sha256
import re
import unicodedata

from .project_grades import is_project_marker
from .web_sector_reading import caption_rows

# The engine can serve capture coverage without installing the observer process.
LINE_FIELD = 'routeLine'
CAPTION_FIELDS = {'captionName','photoMembership','documentaryAttribution',LINE_FIELD}
PDF_FIELDS = {'pdfName','pdfGrade','pdfDescription','pdfSourceOmission'}
HEADING = re.compile(r'^Boulder\s+([A-Z]+[’′\x27]?)(?:\s+[-–—]\s+.+)?$',re.I)
NUMBERED = re.compile(r"^(?P<label>[0-9]+[’′']?)\.[ \t]+(?P<body>.+)$")
DASH = re.compile(r'[ \t]+[-–—][ \t]+')
GRADE_CELL = re.compile(r'(?:[1-9][abc]?[+−-]?|V[0-9]{1,2}|[IVX]+[+-]?)\??|\?+',re.I)
PRIMES = str.maketrans({"‘":"'","’":"'","′":"'"})
MAX_PAGE_LINES = 180
MAX_PARAGRAPH_LINES = 24
MAX_PARAGRAPH_TEXT = 1_500
ROW_LIKE = re.compile(r"^\s*(?:[0-9]+[’′']?|[A-Z])\.[ \t]+")
PAGE_MATTER = re.compile(r'^(?:DRAFT\s*/|PAGE\s+[0-9]+$|SECTOR\b|AREA\b|BOULDER\b)',re.I)
MISSING_NAME = re.compile(r"^(?:\?+|x{2,}|[-–—]+|unnamed|sem nome)$",re.I)
PLACEHOLDER_BODY = re.compile(r'^[asdfghjkl]{8,32}$',re.I)
EXPLICIT_ROUTE = re.compile(r'(?:^|[.!?]\s+)(?:route|via)\s*:\s*["“«]?([^"”».!?;]+)["”»]?',re.I)
CREDIT = re.compile(r'\b(?:photo(?:graph)? by|photo credit|foto(?:grafia)? (?:de|por))\b',re.I)


def located_caption_rows(caption):
    """Align the reader's wrapped caption grammar to exact original bytes."""
    raw=caption.encode()
    physical,offset=[],0
    for line in caption.splitlines(keepends=True):
        content=line.rstrip('\r\n')
        stop=offset+len(content.encode())
        physical.append((content.strip(),[offset+len(content[:len(content)-len(content.lstrip())].encode()),
                                          stop-len(content[len(content.rstrip()):].encode())]))
        offset+=len(line.encode())
    quotes={}
    counts=Counter()
    for entry in caption_rows(caption):
        quote=entry['quote']
        if quote in quotes:
            continue
        printed=quote.splitlines()
        starts=[i for i,(line,_) in enumerate(physical) if line==printed[0]]
        counts[entry['label']]+=len(starts)
        if len(starts)!=1:
            continue
        first=starts[0]
        # caption_rows already established the continuation boundary. Ignore
        # only blank physical lines while aligning its stripped line sequence.
        last=first
        for expected in printed[1:]:
            last+=1
            while last<len(physical) and not physical[last][0]:
                last+=1
            if last==len(physical) or physical[last][0]!=expected:
                break
        else:
            start,stop=physical[first][1][0],physical[last][1][1]
            quotes[quote]={**entry,'line':first+1,'sourceQuote':raw[start:stop].decode(),'sourceByteSpan':[start,stop]}
    return [record for record in quotes.values() if counts[record['label']]==1]


def caption_attributes(caption,line,label):
    candidates = [entry for entry in located_caption_rows(caption) if entry['line']==line and entry['label']==label]
    return candidates[0] if len(candidates)==1 else None


def native_pdf_lines(raw):
    """Retain the original byte offsets, including CRLF and non-ASCII text."""
    offset,lines=0,[]
    for number,line in enumerate(raw.decode('utf-8').splitlines(keepends=True),1):
        if number>MAX_PAGE_LINES:
            return tuple(lines),True
        stop=offset+len(line.rstrip('\r\n').encode())
        lines.append((number,line.rstrip('\r\n'),[offset,stop]))
        offset+=len(line.encode())
    return tuple(lines),False


def rock_key(rock):
    return rock.translate(PRIMES).casefold() if isinstance(rock,str) else None


def pdf_header(text):
    if not (match:=NUMBERED.fullmatch(text.strip())):
        return None
    body=re.sub(r'\s*\*+\s*$','',match['body']).strip()
    if is_project_marker(body):
        name,grade='',body
    else:
        text=body
        if re.match(r'^[-–—]\s',body):
            text=' '+body  # A visible dash can delimit a genuinely empty name.
        cells=DASH.split(text)
        if len(cells)<2 or not (GRADE_CELL.fullmatch(cells[-1]) or is_project_marker(cells[-1])):
            return None
        # The printed name is a slice of the source, preserving earlier dashes.
        separator=list(DASH.finditer(text))[-1]
        name,grade=text[:separator.start()].strip(),cells[-1]
    return match['label'],name,grade


def paragraphs(body):
    paragraph=[]
    for line in body:
        text=line[1].strip()
        placeholder=bool(PLACEHOLDER_BODY.fullmatch(text) and len(set(text.casefold()))<=4)
        if text and not placeholder:
            paragraph.append(line)
        elif paragraph:
            yield paragraph
            paragraph=[]
    if paragraph:
        yield paragraph


def literal_span(first,last):
    start=first[2][0]+len(first[1][:len(first[1])-len(first[1].lstrip())].encode())
    stop=last[2][1]-len(last[1][len(last[1].rstrip()):].encode())
    return [start,stop]


def pdf_fields(lines):
    """Keep wraps, entry boundaries, and source rock spelling in the native page."""
    rock,entry,body=None,None,[]

    def finish(bounded):
        if entry is None:
            return
        header,(label,name,grade)=entry
        data={'subject':{'place':rock,'number':label},'entryLine':header[0]}
        quote=header[1].strip()
        span=literal_span(header,header)
        common={**data,'line':header[0],'endLine':header[0],'quote':quote,'byteSpan':span}
        yield {**common,'field':'pdfGrade','value':grade,'omission':None,
               'uncertain':grade.endswith('?'),'projectMarker':is_project_marker(grade)}
        if name and not MISSING_NAME.fullmatch(name):
            yield {**common,'field':'pdfName','value':name,'omission':None}
        else:
            yield {**common,'field':'pdfSourceOmission','value':'name_not_stated_in_entry','omission':'name'}
        groups=list(paragraphs(body))
        for paragraph in groups:
            first,last=paragraph[0],paragraph[-1]
            value='\n'.join(line[1] for line in paragraph).strip()
            limited=len(paragraph)>MAX_PARAGRAPH_LINES or sum(len(line[1])+2 for line in paragraph)>MAX_PARAGRAPH_TEXT
            yield {**data,'field':'pdfDescription','line':first[0],'endLine':last[0],
                   'byteSpan':literal_span(first,last),'quote':None if limited else value,'value':None if limited else value,
                   'omission':None,'limited':limited,
                   'whole':bounded and len(groups)==1 and not limited and all(
                       not line[1].strip() or line in paragraph for line in body)}
        if not groups and bounded:
            yield {**common,'field':'pdfSourceOmission','value':'description_not_stated_in_entry','omission':'description'}

    for record in lines:
        text=record[1].strip()
        if heading:=HEADING.fullmatch(text):
            yield from finish(bounded=True)
            rock,entry,body=heading[1],None,[]
        elif PAGE_MATTER.match(text):
            # A footer or unresolved heading is not proof the description ends here.
            yield from finish(bounded=False)
            rock,entry,body=None,None,[]
        elif rock and (header:=pdf_header(text)):
            yield from finish(bounded=True)
            entry,body=(record,header),[]
        elif ROW_LIKE.match(text):
            yield from finish(bounded=False)
            entry,body=None,[]
        elif entry:
            body.append(record)
    yield from finish(bounded=False)


def selected_evidence(case,raw,kind,parts):
    """Return only the natural subject's exact signed text slice."""
    location=case.get('sourceLocation',{})
    field=case['field']
    if kind=='gallery' and field in ('captionName','photoMembership',LINE_FIELD):
        caption = next((p['text'] for p in parts if p['key']=='caption'),'')
        record=caption_attributes(caption,location.get('line'),case.get('number'))
        if not record or field=='captionName' and not record['name']:
            return [],None
        quote=record['sourceQuote']
        offset=record['sourceByteSpan'][0]
        part={'key':f'captionLine:{record["line"]}','label':'numbered caption row','text':quote,'pageByteOffset':offset}
        return [part],{'part':part['key'],'value':record['name'],'printedNumber':record['label'],'line':record['line']}
    if kind=='pdfText' and field in PDF_FIELDS:
        lines,truncated=native_pdf_lines(raw)
        if truncated:
            return [],None
        candidates=[r for r in pdf_fields(lines) if r['field']==field and r['line']==location.get('line')
                    and r['endLine']==location.get('endLine',r['line']) and r['entryLine']==location.get('entryLine')
                    and r['omission']==location.get('omission') and not r.get('limited')
                    and (rock_key(r['subject']['place']),r['subject']['number'].translate(PRIMES))==
                        (rock_key(case.get('place')),(case.get('number') or '').translate(PRIMES))]
        if len(candidates)!=1:
            return [],None
        found=candidates[0]
        if location.get('byteSpan')!=found['byteSpan']:
            # Older queued line cases kept the exterior indentation in the byte span.
            if ('endLine' in location or found['endLine']!=found['line'] or
                    location.get('byteSpan')!=lines[found['line']-1][2]):
                return [],None
        start,stop=found['byteSpan']
        native=raw[start:stop].decode()
        part={'key':f'lines:{found["line"]}-{found["endLine"]}' if found['endLine']!=found['line'] else f'line:{found["line"]}',
              'label':'native PDF paragraph' if found['field']=='pdfDescription' else 'native PDF entry header',
              'text':native,'pageByteOffset':start}
        return [part],{'part':part['key'],'value':found['value'],'printedPlace':found['subject']['place'],
                       'projectMarker':found.get('projectMarker',False)}
    return parts,None


ACTION_TARGET = re.compile(r'(?:\b(?:climbing|leading|bolting|on (?:the )?route)\s+|'
                           r'\b(?:na|no)\s+(?:(?:abertura|in[ií]cio|final)(?:\s+d[eo]\s+L\d{1,2})?\s+d[ao]\s+|'
                           r'L\d{1,2}\s+d[ao]\s+)?|\b(?:final|entrada|crux)\s+d[ao]\s+)'
                           r'(?P<target>[^.!?;,]+)',re.I)


def documentary_evidence(case,records):
    """Check that the photographed placement and cited named row agree."""
    def normalized(value):
        return ' '.join(unicodedata.normalize('NFC',value).casefold().split())

    location=case.get('sourceLocation',{})
    if location.get('companionTruncated') or not location.get('captureItemKey'):
        return
    galleries=[r for r in records if r['kind']=='gallery']
    original=next((r for r in galleries if r['itemKey']==location['captureItemKey']),None)
    if (not original or not set(location.get('companionItemKeys',[]))<=
            {record['itemKey'] for record in records if record['kind'] in ('tableRow','gallery')}):
        return
    base=original['attributes']
    if any((g['attributes'].get('slot'),g['attributes'].get('slug'),g['attributes'].get('binding'))!=
           (case['slot'],base.get('slug'),base.get('binding')) for g in galleries):
        return
    if len(galleries)>1 and (not base.get('slug') or not base.get('binding') or
                            len({g['attributes']['language'] for g in galleries})!=len(galleries)):
        return
    candidates=[]
    for record in galleries:
        text=next((p['text'] for p in record['parts'] if p['key']=='caption'),'')
        if not text or located_caption_rows(text):
            return
        credit=CREDIT.search(text)
        claim=text[:credit.start()] if credit else text
        names={}
        for matcher in (EXPLICIT_ROUTE,ACTION_TARGET):
            for match in matcher.finditer(claim):
                target=normalized(match[1].strip().strip('"“”«»'))
                if target:
                    phrase=match[0].strip()
                    for name in {target,target.removeprefix('via ')}:
                        names.setdefault(name,set()).add(phrase)
        if not names:
            return
        candidates.append((record,text,names))
    rows=[r for r in records if r['kind']=='tableRow' and r['attributes']['name'] and r['attributes']['place']
          and r['attributes']['number']]
    identities=lambda matches:{(normalized(r['attributes']['place']),r['attributes']['number'],
                               normalized(r['attributes']['name'])) for r in matches}
    matching=[[r for r in rows if normalized(r['attributes']['name']) in names] for _,_,names in candidates]
    resolved=[identities(group) for group in matching]
    if len(resolved[0])!=1 or any(group!=resolved[0] for group in resolved):
        return
    compatible=matching[0]
    if len({r['attributes']['language'] for r in compatible})!=len(compatible):
        return
    typed=[]
    for row in compatible:
        names=[p for p in row['parts'] if p['label'] in ('Name','Route Name') and p['text']==row['attributes']['name']]
        if len(names)!=1:
            return
        typed.append((row,names[0]))
    name=next(iter(resolved[0]))[2]
    for row,part in typed:
        row['attributes']['documentaryWitness']={'role':'catalogue','part':part['key'],'value':part['text']}
    for gallery,text,names in candidates:
        # Distinct captures are checked above. Identical authored wording
        # contributes one citation requirement, while preserving both checks.
        gallery['attributes']['documentaryWitness']={'role':'caption','part':'caption',
            'captionSha256':sha256(text.encode()).hexdigest(),'phrases':sorted(names[name])}
