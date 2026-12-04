"""Verify left-aligned lettered boulder tables on the original rendered PDF page."""
from collections import Counter
import re
import resource
from statistics import median
import subprocess
from tempfile import TemporaryFile

from rockingest_engine import locations, semantics
from rockingest_engine.db import connect, digest, stable_id
from numbered_boulder_pdf import structure

LAYOUT = 'lettered_boulder_table'
ROCK = re.compile(r'Boulder\s+([0-9]{1,8}[A-Z]?)(?:\s+[-–—]\s+(.{2,100}))?', re.I)
LABEL = re.compile(r'[A-Z](?:[’′\x27])?')
GRADE = re.compile(r'(?:[1-9][ABC]?[+−-]?|V(?:B|\d{1,2})[+−-]?)', re.I)
HEADER = {'id':'label','letter':'label','route':'label','label':'label','name':'name',
          'grade':'grade','notes':'description','description':'description'}
REQUIRED = {'label','name','grade'}
MAX_LAYER_WORDS = 6000
MAX_ROWS = 100
MAX_TEXT = 8*1024*1024


def quote(words):
    return ' '.join(word[0] for word in words)


def bounds(words):
    return locations.union([word[1] for word in words])


def center(word):
    return word[1]['y'] + word[1]['height']/2


def rows(page):
    layer = next(iter((page.get('geometry') or {}).get('layers', [])),None)
    if not layer or len(layer['spans'])>MAX_LAYER_WORDS:
        return []
    words = [(layer['text'][span['start']:span['end']],span['box']) for span in layer['spans']
             if span['rotation']==0]
    if not words:
        return []
    tolerance = .48*median(word[1]['height'] for word in words)
    grouped = []
    for word in sorted(words,key=center):
        if not grouped or center(word)-grouped[-1][0]>tolerance:
            grouped.append((center(word),[]))
        grouped[-1][1].append(word)
    return [sorted(line,key=lambda word:word[1]['x']) for _,line in grouped]


def columns(line):
    parsed = header_tokens(line)
    kinds = [key for key,_ in parsed]
    if not REQUIRED.issubset(kinds) or not all(kinds) or len(set(kinds))!=len(kinds):
        return None
    return parsed


def header_tokens(line):
    return [(HEADER.get(word.casefold().rstrip(':')),box['x']) for word,box in line]


def cells(line,header,tolerance):
    assigned = {key:[] for key,_ in header}
    for word,box in line:
        eligible = [(key,x) for key,x in header if box['x']>=x-tolerance]
        if not eligible:
            return None
        key,_ = eligible[-1]
        next_column = next((x for _,x in header if x>eligible[-1][1]),1)
        if box['x']+box['width']>next_column:
            return None
        assigned[key].append((word,box))
    for key,x in header:
        if assigned[key] and abs(assigned[key][0][1]['x']-x)>tolerance:
            return None
    return {key:{'text':quote(words),'region':bounds(words)} for key,words in assigned.items() if words}


def label(value):
    return value.upper().translate(str.maketrans({'’':"'",'′':"'"}))


