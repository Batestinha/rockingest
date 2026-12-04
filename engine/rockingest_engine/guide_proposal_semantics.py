"""Scoped source questions for the observer, with no route-delivery authority."""
from collections import Counter
import re

from .web_sector_reading import caption_rows

from rockingest_guide_observer.line_protocol import FIELD as LINE_FIELD

CAPTION_FIELDS = {'captionName','photoMembership','documentaryAttribution',LINE_FIELD}
PDF_FIELDS = {'pdfName','pdfGrade','pdfDescription','pdfSourceOmission'}
HEADING = re.compile(r'^Boulder\s+([A-Z]+[’′\x27]?)(?:\s+[-–—]\s+.+)?$',re.I)
NUMBERED = re.compile(r"^(?P<label>[0-9]+[’′']?)\.\s*(?P<name>.*?)\s*[-–—]\s*(?P<grade>"
                      r"(?:[1-9][abc]?[+−-]?|V[0-9]{1,2}|[IVX]+[+-]?|\?+|Proj\.?))\s*\**$",re.I)
ROW_LIKE = re.compile(r'^\s*[A-Z0-9]+[.][ \t]+',re.I)
PAGE_MATTER = re.compile(r'^(?:DRAFT\s*/|PAGE\s+[0-9]+$|SECTOR\b|AREA\b|BOULDER\b)',re.I)
MISSING_NAME = re.compile(r"^(?:\?+|x{2,}|[-–—]+|unnamed|sem nome)$",re.I)
PLACEHOLDER_BODY = re.compile(r'^[asdfghjkl]{8,32}$',re.I)
EXPLICIT_ROUTE = re.compile(r'(?:^|[.!?]\s+)(?:route|via)\s*:\s*["“«]?([^"”».!?;]+)["”»]?',re.I)
CREDIT = re.compile(r'\b(?:photo(?:graph)? by|photo credit|foto(?:grafia)? (?:de|por))\b',re.I)


def located_caption_rows(caption):
    """Use the existing caption grammar, preserving individual row boundaries."""
    physical = [line.strip() for line in caption.splitlines()]
    quotes = {}
    counts = Counter()
    for entry in caption_rows(caption):
        quote = entry['quote']
        if quote in quotes:
            continue
        printed = quote.splitlines()
        starts = [i+1 for i,line in enumerate(physical) if line==printed[0]]
        if len(starts)==1:
            quotes[quote] = {**entry,'line':starts[0]}
        counts[entry['label']] += len(starts)
    return [record for record in quotes.values() if counts[record['label']]==1]


def caption_attributes(caption,line,label):
    candidates = [entry for entry in located_caption_rows(caption) if entry['line']==line and entry['label']==label]
    return candidates[0] if len(candidates)==1 else None


def pdf_fields(lines):
    """Read physically scoped native rows. Cover only bounded, unambiguous spans."""
    rock,entry,body,unaccounted = None,None,[],False

    def finish(bounded=True):
        if entry is None:
            return []
        at,header,span,fields = entry
        subject = {'place':rock,'number':fields['label']}
        name,grade = fields['name'].strip(),fields['grade']
        data = {'subject':subject,'entryLine':at}
        claimed = [('pdfGrade',at,header,span,grade,None)]
        if name and not MISSING_NAME.fullmatch(name):
            claimed.append(('pdfName',at,header,span,name,None))
        else:
            claimed.append(('pdfSourceOmission',at,header,span,'name_not_stated_in_entry','name'))
        stated = [(line,text,span) for line,text,span in body if not PLACEHOLDER_BODY.fullmatch(text)]
        if stated:
            claimed.extend(('pdfDescription',line,text,box,text,None) for line,text,box in stated[:8])
        elif not unaccounted and (bounded or body):
            claimed.append(('pdfSourceOmission',at,header,span,'description_not_stated_in_entry','description'))
        return [{'field':field,'line':line,'quote':quote,'byteSpan':box,'value':value,'omission':omission,
                 **data,'uncertain':field=='pdfGrade' and (grade.startswith('?') or grade.casefold().startswith('proj'))}
                for field,line,quote,box,value,omission in claimed]

    for line,text,span in lines:
        if heading:=HEADING.fullmatch(text):
            yield from finish()
            rock,entry,body,unaccounted = heading[1],None,[],False
        elif PAGE_MATTER.match(text):
            yield from finish()
            rock,entry,body,unaccounted = None,None,[],False
        elif rock and (header:=NUMBERED.fullmatch(text)):
            yield from finish()
            entry,body,unaccounted = (line,text,span,header.groupdict()),[],False
        elif ROW_LIKE.match(text):
            unaccounted=True
            yield from finish()
            entry,body,unaccounted = None,[],False
        elif entry and text:
            body.append((line,text,span))
    yield from finish(bounded=False)


