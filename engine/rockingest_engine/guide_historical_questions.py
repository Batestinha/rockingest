"""Select original-bound historical visual questions from existing source observations."""
from collections import defaultdict
import re

FIELDS = ('legendRowForNumber','panelHeadingForNumber')
KIND = 'numbered-visual-scope'
MAX_AREAS = 8
MAX_QUESTIONS = 20
LABEL = re.compile(r"[0-9]{1,4}(?:[.’′'][0-9a-z]{0,4})?",re.I)


def number(value):
    return str(value) if type(value) in (str,int) and LABEL.fullmatch(str(value)) else None


def region(box,pixels):
    if (not isinstance(pixels,list) or len(pixels)!=2 or
            any(type(n) is not int or n<=0 for n in pixels) or not isinstance(box,list) or len(box)!=4 or
            any(type(v) not in (int,float) for v in box)):
        return None
    x,y,width,height=box
    w,h=pixels
    if 0<=x<width<=w and 0<=y<height<=h:
        return [x/w,y/h,width/w,height/h]
    return None


def observation(source,*,catalogue=None):
    """Keep placement hints only. OCR text, names and heading guesses stay out."""
    panels=source.get('panels') or ([source] if source.get('panelId') else [])
    pixels=source.get('pixels')
    frames={}
    for pane in panels:
        if not isinstance(pane,dict) or not isinstance(pane.get('panelId'),str) or not pane['panelId']:
            continue
        area=region(pane.get('panelBox'),pixels)
        key=region(pane.get('legendBox') or source.get('legendBox'),pixels)
        frames[pane['panelId']]=(area,key)
    printed=source.get('printedLegendRow') or source.get('printedKeyRow') or {}
    held=number(printed.get('number')) if isinstance(printed,dict) else None
    rows={held:region(printed.get('box'),pixels)} if held else {}
    known={n for value in (source.get('locatedNumbers') or ()) if (n:=number(value))}
    optical=number(source.get('number'))
    # A specific optical label may be held without a mapped catalogue subject.
    if optical and (source.get('numeral') or source.get('captionSource')):
        known.add(optical)
    if catalogue:
        known.add(catalogue)
    legend=region(source.get('legendBox'),pixels)
    return frames,rows,known,legend


def scopes(observations,captioned=()):
    if not observations:
        return (),False
    panels,per_number,row_boxes,legend_keys=defaultdict(list),defaultdict(set),defaultdict(list),[]
    located,set_catalogue=set(),set()
    number_areas=defaultdict(list)
    for frames,rows,known,key,catalogue in observations:
        for panel,areas in frames.items():
            panels[panel].append(areas)
        for label in rows:
            if rows[label]:
                row_boxes[label].append(rows[label])
            else:
                row_boxes.setdefault(label,[])  # A printed query can survive a missing box.
        if key:
            legend_keys.append(key)
        for label in known|rows.keys():
            if len(frames)==1:
                per_number[label].update(frames)
                number_areas[label].extend(frames.values())
        located.update(known-{catalogue})
        if catalogue:
            set_catalogue.add(catalogue)
    labels=set(row_boxes)|located|set_catalogue|set(captioned)
    ordered=sorted(labels,key=lambda label:(label not in row_boxes,label not in per_number,label))
    out=[]
    limited=len(ordered)>MAX_QUESTIONS
    for label in ordered[:MAX_QUESTIONS]:
        exact_panels=per_number[label]
        selected_panels=exact_panels or panels.keys()
        placements=number_areas[label] or [pair for panel in sorted(selected_panels) for pair in panels[panel]]
        candidate_areas=[area for pair in placements for area in pair if area]
        candidate_keys=[key for _,key in placements if key]
        basis=('held_printed_row' if label in row_boxes else 'located_number' if label in located else
               'catalogue_entry_bound_to_photo' if label in set_catalogue else 'numbered_caption_bound_to_photo')
        numbering='printed' if label in row_boxes or label in located else 'catalogue_or_caption'
        for field in sorted(FIELDS):
            if field=='legendRowForNumber':
                areas=row_boxes[label] or candidate_keys or legend_keys
            else:
                areas=candidate_areas or legend_keys
            distinct=sorted({tuple(area) for area in areas})
            if len(distinct)>MAX_AREAS:
                limited=True
                continue
            out.append((label,field,{'basis':basis,'numbering':numbering,'candidateAreas':[list(box) for box in distinct]}))
    return out,limited


def evidence(item):
    """Issue a second selector for the answer-free scope, alongside the image."""
    for row in item['accounting']:
        if row['field'] in FIELDS:
            yield {'kind':KIND,'field':row['field'],'slot':row['slot'],'number':row['subject']['number'],
                   'accountingKey':row['key'],'originalSha256':item['originalSha256'],**row['visualScope']}
