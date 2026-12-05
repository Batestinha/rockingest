"""Exact current acknowledged website grade conflict; no offers or writes."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from fastapi import HTTPException
from PIL import Image

from rockingest_guide_observer import grade_conflict as protocol,website_assessment as web
from . import guide_capture_accounting as accounting,guide_capture_coverage as capture, guide_capture_companions as companions
from . import guide_review_output
from .guide_physical_rock import gallery_key,local_panel
from .guide_proposal_semantics import located_caption_rows
from .guide_observer_evidence import preview
from .db import canonical,digest


def unique(choices):
    if len(choices)!=1:raise ValueError('grade_conflict_ambiguous_source')
    return choices[0]


def grade_of(item,label):
    return unique([c['text'] for c in item['cells'] if c['label']==label and c['status']=='captured'])


def block_spec(pair):
    return unique([s for s in pair[1] if s['kind']=='capture-block'])


def image_spec(pair):
    i=pair[0]
    if i['originalStatus']!='bound':raise ValueError('grade_conflict_photo_not_bound')
    return unique([s for s in pair[1] if s['kind']=='source-preview' and s.get('galleryProvenance')==i['originalProvenance']
                   and s.get('representation',{}).get('frame')=='full-original'])


def crop_bytes(raw,pixels,box):
    with Image.open(BytesIO(raw)) as image:
        if (list(image.size)!=pixels or image.width*image.height>40_000_000 or
            getattr(image,'n_frames',1)!=1 or len(box)!=4 or any(type(v) is not int for v in box) or
            not (0<=box[0]<box[2]<=image.width and 0<=box[1]<box[3]<=image.height) or
            (box[2]-box[0])*(box[3]-box[1])>2_000_000):
            raise ValueError('grade_conflict_crop_unverified')
        with BytesIO() as out:
            image.convert('RGB').crop(box).save(out,format='PNG')
            return out.getvalue()


def two_languages(pairs):
    return (len(pairs)==2 and {p[0]['locator']['language'] for p in pairs}=={'pt','en'} and
            len({p[0]['locator']['sourceUrl'] for p in pairs})==2)


def acknowledged(root,row,edition,hold):
    if not root or root['root'].get('id')!=row.get('climbId'):return None
    f=root['root']['fields'];p=guide_review_output.grade_projection(root['root'],edition)
    if (f.get('grade') is not None or f.get('name')!=row['name'] or
            not any(r.get('sourceId')==str(edition['source_id']) and r.get('subjectId')==row['subjectId'] for r in f.get('sources',[]))
            or p['gradeReadingsUnverified'] or not any(r['kind']=='unclear' and r['entryGrade']==hold['websiteTable']['reading'] and
                         r['printed']==hold['printedPhotoLegend']['text'] for r in p['gradeFindings'])):
        return None
    # Only already retained/cited source alternatives; this profile cannot
    # grant credit to an omitted source literal or replace an accepted grade.
    for kind in ('TABLE','PHOTO_CAPTION'):
        if not any(r['kind']==kind and r['text']==hold['websiteTable']['reading'] and r['evidenceIds']
                   for r in p['printedGradeReadings']):
            return None
    return {**guide_review_output.basis(root),'effectiveGrade':None}


def packet(edition,inventory,section,row,hold,owner,tables,galleries):
    name,number,place=(row[k] for k in ('name','number','place'))
    if hold['number']!=number or not owner:return None
    old=hold['printedPhotoLegend'];t=hold['websiteTable'];caps=hold['websiteCaptions']
    if not isinstance(old['grade'],str) or not old['grade'] or not isinstance(t['reading'],str) or not t['reading'] or old['grade']==t['reading']:return None
    view=unique([v for v in row['appearances'] if v.get('slot')==hold['slot'] and
                 v.get('originalSha256')==hold['originalSha256'] and (v.get('panel') or {}).get('panelId')==hold['panelId']])
    panel=local_panel(row,view,galleries,tables)
    if not panel:return None
    optical,image,source_rows=panel
    if optical['legend']['box']!=hold['sourcePixelBox'] or optical['legend']['name']!=name:return None
    if (old['grade'] not in old['text'] or not any(o.get('text')==old['text'] and o.get('grade')==old['grade'] and
                        o.get('name')==name and o.get('confidence',0)>=75 for o in old.get('opticalReadings',[]))):
        return None
    table_pairs=[unique(tables[accounting.native_key(c)]) for c in t['rows']]
    if not two_languages(table_pairs) or not {i['key'] for i,_ in source_rows}<={i['key'] for i,_ in table_pairs}:return None
    publisher={accounting.publisher_id(i['publisherRecord']) for i,_ in table_pairs}
    if len(publisher)!=1 or None in publisher:return None
    source_sector=next(iter(publisher))[1]
    for i,_ in table_pairs:
        if (i['place'],i['number'],i['name'],grade_of(i,'Grade'))!=(place,number,name,t['reading']):return None
    modern_pairs=[unique(galleries[gallery_key(c['source'])]) for c in caps]
    history_pairs=[unique(galleries[gallery_key(c['locator'])]) for c in optical['galleryPlacements']]
    if not two_languages(modern_pairs) or not two_languages(history_pairs):return None
    mitem=modern_pairs[0][0];hitem=history_pairs[0][0]
    if (mitem['originalSha256']==hitem['originalSha256'] or hitem['originalSha256']!=hold['originalSha256'] or
            mitem['slot']==hitem['slot'] or any(i['binding'][1]!=source_sector for i,_ in modern_pairs+history_pairs) or
            any(i['originalSha256']!=group[0][0]['originalSha256'] or i['slot']!=group[0][0]['slot'] or
                i['originalProvenance']!=group[0][0]['originalProvenance'] for group in (modern_pairs,history_pairs) for i,_ in group)):
        return None
    modes=[]
    for i,_ in table_pairs:
        modes.append(grade_of(i,'Type'))
    if len(set(modes))!=1:return None
    readings=[]
    for i,s in table_pairs:
        readings.append((protocol.TABLE,i,block_spec((i,s)),t['reading'],None))
    for (i,s),c in zip(modern_pairs,caps,strict=True):
        found=unique([r for r in located_caption_rows(i['caption']) if (r['label'],r['name'])==(number,name)])
        if (found['printedGrade']!=c['reading'] or c['reading']!=t['reading'] or c['slot']!=i['slot']):return None
        readings.append((protocol.CAPTION,i,block_spec((i,s)),found['printedGrade'],found['sourceQuote']))
    historical_image=image_spec(history_pairs[0]);modern_image=image_spec(modern_pairs[0])
    for group in (modern_pairs,history_pairs):
        for pair in group:image_spec(pair)
    raw=companions.reopen(historical_image['galleryProvenance'])
    if sha256(raw).hexdigest()!=hitem['originalSha256']:return None
    pixels=optical['pixels'];box=hold['sourcePixelBox'];crop=crop_bytes(raw,pixels,box)
    modern={'slot':mitem['slot'],'originalSha256':mitem['originalSha256']}
    history={'slot':hitem['slot'],'originalSha256':hitem['originalSha256'],'sourcePixelBox':box,
             'pixels':pixels,'cropPixels':[box[2]-box[0],box[3]-box[1]],'cropSha256':sha256(crop).hexdigest(),
             'panelId':hold['panelId']}
    parts=[*((role,i,s,literal,quote) for role,i,s,literal,quote in readings),
           (protocol.MODERN,mitem,modern_image,None,None),
           *((protocol.HIST_TEXT,i,block_spec((i,s)),None,None) for i,s in history_pairs),
           (protocol.HIST_FULL,hitem,historical_image,None,None),(protocol.HIST_CROP,hitem,historical_image,old['grade'],old['text'])]
    common={'contract':web.CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
            'editionSha256':edition['sha256'],'inventoryId':str(inventory),'section':section,'field':protocol.FIELD,
            'name':name,'number':number,'place':place}
    proof={'strategy':protocol.STRATEGY,'targetSubjectId':row['subjectId'],'acceptedOwner':owner,'modern':modern,
           'historical':history,'sourceType':modes[0]}
    question=digest([protocol.STRATEGY,common,proof,parts]);key=digest([protocol.STRATEGY,question])
    selectors=[];alternatives=[]
    for role,i,s,literal,quote in parts:
        kind=web.IMAGE if role in (protocol.MODERN,protocol.HIST_FULL,protocol.HIST_CROP) else web.TEXT
        selector={'kind':kind,'role':role,'page':None,'sha256':i['originalSha256'] if kind==web.IMAGE else i['locator']['sourceSha256'],
                  'gradeConflictItem':key,'archiveItemKey':i['key'],'archiveEvidenceId':digest([i['key'],s]),
                  'targetSubjectId':row['subjectId'],'questionKey':question}
        if role==protocol.HIST_CROP:selector['sourcePixelBox']=box
        selectors.append(selector)
        if literal is not None:
            alternatives.append({'evidenceId':digest([key,selector]),'role':role,'number':number,'name':name,'literal':literal,
                                 'quote':quote,'locator':i['locator']})
    proof['readings']=alternatives
    manifest={**common,'complete':True,'scopeSha256':question,'questionKey':question,'sourceProof':proof,
              'originalsSha256':digest(selectors),'originals':[{'id':digest([key,s]),**s} for s in selectors]}
    item={**common,'key':key,'kind':web.KIND,'targeted':True,'questionKey':question,'scopeSha256':question,
          'sourceSubjectId':row['subjectId'],'slot':history['slot'],'climbId':row['climbId'],
          'ownerReceipt':{k:owner[k] for k in ('payloadSha256','revision')}}
    return item,[*selectors,{'kind':web.MANIFEST,'role':'inspectionScope','page':None,'sha256':question,
                           'gradeConflictItem':key,'targetSubjectId':row['subjectId'],'questionKey':question}],manifest


def packets(db,edition,inventory,section,found,entries,target=None):
    if edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):return []
    from .source_appearances import project_climb_ids
    candidates=[dict(r) for r in entries if r.get('subjectId') and
                (target is None or target==r['subjectId']) and any(i.get('code')==protocol.HOLD for i in r.get('sourceHolds',())
                if isinstance(i,dict))]
    if not candidates or len(candidates)>24:return []
    project_climb_ids(db,edition['id'],candidates)
    candidates=[r for r in candidates if r.get('climbId')]
    if not candidates:return []
    tables=defaultdict(list);galleries=defaultdict(list)
    for pair in found:
        i,_=pair
        if i['kind']=='tableRow' and (k:=accounting.native_key(i['locator'])):tables[k].append(pair)
        elif i['kind']=='gallery':galleries[gallery_key(i['locator'])].append(pair)
    from collections import Counter
    subjects=Counter(r.get('subjectId') for r in entries)
    roots=guide_review_output.records(db,edition,{r['climbId'] for r in candidates})
    result=[]
    for row in candidates:
        if subjects[row['subjectId']]!=1:continue
        try:
            hold=unique([i for i in row['sourceHolds'] if i.get('code')==protocol.HOLD])
            owner=acknowledged(roots.get(row['climbId']),row,edition,hold)
            if owner and (p:=packet(edition,inventory,section,row,hold,owner,tables,galleries)):result.append(p)
        except (KeyError,ValueError,TypeError,AttributeError,OSError,IndexError,HTTPException,Image.DecompressionBombError):
            continue
    return sorted(result,key=lambda p:p[0]['key'])


def read(db,edition,inventory,section,item,spec,entries,found):
    wanted={k:v for k,v in spec.items() if k!='id'}
    matches=[(refs,manifest) for i,refs,manifest in packets(db,edition,inventory,section,found,entries,spec['targetSubjectId'])
             if i['key']==item and i['questionKey']==spec['questionKey']]
    if len(matches)!=1 or wanted not in matches[0][0] or spec['id']!=digest([item,wanted]):
        raise HTTPException(409,'grade_conflict_scope_stale')
    _,manifest=matches[0];ref=spec['sha256']
    if spec['kind']==web.MANIFEST:return canonical(manifest),'application/json',ref
    originals=[r for source,refs in found for r in refs if source['key']==spec['archiveItemKey'] and
               digest([source['key'],r])==spec['archiveEvidenceId']]
    if len(originals)!=1:raise HTTPException(409,'grade_conflict_original_stale')
    original=originals[0]
    if spec['kind']==web.TEXT:return capture.block_evidence(edition,original)
    raw=companions.reopen(original['galleryProvenance'])
    if sha256(raw).hexdigest()!=ref:raise HTTPException(409,'grade_conflict_original_stale')
    if spec['role']==protocol.HIST_CROP:
        h=manifest['sourceProof']['historical'];data=crop_bytes(raw,h['pixels'],h['sourcePixelBox'])
        if sha256(data).hexdigest()!=h['cropSha256']:raise HTTPException(409,'grade_conflict_crop_stale')
        return data,'image/png',ref
    return preview(raw,ref,retained_gallery=True),'image/jpeg',ref
