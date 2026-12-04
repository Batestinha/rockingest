"""Verify left-aligned lettered boulder tables on the original rendered PDF page."""
from collections import Counter
import csv
from hashlib import sha256
import io
import os
import re
import resource
from statistics import median
import subprocess
from tempfile import TemporaryFile
import time

import cv2
import numpy as np
from PIL import Image, ImageOps

from rockingest_engine import blobs, locations, semantics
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
SCAN_LAYOUT = 'scanned_lettered_boulder_table'
SCAN_HEADING = r'(?:(?:Boulder|Bloc|Bloco|Bloque)\s+|#\s*)?([0-9]{1,6}[A-Z]?)(?:\s*[-–—:]\s*(.{2,100}))?'
SCAN_AREA = r'Area\s+(.{2,100})'
SCAN_SECTOR = r'(?:Sector|Setor|Secteur)\s*[:–—-]?\s+(.{2,100})'
SCAN_DECOY = r'(?:map )?legend|compass|grade (?:key|chart|scale|conversion)|(?:grading|conversion) table'
SCAN_LABEL = r"[A-Z](?:[’′'.])?"
SCAN_PAGE_PIXELS = 2400*2400
SCAN_PANEL_LIMIT = 6
FADING_LAYOUT = 'fading_lettered_boulder_table'
FADING_TITLE = r'(?:Boulder|Bloc|Bloco|Bloque)\s+([0-9]{1,6}[A-Z]?)'
TABLE_MARKS = '*★☆✶✦'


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
    return value.rstrip('.').upper().translate(str.maketrans({'’':"'",'′':"'"}))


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


def right(box):
    return box['x']+box['width']


def bottom(box):
    return box['y']+box['height']


def separated(line):
    """Split a baseline only where an adjacent photo or panel is well separated."""
    chunks = []
    for word in line:
        if not chunks or word[1]['x']-right(chunks[-1][-1][1])>.045:
            chunks.append([])
        chunks[-1].append(word)
    return chunks


def scan_backed(page):
    return any(item['width']*item['height']>=.60 for item in (page.get('geometry') or {}).get('imageRegions', ()))


def declares_scan_sector(line):
    return bool(re.fullmatch(SCAN_SECTOR,line,re.I))


def rendered_page(page, mode='L'):
    geometry = page.get('geometry') or {}
    image = page.get('image_blob')
    if not image or geometry.get('imageSha256')!=image:
        return None
    try:
        with blobs.path(image).open('rb') as stream:
            data = stream.read(SCAN_PAGE_PIXELS*4+1)
        if len(data)>SCAN_PAGE_PIXELS*4 or sha256(data).hexdigest()!=image:
            return None
        with Image.open(io.BytesIO(data),formats=['PNG']) as source:
            if source.size!=(page['width'],page['height']) or source.width*source.height>SCAN_PAGE_PIXELS:
                return None
            return source.convert(mode)
    except (OSError,ValueError):
        return None


class ScanReads:
    """A per-edition budget for independent reads of small, known raster regions."""
    def __init__(self):
        self.remaining = 640
        self.seconds = 150.

    def read(self, image, region, *, bar=None, alphabet=None, segmentation=None, scale=1, contrast=False,
             level_heading=False):
        if self.remaining<=0 or self.seconds<=0:
            return None, 'lettered_table_scan_budget'
        self.remaining -= 1
        w,h = image.size
        x,y = int(region['x']*w),int(region['y']*h)
        crop = image.crop((x,y,min(w,round(right(region)*w)),min(h,round(bottom(region)*h))))
        if bar:
            # Dark publisher bars commonly carry light lettering. Normalize just the bar.
            stop = min(crop.height, round(bottom(bar)*h)-y)
            start = max(0, round(bar['y']*h)-y)
            band = crop.crop((0,start,crop.width,stop))
            if stop>start:
                if level_heading:
                    band = level_heading_background(band)
                else:
                    if np.median(np.asarray(band))<135:
                        band = ImageOps.invert(band)
                    band = ImageOps.autocontrast(band)
                crop.paste(band,(0,start))
        if contrast:
            crop = ImageOps.autocontrast(crop)
        if scale!=1:
            crop = crop.resize((crop.width*scale,crop.height*scale),Image.Resampling.LANCZOS)
        padding = 12
        crop = ImageOps.expand(crop,border=padding,fill=255)
        source = io.BytesIO()
        crop.save(source,format='PNG')
        start = time.monotonic()
        try:
            with TemporaryFile() as output:
                segmentation = segmentation or ('10' if alphabet else '6' if bar else '7')
                symbols = ['-c',f'tessedit_char_whitelist={alphabet}'] if alphabet else []
                subprocess.run(['tesseract','stdin','stdout','-l','eng+por','--dpi','200',
                                '--psm',segmentation,*symbols,'tsv'],input=source.getvalue(),
                                     stdout=output,stderr=subprocess.DEVNULL,check=True,
                                     env={'PATH':os.defpath,'LC_ALL':'C.UTF-8','OMP_THREAD_LIMIT':'1'},preexec_fn=bounded_secondary,
                                     timeout=min(self.seconds,6))
                size = output.tell()
                if size>=MAX_TEXT:
                    return None, 'lettered_table_raster_read_unavailable'
                output.seek(0)
                raw = output.read(size)
                words=[]
                for row in csv.DictReader(io.StringIO(raw.decode('utf8')),delimiter='\t',quoting=csv.QUOTE_NONE):
                    if row['level']!='5' or not row['text'].strip():
                        continue
                    left,top,width,height = (int(row[key]) for key in ('left','top','width','height'))
                    lo,hi = x+(left-padding)/scale,y+(top-padding)/scale
                    if word_box:=locations.box([(lo/w,hi/h),((lo+width/scale)/w,(hi+height/scale)/h)]):
                        words.append((row['text'].strip(),word_box))
                return (words,sha256(raw).hexdigest()), None
        except (OSError,subprocess.SubprocessError,ValueError,KeyError):
            return None, 'lettered_table_raster_read_unavailable'
        finally:
            self.seconds -= time.monotonic()-start