def parse(lines):
    headers = [i for i,line in enumerate(lines) if columns(line)]
    holds = [{'code':'lettered_table_ambiguous_columns','quote':quote(line)[:500],'region':bounds(line)}
             for line in lines if not columns(line) and REQUIRED.issubset(key for key,_ in header_tokens(line))]
    if not headers:
        return [],holds,set()
    panels,consumed = [],set()
    # Any explicitly headed new rock, including legacy lettered headings, ends a table.
    stops = [i for i,line in enumerate(lines) if re.match(r'^Boulder\b',quote(line),re.I)]
    remaining = MAX_ROWS
    for i in headers:
        start = next((j for j in reversed(stops) if j<i),None)
        end = min((j for j in [*headers,*stops,len(lines)] if j>i))
        table_header = {'text':quote(lines[i]),'region':bounds(lines[i])}
        header=columns(lines[i])
        first= min(x for _,x in header)
        # Allow small glyph-bearing differences while requiring visible distinct columns.
        tolerance = min(.018,min(b[1]-a[1] for a,b in zip(header,header[1:]))*.23)
        rock = ROCK.fullmatch(quote(lines[start])) if start is not None else None
        if not rock or bounds(lines[start])['x']>first+.12:
            issue={'code':'lettered_table_physical_heading_unresolved','header':table_header}
            holds.append(issue)
            continue
        consumed.update((start,i))
        panel = {'rock':rock[1], 'printedRock':rock[1], 'rockName':rock[2], 'heading':rock[0],
                 'headingRegion':bounds(lines[start]),'header':table_header,'entries':[]}
        panels.append(panel)
        def held(code,index,**extra):
            return {'code':code,'rock':rock[1],'heading':rock[0],'header':table_header,
                    'quote':quote(lines[index])[:500],'region':bounds(lines[index]),**extra}
        previous = lines[i]
        body = lines[i+1:end]
        for j,line in enumerate(body[:remaining],i+1):
            if center(line[0])-center(previous[0])>max(.055,4*previous[0][1]['height']):
                break
            previous=line
            if len(quote(line))>500:
                holds.append(held('lettered_table_row_text_limit',j))
                consumed.add(j)
                continue
            values=cells(line,header,tolerance)
            lead=values.get('label',{}).get('text','') if values else ''
            if not LABEL.fullmatch(lead.upper()):
                # Once the table is active, a route-shaped or grade-bearing row can never vanish.
                if any(LABEL.fullmatch(word.upper()) or GRADE.fullmatch(word) for word,_ in line):
                    holds.append(held('lettered_table_row_alignment_unverified',j))
                    consumed.add(j)
                    continue
                break
            consumed.add(j)
            name=values.get('name',{}).get('text','')
            if not name or not any(c.isalpha() for c in name) or GRADE.fullmatch(name) or semantics.placeholder(name):
                holds.append(held('lettered_table_name_unverified',j,number=lead))
                continue
            grade=values.get('grade',{}).get('text','')
            if not GRADE.fullmatch(grade):
                issue=held('lettered_table_grade_unverified',j,number=lead,printedGrade=grade or None)
                holds.append(issue)
                grade=None
            else:
                issue=None
            panel['entries'].append({'number':label(lead),'printedNumber':lead,'header':quote(line),
                'name':name,'grade':grade,'description':values.get('description',{}).get('text'),
                'quality':None,'variants':[],'rowRegion':bounds(line),'cells':values,
                'fieldHolds':[issue] if issue else []})
        if len(body)>remaining and i+remaining in consumed:
            holds.append(held('lettered_table_row_limit',i+remaining+1))
        remaining -= sum(j in consumed for j in range(i+1,min(end,i+remaining+1)))
        if not panel['entries'] and not any(h.get('header')==table_header for h in holds):
            holds.append(held('lettered_table_no_readable_rows',i))
    if not panels:
        return panels,holds,set()
    duplicate = Counter((panel['rock'],entry['number']) for panel in panels for entry in panel['entries'])
    for panel in panels:
        retained = []
        for entry in panel['entries']:
            if duplicate[panel['rock'],entry['number']]>1:
                holds.append({'code':'lettered_table_duplicate_label','rock':panel['rock'],'number':entry['printedNumber'],
                              'heading':panel['heading'],'header':panel['header'],'quote':entry['header'],
                              'region':entry['rowRegion']})
            else:
                retained.append(entry)
        panel['entries']=retained
    return panels,holds,consumed


def bounded_secondary():
    resource.setrlimit(resource.RLIMIT_FSIZE,(MAX_TEXT,MAX_TEXT))
    resource.setrlimit(resource.RLIMIT_AS,(400_000_000,400_000_000))


def secondary_pages(path):
    with TemporaryFile() as output:
        result = subprocess.run(['pdftotext','-layout','-enc','UTF-8',str(path),'-'],stdout=output,
                                stderr=subprocess.DEVNULL,timeout=45,preexec_fn=bounded_secondary)
        if result.returncode or output.tell()>=MAX_TEXT:
            return []
        output.seek(0)
        return output.read(MAX_TEXT).decode('utf8').split('\f')


def verify_panel(panel,secondary):
    """Keep rock, header and exact literal row together in the second text reader."""
    content = [' '.join(line.split()) for line in secondary.splitlines()]
    headings = [i for i,line in enumerate(content) if re.match(r'^Boulder\b',line,re.I)]
    places = [i for i in headings if content[i]==panel['heading']]
    if len(places)!=1:
        return set()
    start, = places
    stop = next((i for i in headings if i>start),len(content))
    wanted = panel['header']['text']
    if content[start:stop].count(wanted)!=1:
        return set()
    first = content.index(wanted,start,stop)
    seen = Counter(content[first+1:stop])
    return {entry['number'] for entry in panel['entries'] if seen[entry['header']]==1}