def selected_evidence(case,raw,kind,parts):
    """Return only the natural subject's exact signed text slice."""
    location=case.get('sourceLocation',{})
    field=case['field']
    if kind=='gallery' and field in ('captionName','photoMembership',LINE_FIELD):
        caption = next((p['text'] for p in parts if p['key']=='caption'),'')
        record=caption_attributes(caption,location.get('line'),case.get('number'))
        if not record or field=='captionName' and not record['name'] or caption.count(record['quote'])!=1:
            return [],None
        quote=record['quote']
        offset=len(caption[:caption.index(quote)].encode())
        part={'key':f'captionLine:{record["line"]}','label':'numbered caption row','text':quote,'pageByteOffset':offset}
        return [part],{'part':part['key'],'value':record['name'],'printedNumber':record['label'],'line':record['line']}
    if kind=='pdfText' and field in PDF_FIELDS:
        from rockingest_guide_observer.proposal_protocol import pdf_literal_part

        lines=[]
        offset=0
        for line,value in enumerate(raw.decode('utf-8').splitlines(keepends=True),1):
            content=value.rstrip('\r\n')
            stop=offset+len(content.encode())
            if line>180:
                return [],None
            lines.append((line,content.strip(),[offset,stop]))
            offset+=len(value.encode())
        matches = [r for r in pdf_fields(lines) if r['field']==field and r['line']==location.get('line')
                   and r['entryLine']==location.get('entryLine') and r['omission']==location.get('omission')
                   and (r['subject']['place'],r['subject']['number'])==(case.get('place'),case.get('number'))]
        exact=pdf_literal_part(raw,location)
        if len(matches)==1 and exact and exact[0]['text']==matches[0]['quote']:
            return exact,{'part':exact[0]['key'],'value':matches[0]['value']}
        return [],None
    return parts,None


ACTION_TARGET = re.compile(r'(?:\b(?:climbing|leading|bolting|on (?:the )?route)\s+|'
                           r'\b(?:na|no)\s+(?:(?:abertura|in[ií]cio|final)(?:\s+d[eo]\s+L\d{1,2})?\s+d[ao]\s+|'
                           r'L\d{1,2}\s+d[ao]\s+)?|\b(?:final|entrada|crux)\s+d[ao]\s+)'
                           r'(?P<target>[^.!?;,]+)',re.I)


def documentary_evidence(case,records):
    """Check that the photographed placement and cited named row agree."""
    from rockingest_guide_observer.proposal_protocol import normalized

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
        names=set()
        for match in EXPLICIT_ROUTE.finditer(claim):
            names.add(normalized(match[1].strip().strip('"“”«»')))
        for match in ACTION_TARGET.finditer(claim):
            names.add(normalized(match['target'].strip().strip('"“”«»')))
        possible = names|{n.removeprefix('via ') for n in names}
        if not possible:
            return
        candidates.append(possible)
    rows=[r for r in records if r['kind']=='tableRow' and r['attributes']['name'] and r['attributes']['place']
          and r['attributes']['number'] and all(normalized(r['attributes']['name']) in names for names in candidates)]
    identities={(normalized(r['attributes']['place']),r['attributes']['number'],normalized(r['attributes']['name'])) for r in rows}
    if len(identities)!=1 or len({r['attributes']['language'] for r in rows})!=len(rows):
        return
    primary=rows[0]
    name=next((p for p in primary['parts'] if p['label'] in ('Name','Route Name') and p['text']==primary['attributes']['name']),None)
    if not name:
        return
    # The answer uses the catalogue spelling. Its meaning still comes from the
    # same-slot, independently-authored caption(s), never from the credit.
    primary['attributes']['documentaryWitness']={'part':name['key'],'value':name['text']}
    for gallery in galleries:
        gallery['attributes']['documentaryWitness']={'part':'caption','value':name['text']}