def scan_bar(pixels, heading):
    """Find solid contrasting ink to both sides of the title, then confirm its edges."""
    h,w = pixels.shape
    x,y = round((heading['x']+heading['width']/2)*w),round(heading['y']*h)
    depth = max(4, round(heading['height']*h))
    if y<depth or bottom(heading)+2*depth/h>=1 or not 0<x<w:
        return None
    rows = (y-depth//3,y+depth//2,y+depth+depth//3)
    dark = (pixels[list(rows)]<205).sum(axis=0)>=2
    # Fill narrow lettering and scan-noise gaps in the middle row of the bar.
    edges = np.flatnonzero(np.diff(np.r_[False,dark,False]))
    runs = []
    for left,stop in zip(edges[::2],edges[1::2]):
        if runs and left-runs[-1][1]<.027*w:
            runs[-1][1] = stop
        else:
            runs.append([left,stop])
    cover = next(((lo,hi) for lo,hi in runs if lo<=x<hi),None)
    if not cover:
        return None
    left,stop = cover
    if stop-left<.23*w or left/w>heading['x'] or stop/w<right(heading):
        return None
    y1,y2 = max(0,y-3*depth),min(h,y+4*depth)
    band = (pixels[y1:y2,left:stop]<205).mean(axis=1)>=.70
    changes = np.flatnonzero(np.diff(np.r_[False,band,False]))
    for top,base in zip(changes[::2]+y1,changes[1::2]+y1):
        if (top>y1 and base<y2 and top<=y and base>=round(bottom(heading)*h)
                and depth<=base-top<=4*depth):
            return locations.box([(float(left)/w,float(top)/h),(float(stop)/w,float(base)/h)])
    return None


def panel_line(line, bar):
    return [(word,box) for word,box in line if box['x']<right(bar) and right(box)>bar['x']]


def visible_cell(words, target):
    """One visible word sequence in the source region, with no overlapping rival."""
    b = bounds(target)
    x_pad = min(.012,b['height']*.68)
    y_pad = b['height']*.42
    selected = [(word,box) for word,box in words if
                b['x']-x_pad<=box['x']+box['width']/2<=right(b)+x_pad and
                b['y']-y_pad<=center((word,box))<=bottom(b)+y_pad]
    return quote(sorted(selected,key=lambda item:item[1]['x']))


def same_glyph_cell(words, target):
    return normalized_ocr(visible_cell(words,target))==normalized_ocr(quote(target))


def normalized_ocr(text):
    # Normalize equivalent printed primes. Keep actual letters, accents and grade punctuation.
    return text.translate(str.maketrans({'’':"'",'′':"'",'−':'-','–':'-','—':'-'})).casefold()


def scan_context(page, measured, budget, pattern=SCAN_SECTOR):
    """Require a labeled heading and its visible, spatially matching printing."""
    candidates = [(match,parts) for line in measured for parts in separated(line)
                  if (match:=re.fullmatch(pattern,quote(parts),re.I)) and bounds(parts)['y']<.35]
    if len(candidates)!=1:
        return None, bool(candidates)
    match, parts = candidates[0]
    box = bounds(parts)
    region = locations.box([(box['x']-.012,box['y']-box['height']*.6),
                           (right(box)+.012,bottom(box)+box['height']*.6)])
    image = rendered_page(page)
    visual,_ = budget.read(image,region) if image else (None,None)
    if not visual or not same_glyph_cell(visual[0],parts) or semantics.placeholder(match[1]):
        return None, True
    return {'name':match[1].strip(),'quote':quote(parts),'region':box,'imageSha256':page['image_blob'],
            'visualReadingSha256':visual[1]}, True


def scan_rows(measured, bar, start, end):
    body = []
    last = bottom(bar)
    for i in range(start+1,end):
        line = panel_line(measured[i],bar)
        if not line:
            continue
        row = bounds(line)
        if row['y']<bottom(bar):
            continue
        if row['y']-last>max(.04,3.8*row['height']):
            break
        lead = line[0]
        row_shaped = len(line)>=3 and lead[1]['x']<=bar['x']+.32*bar['width'] and GRADE.fullmatch(line[-1][0])
        if not re.fullmatch(SCAN_LABEL,lead[0],re.I) and not row_shaped:
            continue
        body.append((i,line))
        last = bottom(row)
        if len(body)>MAX_ROWS:
            break
    return body


def scan_columns(body, bar, visible=None):
    """Find agreed label/name starts and a visibly separated, aligned grade column."""
    if not body or label(body[0][1][0][0])!='A':
        return None
    lead = body[0][1][0][1]['x']
    if lead>bar['x']+.32*bar['width']:
        return None
    graded = [row for _,row in body if len(row)>=3 and abs(row[0][1]['x']-lead)<=.016
              and re.fullmatch(SCAN_LABEL,row[0][0],re.I) and GRADE.fullmatch(row[-1][0])
              and row[1][1]['x']-right(row[0][1])>.012 and row[-1][1]['x']-right(row[-2][1])>.022
              and bar['x']<=row[0][1]['x'] and right(row[-1][1])<=right(bar)
              and (visible is None or same_glyph_cell(visible,row[-1:]))]
    matches=[]
    for alignment in (lambda box:box['x'],right):
        for row in graded:
            peers = [other for other in graded if abs(other[1][1]['x']-row[1][1]['x'])<=.012
                     and abs(alignment(other[-1][1])-alignment(row[-1][1]))<=.012]
            support = len({label(peer[0][0]) for peer in peers})
            if support>=2:
                matches.append((support,peers,alignment))
    if not matches:
        return None
    support, peers, alignment = max(matches,key=lambda match:match[0])
    if any(count==support and group!=peers for count,group,_ in matches):
        return None
    return (lead,median(row[1][1]['x'] for row in peers),min(row[-1][1]['x'] for row in peers),
            alignment,median(alignment(row[-1][1]) for row in peers))


def scan_entries(body, panel, bar, column, visible, image, budget):
    lead,name_x,grade_left,grade_alignment,grade_x = column
    seen = Counter(label(line[0][0]) for _,line in body)
    previous = ''
    holds, entries = [], []
    for _,line in body[:MAX_ROWS]:
        printed = line[0][0]
        number = label(printed)
        def held(code,**extra):
            return {'code':code,'rock':panel['rock'],'number':printed,'heading':panel['heading'],
                    'header':panel['header'],'quote':quote(line)[:500],'region':bounds(line),**extra}
        if len(quote(line))>500:
            holds.append(held('lettered_table_row_text_limit'))
            continue
        tail = [word for word in line[1:] if word[1]['x']>=grade_left-.014]
        name = [word for word in line[1:] if right(word[1])<grade_left-.014]
        aligned = (len(name)+len(tail)==len(line)-1 and name and abs(name[0][1]['x']-name_x)<=.013 and
                   abs(line[0][1]['x']-lead)<=.016 and line[0][1]['x']>=bar['x'] and right(line[-1][1])<=right(bar))
        if not aligned or not re.fullmatch(SCAN_LABEL,printed,re.I) or number<=previous or seen[number]>1:
            holds.append(held('lettered_table_row_alignment_unverified'))
            continue
        previous = number
        visual_label = visible_cell(visible,line[:1])
        label_receipt = {}
        if normalized_ocr(visual_label)!=normalized_ocr(printed) and not re.fullmatch(SCAN_LABEL,visual_label,re.I):
            b = line[0][1]
            margin = .24*b['height']
            region = locations.box([(max(bar['x'],b['x']-margin),b['y']-margin),
                                   (right(b)+margin,bottom(b)+margin)])
            reread,_ = budget.read(image,region,alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ.'")
            if reread:
                visual_label = visible_cell(reread[0],line[:1])
                label_receipt['labelReadingSha256'] = reread[1]
        if (not any(c.isalpha() for c in quote(name)) or GRADE.fullmatch(quote(name)) or semantics.placeholder(quote(name)) or
                normalized_ocr(visual_label)!=normalized_ocr(printed) or not same_glyph_cell(visible,name)):
            holds.append(held('lettered_table_raster_row_disagrees'))
            continue
        issue = None
        grade = (len(tail)==1 and GRADE.fullmatch(tail[0][0]) and
                 abs(grade_alignment(tail[0][1])-grade_x)<=.013 and same_glyph_cell(visible,tail))
        selected = {'label':line[:1],'name':name}
        if grade:
            selected['grade'] = tail
        else:
            observed = [word for word,box in visible if abs(grade_alignment(box)-grade_x)<=.013 and
                        abs(center((word,box))-center(line[0]))<=line[0][1]['height']*.55]
            issue = held('lettered_table_grade_unverified',embeddedGrade=quote(tail) or None,
                         rasterGrade=' '.join(observed) or None)
            holds.append(issue)
        row = [word for cell in selected.values() for word in cell]
        entries.append({'number':number,'printedNumber':printed,'header':quote(row),'name':quote(name),
                        'grade':quote(tail) if grade else None,'description':None,'quality':None,'variants':[],
                        'rowRegion':bounds(row),'cells':{key:{'text':quote(cell),'region':bounds(cell)} for key,cell in selected.items()},
                        'fieldHolds':[issue] if issue else [],**label_receipt})
    if len(body)>MAX_ROWS:
        holds.append({'code':'lettered_table_row_limit','rock':panel['rock'],'region':bar})
    return entries,holds


def scan_panels(page, measured, budget, occupied):
    """Read only numbered tables backed by a visible scanned panel and verified local cells."""
    if not scan_backed(page):
        return [],[],set()
    heads = [(i,match,part) for i,line in enumerate(measured) if i not in occupied for part in separated(line)
             if (match:=re.fullmatch(SCAN_HEADING,quote(part),re.I))]
    if not heads:
        return [],[],set()
    image = rendered_page(page)
    if not image:
        i,match,part = heads[0]
        return [],[{'code':'lettered_table_raster_source_unavailable','rock':match[1],'region':bounds(part)}],{i}
    pixels = np.asarray(image)
    located = [(i,match,part,bar) for i,match,part in heads if (bar:=scan_bar(pixels,bounds(part)))]
    panels, holds, consumed = [], [], set()
    for i,match,part,bar in located[:SCAN_PANEL_LIMIT]:
        def held(code):
            return {'code':code,'rock':match[1],'heading':quote(part),'region':bar}
        # Side-by-side panels have separate horizontal scopes, even on one baseline.
        end = next((j for j,_,_,other in located if j>i and other['x']<right(bar) and right(other)>bar['x']),len(measured))
        body = scan_rows(measured,bar,i,end)
        if not body:
            if not quote(part)[0].isdigit():
                holds.append(held('lettered_table_no_readable_rows'))
                consumed.add(i)
            continue
        consumed.update((i,*(j for j,_ in body)))
        preceding = [panel_line(line,bar) for line in measured[max(0,i-3):i]]
        if any(line and bottom(bar)-bottom(bounds(line))<.13 and re.fullmatch(SCAN_DECOY,quote(line),re.I) for line in preceding):
            holds.append(held('lettered_table_non_climb_graphic'))
            continue
        if (quote(panel_line(measured[i],bar))!=quote(part) or any(j in occupied for j,_ in body) or
                not (column:=scan_columns(body,bar))):
            holds.append(held('lettered_table_ambiguous_columns'))
            continue
        region = locations.box([(bar['x'],bar['y']), (right(bar),bottom(bounds(body[min(len(body),MAX_ROWS)-1][1]))+.012)])
        visual, error = budget.read(image,region,bar=bar)
        heading_visual = visual
        if visual and not same_glyph_cell(visual[0],part) and len(part)==1:
            # A centered identifier in its own band can be ignored by table OCR.
            heading = bounds(part)
            margin = .24*heading['height']
            title_region = locations.box([(max(bar['x'],heading['x']-margin),max(bar['y'],heading['y']-margin)),
                (min(right(bar),right(heading)+margin),min(bottom(bar),bottom(heading)+margin))])
            heading_visual,error = budget.read(image,title_region,bar=bar,alphabet='0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ')
        if not heading_visual or not same_glyph_cell(heading_visual[0],part):
            holds.append(held(error or 'lettered_table_raster_heading_disagrees'))
            continue
        if not (column:=scan_columns(body,bar,visible=visual[0])):
            holds.append(held('lettered_table_raster_columns_unverified'))
            continue
        header = {'text':quote(part),'region':bar}
        panel = {'rock':match[1].upper(),'printedRock':match[1],'rockName':match[2],'heading':quote(part),
                 'headingRegion':bounds(part),'header':header,'layout':SCAN_LAYOUT,'panelRegion':region,
                 'visualReadingSha256':visual[1],'headingReadingSha256':heading_visual[1]}
        panel['entries'], row_holds = scan_entries(body,panel,bar,column,visual[0],image,budget)
        panels.append(panel)
        holds.extend(row_holds)
    if len(located)>SCAN_PANEL_LIMIT:
        i,match,_,bar = located[SCAN_PANEL_LIMIT]
        holds.append({'code':'lettered_table_scan_panel_limit','rock':match[1],'region':bar})
        consumed.add(i)
    duplicates = Counter((panel['rock'],entry['number']) for panel in panels for entry in panel['entries'])
    for panel in panels:
        unique=[]
        for entry in panel['entries']:
            if duplicates[panel['rock'],entry['number']]>1:
                holds.append({'code':'lettered_table_duplicate_label','rock':panel['rock'],'number':entry['printedNumber'],
                              'heading':panel['heading'],'header':panel['header'],'quote':entry['header'],'region':entry['rowRegion']})
            else:
                unique.append(entry)
        panel['entries'] = unique
    return panels,holds,consumed


def chromatic_bands(image):
    """Find horizontal colored strips. Text and row geometry decide their role."""
    small = image.copy()
    small.thumbnail((600,600))
    pixels = np.asarray(small)
    height,width = pixels.shape[:2]
    saturation = pixels.max(axis=2)-pixels.min(axis=2)
    colored = np.uint8((saturation>=45) & (pixels.min(axis=2)<170))
    kernel = np.ones((max(2,round(height*.006)),max(2,round(width*.09))),np.uint8)
    strips = cv2.morphologyEx(colored,cv2.MORPH_OPEN,kernel)
    _,_,statistics,_ = cv2.connectedComponentsWithStats(strips)
    bands=[]
    for x,y,w,h,area in statistics[1:]:
        if not (w>=.15*width and .012*height<h<.053*height and w>5*h and area>=.68*w*h):
            continue
        # A photograph can contain a horizontal color band. Keep the typography
        # test separate, and require a compact left edge and a fading right side.
        strip = saturation[y:y+h,x:x+w]
        core = max(1,w//5)
        strong = float(np.median(strip[:,:core]))
        pale = float(np.median(strip[:,-core:]))
        if strong>=pale+20 and strong>=63:
            bands.append((strong-pale,locations.box([(float(x)/width,float(y)/height),
                                                   (float(x+w)/width,float(y+h)/height)])))
    return [band for _,band in sorted(bands,key=lambda item:(-item[0],item[1]['y'],item[1]['x']))]


def words_in_line(words, y, tolerance, left, stop):
    return sorted(((word,box) for word,box in words if left<=box['x']<stop and abs(center((word,box))-y)<=tolerance),
                  key=lambda word:word[1]['x'])


def star_region(image, box, y, height):
    w,h = image.size
    region = locations.box([(box['x']-.002,y-.73*height),(right(box)+.004,y+.73*height)])
    crop = np.asarray(image.crop(tuple(round(p) for p in (region['x']*w,region['y']*h,right(region)*w,bottom(region)*h))))
    if min(crop.shape)<6:
        return None
    _,ink = cv2.threshold(crop,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
    contours,_ = cv2.findContours(ink,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    shape = max(contours,key=cv2.contourArea)
    x,top,width,height = cv2.boundingRect(shape)
    if not (.7<=width/height<=1.5 and .24<=cv2.contourArea(shape)/(width*height)<=.66):
        return None
    tolerance = .025*cv2.arcLength(shape,True)
    if len(cv2.approxPolyDP(cv2.convexHull(shape),tolerance,True))==5 and 9<=len(cv2.approxPolyDP(shape,tolerance,True))<=12:
        return locations.box([(region['x']+x/w,region['y']+top/h),(region['x']+(x+width)/w,region['y']+(top+height)/h)])
    return None


def separate_marks(line, image, y, height):
    name = list(line)
    marks = []
    while name:
        text,box = name[-1]
        stripped = text.rstrip(TABLE_MARKS)
        shape = star_region(image,box,y,height) if len(name)>1 and len(text)==1 else None
        if stripped==text and not shape:
            break
        marks.append(shape or box)
        name.pop()
        if stripped and not shape:
            name.append((stripped,box))
            break
    return name,marks


def corroborate_name(first, second, image, y, height):
    a, left_marks = separate_marks(first,image,y,height)
    b, right_marks = separate_marks(second,image,y,height)
    if not a or not b:
        return None,[]
    # A printer's star sometimes looks like a letter in OCR. An explicit star
    # in the other reading must occupy that same trailing position.
    for words,markers in ((a,right_marks),(b,left_marks)):
        text,region = words[-1]
        if len(words)>1 and markers and len(text)<=1 and any(
                abs(marker['x']-region['x'])<=.012 for marker in markers):
            words.pop()
    a_text,b_text = normalized_ocr(quote(a)),normalized_ocr(quote(b))
    marks = left_marks or right_marks
    if a_text==b_text:
        return a,marks
    if a_text.replace(' ','')!=b_text.replace(' ',''):
        return None,marks
    split = max((a,b),key=len)
    if all(next_word[1]['x']-right(word[1])>=.16*min(word[1]['height'],next_word[1]['height'])
           for word,next_word in zip(split,split[1:])):
        return split,marks
    return None,marks


def fading_grade(image, budget, whole, column, x, y, height, outer):
    grade_scope = locations.box([(x-.009,y-height*1.07),(min(outer,x+.038),y+height*1.07)])
    def value(words):
        candidates = words_in_line(words,y,height*.54,x-.014,min(outer,x+.044))
        return candidates if len(candidates)==1 and GRADE.fullmatch(candidates[0][0]) else []
    first, second = value(whole),value(column)
    if first and second:
        return (second if normalized_ocr(quote(first))==normalized_ocr(quote(second)) else []),grade_scope,None
    if first or second:
        checked,_ = budget.read(image,grade_scope,segmentation='6',contrast=True,scale=2)
        if checked and (last:=value(checked[0])) and normalized_ocr(quote(last))==normalized_ocr(quote(first or second)):
            return last,grade_scope,checked[1]
    return [],grade_scope,None


def shares_label_column(image, anchor, leading):
    box = anchor[1]
    centres = [peer[1]['x'] for peer in leading]
    em = median([peer[1]['height'] for peer in leading])*image.height/image.width
    left = abs(box['x']-median(centres))
    if left<=max(3/image.width,.50*em):
        return True
    # A proportionally inset glyph can share the trailing edge when the
    # punctuation also agrees. A displaced label cannot define its own axis.
    trailing = [right(peer[1]) for peer in leading if peer[0][-1].isalpha()==anchor[0][-1].isalpha()]
    return (len(trailing)>=2 and left<=.65*em and
            abs(right(box)-median(trailing))<=max(3/image.width,.26*em))


def fading_rows(image, budget, band, body, primary, labels, grades, grade_x):
    left = band['x']-.008
    letter_stop = band['x']+.033
    anchors = sorted((item for item in labels if left<=item[1]['x']<letter_stop and
                      body['y']<=center(item)<bottom(body) and re.fullmatch(SCAN_LABEL,item[0],re.I)),key=center)
    if not anchors or label(anchors[0][0])!='A':
        return [],[]
    peers = []
    for peer in anchors[:MAX_ROWS]:
        y = center(peer)
        name = words_in_line(labels,y,peer[1]['height']*.57,right(peer[1]),grade_x-.016)
        independent = words_in_line(primary,y,peer[1]['height']*.57,left,grade_x-.016)
        if name and any(c.isalpha() for c in quote(name)) and same_glyph_cell(independent,[peer]):
            peers.append(peer)
    leading = (peers if len(peers)>=2 else anchors)[:3]
    entries, holds, previous, prior = [],[],bottom(band),''
    for anchor in anchors[:MAX_ROWS]:
        printed,box = anchor
        y,height = center((printed,box)),box['height']
        if y-previous>max(.036,3.8*height):
            break
        previous = y
        number = label(printed)
        label_x = right(box)+.004
        name_stop = grade_x-.016
        name_scope = locations.box([(left,y-height*1.09),(grade_x-.012,y+height*1.09)])
        measured = words_in_line(primary,y,height*.57,left,name_stop)
        second = words_in_line(labels,y,height*.57,left,name_stop)
        def held(code,region,**details):
            return {'code':code,'number':printed,'region':region,**details}
        if number<=prior or not second or second[0][0]!=printed:
            holds.append(held('lettered_table_row_alignment_unverified',name_scope,quote=quote(second)))
            continue
        shares_column = len(leading)>=2 and shares_label_column(image,anchor,leading)
        if not shares_column and anchor is anchors[0]:
            # A one-row panel can still use the independently checked first
            # cell beside the physical strip. It cannot admit later outliers.
            shares_column = box['x']-band['x']<=.80*height*image.height/image.width
        if not shares_column:
            holds.append(held('lettered_table_label_column_unverified',name_scope,quote=quote(second)[:500]))
            continue
        label_agrees = bool(measured and same_glyph_cell(measured,second[:1]))
        name,markers = corroborate_name(second[1:],[word for word in measured if word[1]['x']>=label_x],image,y,height)
        if not label_agrees or not name:
            # A bounded row read can resolve a merged word or broken letter in
            # the full-column OCR. It still has to agree with the label column.
            check,_ = budget.read(image,name_scope,segmentation='7',contrast=True,scale=2)
            local = words_in_line(check[0],y,height*.58,left,grade_x-.012) if check else []
            if local and same_glyph_cell(local,second[:1]):
                name,markers = corroborate_name(second[1:],local[1:],image,y,height)
                label_agrees = bool(name)
        else:
            check = None
        if (not label_agrees or not name or not any(c.isalpha() for c in quote(name)) or
                GRADE.fullmatch(quote(name)) or semantics.placeholder(quote(name)) or len(quote(name))>350):
            holds.append(held('lettered_table_raster_row_disagrees',name_scope,quote=quote(second)[:500]))
            continue
        prior=number
        grade,grade_scope,grade_read = fading_grade(image,budget,primary,grades,grade_x,y,height,right(body))
        issue = None if grade else held('lettered_table_grade_unverified',grade_scope)
        if issue:
            holds.append(issue)
        selected = {'label':[(printed,box)],'name':name}
        if grade:
            selected['grade'] = grade
        row = [word for cell in selected.values() for word in cell]
        proof = {'fieldReadingSha256':{**({'name':check[1]} if check else {}),**({'grade':grade_read} if grade_read else {})}}
        if markers:
            proof['ancillaryRegions'] = markers
        entries.append({'number':number,'printedNumber':printed,'header':quote(row),'name':quote(name),
                        'grade':quote(grade) if grade else None,'description':None,'quality':None,'variants':[],
                        'rowRegion':bounds(row),'cells':{key:{'text':quote(cell),'region':bounds(cell)} for key,cell in selected.items()},
                        'fieldHolds':[issue] if issue else [],'rasterProof':proof})
    for text,box in labels:
        y = center((text,box))
        if not (left<=box['x']<letter_stop and body['y']<=y<=previous+.04 and len(text)<=2):
            continue
        if any(abs(y-center(anchor))<=box['height']*.68 for anchor in anchors):
            continue
        nearby = words_in_line(labels,y,box['height']*.65,letter_stop,grade_x-.015)
        if nearby and any(c.isalpha() for c in quote(nearby)):
            holds.append({'code':'lettered_table_label_unverified','region':bounds([(text,box),*nearby]),
                          'quote':quote([(text,box),*nearby])[:500]})
    return entries,holds


def heading_ink(image, digits, region):
    """Measure aligned glyphs and the end of the identifier in native pixels."""
    w,h = image.size
    left,top = round(region['x']*w),round(region['y']*h)
    sample = np.asarray(image.crop((left,top,round(right(region)*w),round(bottom(region)*h))),dtype=np.int16)
    y = round(digits['y']*h)-top
    base = round(bottom(digits)*h)-top
    em = base-y
    x = round(digits['x']*w)-left
    end = round(right(digits)*w)-left
    if em<6 or end<=x or sample.shape[1]-end<max(2,round(.16*em)):
        return None
    background = np.concatenate((sample[:max(0,y-1)],sample[base+1:]),axis=0)
    if len(background)<3:
        return None
    change = sample-np.median(background,axis=0)
    inside = change[max(0,y):base,x:end]
    if not inside.size:
        return None
    light,dark = np.percentile(inside,[85,15])
    if -dark>light:
        change,light = -change,-dark
    if light<9:
        return None
    mask = np.uint8(change>=max(7,light*.24))
    _,_,stats,_ = cv2.connectedComponentsWithStats(mask)
    glyphs = []
    for gx,gy,gw,gh,area in stats[1:]:
        if (max(2,.13*em)<=gw and .54*em<=gh<=1.28*em and .13*gw*gh<=area and
                abs(gy+gh-base)<=.27*em and abs(gy-y)<=.43*em):
            glyphs.append((int(gx),int(gx+gw)))
    glyphs.sort()
    enclosed = [(a,b) for a,b in glyphs if x-.2*em<=a and b<=end+.22*em]
    if (not enclosed or enclosed[-1][1]<end-.36*em or
            any(b>end+.22*em and a<end+1.4*em for a,b in glyphs) or
            any(a-b>.63*em for (_,b),(a,_) in zip(enclosed,enclosed[1:]))):
        return None
    return len(enclosed),sha256(mask.tobytes()).hexdigest()


def level_heading_background(band):
    """Make a faded strip locally uniform without changing the source geometry."""
    pixels = np.asarray(band,dtype=np.int16)
    padding = max(1,pixels.shape[0]//6)
    background = np.median(np.concatenate((pixels[:padding],pixels[-padding:]),axis=0),axis=0)
    contrast = pixels-background
    if np.median(background[:max(1,len(background)//3)])>=150:
        contrast = -contrast
    ink = np.uint8(np.clip(4*(contrast-5),0,255))
    _,components,stats,_ = cv2.connectedComponentsWithStats(np.uint8(ink>20))
    # This OCR retry may ignore isolated flecks, but the acceptance check
    # still measures every potentially glyph-sized mark on the original.
    low = stats[:,cv2.CC_STAT_HEIGHT]<.24*pixels.shape[0]
    low[0] = False
    ink[low[components]] = 0
    return Image.fromarray(255-ink)


def fading_title(image, band, budget, neighbour):
    # Read a whole line past the usual scout edge, within the physical strip
    # and before a neighboring title. The small extra margin is for the fade.
    stop = min(neighbour, right(band)+.018, band['x']+.235)
    scope = locations.box([(band['x'],band['y']),(stop,bottom(band))])
    def read(flat=False):
        result,error = budget.read(image,scope,bar=band,segmentation='7',scale=2,level_heading=flat)
        words = sorted(result[0],key=lambda item:item[1]['x']) if result else []
        while words and not words[0][0].strip('|!¡[ '):
            words.pop(0)
        return result,words,error
    def named(words):
        return words and re.fullmatch(r'Boulder|Bloc|Bloco|Bloque',words[0][0].lstrip('|!¡[ '),re.I)
    reading,words,error = read()
    heading = quote(words[:2]).lstrip('|!¡[ ')
    match = re.fullmatch(FADING_TITLE,heading,re.I)
    possible_title = not words or words[0][0].lstrip('|!¡[ ').lower().startswith(('bo','bl'))
    if not match and possible_title and not error:
        normalized,normalized_words,_ = read(flat=True)
        candidate = quote(normalized_words[:2]).lstrip('|!¡[ ')
        if alternative:=re.fullmatch(FADING_TITLE,candidate,re.I):
            reading,words,heading,match = normalized,normalized_words,candidate,alternative
    if not reading:
        return None,{'code':error,'region':scope}
    if not named(words):
        return None,None
    held = {'code':'lettered_table_physical_heading_unresolved','region':scope,'quote':quote(words)[:120]}
    if not match:
        return None,held
    digits = words[1][1]
    em = digits['height']*image.height/image.width
    if any(re.fullmatch(r'[0-9]+|[A-Z]',text,re.I) and box['x']-right(digits)<1.4*em for text,box in words[2:]):
        return None,held
    identifier = locations.box([(max(right(words[0][1]),digits['x']-.25*em),band['y']),
                                (min(stop,right(digits)+1.4*em),bottom(band))])
    native = heading_ink(image,digits,identifier)
    if not native:
        return None,held
    count,ink_sha = native
    alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
    checked,_ = budget.read(image,identifier,bar=band,segmentation='7',scale=2,alphabet=alphabet)
    agrees = checked and len(checked[0])==1 and same_glyph_cell(checked[0],words[1:2])
    if count>len(match[1]) or count<len(match[1]) and not agrees:
        return None,held
    return {'rock':match[1].upper(),'printedRock':match[1],'rockName':None,'heading':heading,
            'headingRegion':bounds(words[:2]),'header':{'text':heading,'region':band},'layout':FADING_LAYOUT,
            'headingReadingSha256':reading[1],'headingInkSha256':ink_sha,'headingIdentifierRegion':identifier,
            **({'headingIdentifierReadingSha256':checked[1]} if checked else {})},None


def read_fading_tables(image, budget):
    """Read printed numbered tables even when the embedded text is unusable."""
    bands = chromatic_bands(image)
    if not bands:
        return [],[]
    gray = image.convert('L')
    groups, holds = [],[]
    for band in bands[:SCAN_PANEL_LIMIT*2]:
        neighbour = min((other['x'] for other in bands if other['x']>band['x']+.12 and
                         other['y']<bottom(band) and band['y']<bottom(other)),default=1.)
        table,hold = fading_title(gray,band,budget,neighbour)
        if hold:
            holds.append(hold)
        if not table and (not hold or hold['code']!='lettered_table_physical_heading_unresolved'):
            continue
        group = next((items for items in groups if abs(items[0][0]['x']-band['x'])<=.018),None)
        if group is None:
            group=[]
            groups.append(group)
        group.append((band,table))
    if len(bands)>SCAN_PANEL_LIMIT*2:
        holds.append({'code':'lettered_table_scan_panel_limit','region':bands[SCAN_PANEL_LIMIT*2]})
    panels=[]
    for group in groups:
        group.sort(key=lambda item:item[0]['y'])
        if not any(table for _,table in group):
            continue
        first,last = group[0][0],group[-1][0]
        end = min(.985,bottom(last)+.235)
        left = first['x']-.012
        neighbour = min((band['x']-.008 for other in groups if other is not group for band,_ in other
                         if band['x']>first['x']+.12 and band['y']>=first['y']-.04 and band['y']<end),default=.99)
        stop = min(neighbour,first['x']+max(.42,1.15*max(item['width'] for item,_ in group)))
        envelope = locations.box([(left,bottom(first)),(stop,end)])
        full,error = budget.read(gray,envelope,segmentation='11')
        if not full:
            holds.append({'code':error,'region':envelope})
            continue
        grade_words = [word for word in full[0] if word[1]['x']>=first['x']+.095 and GRADE.fullmatch(word[0])]
        align = []
        for word in grade_words:
            nearby = [other[1]['x'] for other in grade_words if abs(word[1]['x']-other[1]['x'])<=.011]
            if len(nearby)>=2:
                align.append((len(nearby),median(nearby)))
        if not align:
            holds.append({'code':'lettered_table_raster_columns_unverified','region':envelope})
            continue
        count,grade_x = max(align)
        if any(n==count and abs(x-grade_x)>.018 for n,x in align):
            holds.append({'code':'lettered_table_ambiguous_columns','region':envelope})
            continue
        local_last = [box for _,box in full[0] if last['x']-.01<=box['x']<=last['x']+.033 and
                      bottom(last)<=box['y'] and .007<=box['height']<=.05]
        field_end = min(end,max(bottom(box)+2*box['height'] for box in local_last)) if local_last else end
        name_region = locations.box([(first['x']-.008,envelope['y']),(grade_x-.010,field_end)])
        grade_region = locations.box([(grade_x-.016,envelope['y']),(min(stop,grade_x+.053),end)])
        names,name_error = budget.read(gray,name_region,segmentation='6',scale=2,contrast=True)
        grades,grade_error = budget.read(gray,grade_region,segmentation='6',scale=2,contrast=True)
        if not names or not grades:
            holds.append({'code':name_error or grade_error,'region':envelope})
            continue
        for i,(band,table) in enumerate(group):
            if not table:
                continue
            last_row = group[i+1][0]['y'] if i+1<len(group) else end
            body = locations.box([(left,bottom(band)),(stop,last_row)])
            if not body:
                continue
            entries,row_holds = fading_rows(gray,budget,band,body,full[0],names[0],grades[0],grade_x)
            if entries:
                table.update(entries=entries,panelRegion=locations.union([band,body]),visualReadingSha256=full[1],
                             tableColumnReadings={'labelAndName':names[1],'grade':grades[1]})
                panels.append(table)
            if not entries and not row_holds:
                row_holds.append({'code':'lettered_table_no_readable_rows','region':body})
            holds.extend({**hold,'rock':table['rock'],'heading':table['heading']} for hold in row_holds)
    duplicates = Counter((panel['rock'],entry['number']) for panel in panels for entry in panel['entries'])
    for panel in panels:
        unique = []
        for entry in panel['entries']:
            if duplicates[panel['rock'],entry['number']]>1:
                holds.append({'code':'lettered_table_duplicate_label','rock':panel['rock'],'number':entry['printedNumber'],
                              'heading':panel['heading'],'quote':entry['header'],'region':entry['rowRegion']})
            else:
                unique.append(entry)
        panel['entries'] = unique
    return panels,holds


def panel_proof(panel):
    raster = panel.get('layout') in (SCAN_LAYOUT,FADING_LAYOUT)
    proof = {'heading':panel['heading'],'headingRegion':panel['headingRegion'],'header':panel['header'],
             'secondTextReading':'tesseract-panel' if raster else 'poppler-layout'}
    if raster:
        proof.update(sourceLayout=panel['layout'],panelRegion=panel['panelRegion'],visualReadingSha256=panel['visualReadingSha256'],
                     headingReadingSha256=panel['headingReadingSha256'])
        if 'tableColumnReadings' in panel:
            proof['tableColumnReadings'] = panel['tableColumnReadings']
        if 'headingIdentifierReadingSha256' in panel:
            proof['headingIdentifierReadingSha256'] = panel['headingIdentifierReadingSha256']
        if 'headingInkSha256' in panel:
            proof['headingInkSha256'] = panel['headingInkSha256']
            proof['headingIdentifierRegion'] = panel['headingIdentifierRegion']
        if 'sectorEvidence' in panel:
            proof['sectorEvidence'] = panel['sectorEvidence']
    return proof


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
        proof={'method':LAYOUT,**panel_proof(panel),'pageTextSha256':page['blob']}
        cite=fact['citation']
        if node['kind']=='problem':
            proof.update(row=entry['header'],rowRegion=entry['rowRegion'],printedLabel=entry['printedNumber'])
            proof.update(entry.get('rasterProof',{}))
            if 'labelReadingSha256' in entry:
                proof['labelReadingSha256'] = entry['labelReadingSha256']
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
