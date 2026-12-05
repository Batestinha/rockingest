"""Explicit single-page route-development prose, as canonical cited history."""
from hashlib import sha256
from math import isfinite
from rockingest_engine.web_sector_reading import normalized


def observations(lines,bound):
    """Only directly authored row-link and unique complete single-page heading blocks.

    We retain all actual words as one DEVELOPMENT event, not dates or first
    ascent interpretations. Side-by-side text, crossed pages and ambiguous
    headings remain unasserted. The caller verified exact publisher bytes.
    """
    from website_linked_pitches import HEADING,OTHER,chapter_key
    positions=[(n,m) for n,line in enumerate(lines) if (m:=HEADING.fullmatch(line['text']))]
    for entry,proof in bound:
        indices=[i for i,(_,m) in enumerate(positions) if chapter_key(m[1],m[2])==chapter_key(entry['label'],entry['name'])]
        if len(indices)!=1:continue
        bi=indices[0];start=positions[bi][0];end=positions[bi+1][0] if bi+1<len(positions) else len(lines)
        markers=[i for i in range(start+1,end) if normalized(lines[i]['text']) in ('route development','história da via')]
        if not markers:continue  # not a claim of absent history
        scope={'routeIdentity':proof['routeIdentity'],'publisherLinks':proof['publisherLinks'],
               'catalogueCitations':proof['catalogueCitations'],'routeHeading':proof['heading'],
               'historyHeadings':[lines[i] for i in markers]}
        if proof['binding']!='direct_publisher_row_link':
            yield entry,{**scope,'code':'linked_history_direct_row_link_required'},False;continue
        if len(markers)!=1 or bi+1>=len(positions):
            yield entry,{**scope,'code':'linked_history_heading_extent_unverified'},False;continue
        mark=markers[0];header=lines[mark];body=lines[mark+1:end];page=header['page']
        if (not body or len(body)>32 or lines[end]['page']!=page or
                any(l['page']!=page or l['pageSizePoints']!=header['pageSizePoints'] or
                    HEADING.fullmatch(l['text']) or OTHER.match(l['text']) for l in body)):
            yield entry,{**scope,'code':'linked_history_page_extent_unverified'},False;continue
        # Reject crossing columns, overlapping lines, out-of-page coordinates.
        w,h=header['pageSizePoints'];prev_y=header['boxPoints'][3]
        for line in body:
            x,y,X,Y=line['boxPoints']
            if (not all(map(isfinite,(x,y,X,Y))) or not 0<=x<X<=w or not 0<=y<Y<=h or
                    y<prev_y-0.5):
                break
            prev_y=Y
        else:
            if prev_y<=lines[end]['boxPoints'][1]+0.5:
                text=' '.join(l['text'] for l in body)
                if 1<=len(text.encode('utf-16-le'))//2<=4000:
                    yield entry,{'field':'record_information','kind':'DEVELOPMENT','page':page,'text':text,
                                 'textSha256':sha256(text.encode()).hexdigest(),'heading':header,'lines':body,
                                 'routeHeading':proof['heading'],'nextHeading':lines[end],
                                 'routeIdentity':proof['routeIdentity'],'publisherLinks':proof['publisherLinks'],
                                 'catalogueCitations':proof['catalogueCitations']},True
                    continue
        yield entry,{**scope,'code':'linked_history_layout_or_text_unverified'},False


def blocks(lines,bound):
    for entry,reading,verified in observations(lines,bound):
        if verified:yield entry,reading
