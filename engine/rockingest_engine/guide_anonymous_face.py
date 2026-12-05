"""Signed, explicitly requested, review-only source packet for unnamed face inspection."""
from collections import defaultdict

from fastapi import HTTPException

from rockingest_guide_observer import anonymous_face as face, website_assessment as protocol
from . import guide_capture_accounting as accounting, guide_capture_coverage as coverage
from . import guide_capture_companions as companions, guide_website_assessment as website
from .db import canonical,digest
from .guide_physical_rock import gallery_key,HOLD
from .guide_observer_evidence import preview


def packets(edition,inventory,section,found,entries,target):
    if edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):
        return []
    tables=defaultdict(list); galleries=defaultdict(list)
    for item,specs in found:
        if item['kind']=='tableRow' and (key:=accounting.native_key(item['locator'])):
            tables[key].append((item,specs))
        if item['kind']=='gallery' and item.get('originalStatus')=='bound' and item.get('originalProvenance'):
            specs=[spec for spec in specs if spec['kind']=='source-preview' and
                   spec.get('galleryProvenance')==item['originalProvenance'] and
                   spec.get('representation',{}).get('frame')=='full-original']
            if len(specs)==1:
                galleries[gallery_key(item['locator'])].append((item,specs[0]))
    subjects=defaultdict(list); rows={}; direct=defaultdict(list)
    for entry in entries:
        subjects[entry.get('subjectId')].append(entry)
    for subject,values in subjects.items():
        if not subject or len(values)!=1:
            continue
        row,=values
        if HOLD not in row.get('assemblyErrors',[]) or not row.get('name') or row.get('rock'):
            continue
        match=tables[accounting.native_key(row.get('source') or {})]
        if len(match)!=1:
            continue
        item,specs=match[0]
        publisher=item.get('publisherRecord') or {}
        if (not accounting.publisher_id(publisher) or not publisher.get('datasetShas') or
                item['status']!='captured' or len(specs)!=1 or specs[0]['kind']!='capture-block' or
                tuple(item.get(k) for k in ('place','number','name'))!=tuple(row.get(k) for k in ('place','number','name'))):
            continue
        rows[subject]=(row,item,specs[0])
        for view in row.get('appearances',[]):
            pairs=galleries[gallery_key(view.get('source') or {})]
            if len(pairs)!=1 or view.get('visibility')!='visible' or view.get('number')!=row['number']:
                continue
            image,spec=pairs[0]
            binding=image.get('binding') or []
            if (len(binding)<2 or binding[1]!=publisher['sourceSectorId'] or
                    (view.get('slot'),view.get('originalSha256'))!=(image['slot'],image['originalSha256'])):
                continue
            direct[image['key']].append((subject,image,spec))
    if target not in rows:
        return []
    output=[]
    for key,bindings in direct.items():
        members={subject for subject,*_ in bindings}
        if target not in members or len(members)<2 or len(members)!=len(bindings):
            continue
        primary,primary_spec=bindings[0][1:]
        row,item,_=rows[target]
        if any(rows[s][0]['place']!=row['place'] for s in members):
            continue
        ordered=sorted(members-{target},key=lambda s:(abs(rows[s][1]['row']-item['row']),rows[s][1]['key']))
        chosen=[target,*ordered[:4]]
        chosen_rows=[rows[s] for s in chosen]
        if (len({r['number'] for r,*_ in chosen_rows})!=len(chosen) or
                len({accounting.publisher_id(i['publisherRecord']) for _,i,_ in chosen_rows})!=len(chosen)):
            continue
        def object_id(image):
            p=image['originalProvenance']
            return protocol.publisher_object((p.get('publisherTransform') or {}).get('publisherObjectUrl') or p.get('sourceUrl'))
        unique={object_id(primary)}; bodies={primary['originalSha256']}; slots={primary['slot']}
        if None in unique:
            continue
        photos=[(face.PRIMARY,primary,primary_spec,sorted(chosen))]
        for image,spec in sorted((pairs[0] for pairs in galleries.values() if len(pairs)==1),
                                 key=lambda p:(p[0]['slot'],p[0]['key'])):
            object_key=object_id(image)
            if (not object_key or object_key in unique or image['originalSha256'] in bodies or image['slot'] in slots or
                    image.get('binding')!=primary.get('binding')):
                continue
            unique.add(object_key); bodies.add(image['originalSha256']); slots.add(image['slot'])
            photos.append((face.CONTEXT,image,spec,[]))
            if len(photos)==3:
                break
        proof={'strategy':face.STRATEGY,'targetSubjectId':target,
               'rows':[{'subjectId':r['subjectId'],'number':r['number'],'name':r['name'],'locator':i['locator'],
                        'publisherRecord':i['publisherRecord'],'itemKey':i['key']}
                       for r,i,_ in sorted(chosen_rows,key=lambda triple:triple[1]['key'])],
               'photos':[{'role':role,'itemKey':image['key'],'slot':image['slot'],
                          'originalSha256':image['originalSha256'],'object':list(object_id(image)),
                          'directSubjects':peers} for role,image,_,peers in photos]}
        common={'contract':protocol.CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
                'editionSha256':edition['sha256'],'inventoryId':str(inventory),'section':section,'field':face.FIELD,
                'name':row['name'],'number':row['number'],'place':row['place']}
        parts=[*((website.TEXT,face.ROW,i,s) for _,i,s in sorted(chosen_rows,key=lambda triple:triple[1]['key'])),
               *((website.IMAGE,role,i,s) for role,i,s,_ in photos)]
        question=digest([face.STRATEGY,common,proof,parts])
        key=digest([face.STRATEGY,question])
        selectors=[{'kind':kind,'role':role,'page':None,'sha256':i['originalSha256'] if kind==website.IMAGE else
                    i['locator']['sourceSha256'],'anonymousFaceItem':key,'archiveItemKey':i['key'],
                    'archiveEvidenceId':digest([i['key'],spec]),'targetSubjectId':target}
                   for kind,role,i,spec in parts]
        manifest={**common,'complete':True,'scopeSha256':question,'questionKey':question,
                  'originalsSha256':digest(selectors),'sourceProof':proof,
                  'originals':[{'id':digest([key,spec]),**spec} for spec in selectors]}
        selected={**common,'key':key,'kind':website.KIND,'targeted':True,
                  'questionKey':question,'scopeSha256':question,'sourceSubjectId':target,'slot':primary['slot']}
        output.append((selected,[*selectors,{'kind':website.MANIFEST,'role':'inspectionScope','page':None,
                        'anonymousFaceItem':key,'targetSubjectId':target,'sha256':question}],manifest))
    return sorted(output,key=lambda p:p[0]['key'])


def read(edition,inventory,section,item,spec,entries,found,snapshot):
    wanted={k:v for k,v in spec.items() if k!='id'}
    match=[(refs,manifest) for entry,refs,manifest in packets(edition,inventory,section,found,entries,spec['targetSubjectId'])
           if entry['key']==item and entry['scopeSha256']==snapshot]
    if len(match)!=1 or wanted not in match[0][0] or spec['id']!=digest([item,wanted]):
        raise HTTPException(409,'anonymous_face_scope_stale')
    refs,manifest=match[0]
    ref=spec['sha256']
    if spec['kind']==website.MANIFEST:
        return canonical(manifest),'application/json',ref
    originals=[r for source,refs in found for r in refs if source['key']==spec['archiveItemKey'] and
               digest([source['key'],r])==spec['archiveEvidenceId']]
    if len(originals)!=1:
        raise HTTPException(409,'anonymous_face_original_stale')
    original,=originals
    if spec['kind']==website.TEXT:
        return coverage.block_evidence(edition,original)
    return preview(companions.reopen(original['galleryProvenance']),ref,retained_gallery=True),'image/jpeg',ref