def compile_tables(page,pages,panels,area,sector):
    number = page['number']
    raw=structure(number,panels,area,sector)
    entries={(f"rock:{panel['rock']}/{entry['number']}"):(panel,entry) for panel in panels for entry in panel['entries']}
    headings={}
    for panel in panels:
        headings.setdefault(f"rock:{panel['rock']}",panel)
    for node in raw['entities']:
        if node['ref'] in headings:
            node['citation']['region']=headings[node['ref']]['headingRegion']
        if node['ref'] in entries:
            panel,entry=entries[node['ref']]
            node['citation']['region']=entry['rowRegion']
            for field in node['facts']:
                cell=entry['cells'][field['field']]
                field.update(region=cell['region'],quote=cell['text'])
    result=semantics.compile_graph(raw,page,stable_id(page['version_id'],LAYOUT,number),context=pages)
    # Bind the proven physical rock, row and individual cells to the normal graph citations.
    by_rock={semantics.identity(panel['printedRock']):panel for panel in headings.values()}
    keys={node['key']:node for node in result['entities']}
    roles={'name':'name','source_label':'label','grade':'grade','description':'description'}
    for fact in result['facts']:
        node=keys[fact['subject_key']]
        if node['kind'] not in ('problem','boulder'):
            continue
        rock=node if node['kind']=='boulder' else keys[node['parent_key']]
        panel=by_rock[semantics.identity(rock['label'])]
        if node['kind']=='problem':
            panel,entry=entries[f"rock:{panel['rock']}/{label(node['label'])}"]
        proof={'method':LAYOUT,'secondTextReading':'poppler-layout','heading':panel['heading'],
               'headingRegion':panel['headingRegion'],'header':panel['header'],'pageTextSha256':page['blob']}
        cite=fact['citation']
        if node['kind']=='problem':
            proof.update(row=entry['header'],rowRegion=entry['rowRegion'],printedLabel=entry['printedNumber'])
            if cell:=entry['cells'].get(roles.get(fact['field'])):
                cite=semantics.citation(page,cell['text'],cell['region'])
                proof['cell']=roles[fact['field']]
        cite['locator']['climbTable']=proof
        cite['evidenceSha256']=digest({key:value for key,value in cite.items() if key!='evidenceSha256'})
        fact.update(citation=cite,fact_sha256=digest([node['key'],fact['field'],fact['value'],cite]))
    return {**result,'layout':LAYOUT}


def stage(version,graphs):
    """Persist the independently checked rows using the ordinary source revisions."""
    from psycopg.types.json import Jsonb
    from foreground_verified_text import persist, register_entities

    read,counts=[],Counter()
    units={}
    with connect() as db:
        for graph in graphs:
            entities={entity['key']:entity for entity in graph['entities']}
            subjects=register_entities(db,graph,version)
            for fact in graph['facts']:
                node=entities[fact['subject_key']]
                cite=fact['citation']
                number=cite['pageNumber']
                if number not in units:
                    units[number]=stable_id(version['id'],LAYOUT,number)
                    db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                        VALUES(%s,%s,'foreground_text_check',%s,'{}',%s,now()) ON CONFLICT DO NOTHING""",
                        (units[number],version['id'],LAYOUT+':'+str(number),
                         Jsonb({'policy':LAYOUT,'originalSha256':version['sha256']})))
                if fact['field']=='parent':
                    value={'schemaVersion':1,'contract':'source.subject-relation.v1','relation':'parent',
                           'targetSourceSubjectId':subjects[node['parent_key']]}
                    fact={**fact,'field':'subject_relation','value':value,
                          'fact_sha256':digest([node['key'],'subject_relation',value,cite])}
                subject=subjects[node['key']]
                persist(db,version,units[number],fact,subject,recipe=LAYOUT)
                problem=node['kind']=='problem'
                rock=entities[node['parent_key']] if problem else node
                read.append({'rock':rock['label'],'number':label(node['label']) if problem else None,'page':number,
                             'field':fact['field'],'value':fact['value'],'subjectId':subject,'layout':LAYOUT,
                             'sector':entities[rock['parent_key']]['name'] if problem else None,'name':node['name'],
                             'subjectKind':node['kind'],'pageId':cite['pageId']})
                counts[fact['field']]+=1
    return read,counts
