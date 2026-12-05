"""Signed review-only source packets for unnamed face inspection."""
from collections import defaultdict
import os

from fastapi import HTTPException

from rockingest_guide_observer import anonymous_face as face, website_assessment as protocol
from . import guide_capture_accounting as accounting, guide_capture_coverage as coverage
from . import guide_capture_companions as companions, guide_website_assessment as website
from .db import canonical,digest
from .guide_physical_rock import gallery_key,HOLD
from .guide_observer_evidence import preview

GLOBAL_ENV = 'ENGINE_GUIDE_OBSERVER_ANONYMOUS_FACE_QUESTIONS'
MAX_ORDINARY_PACKETS = 600

def ordinary_enabled():
    return os.environ.get(GLOBAL_ENV) == 'enabled'


def row_name_witness(row,item,all_rows):
    """A literal publisher '?' is not an invented route name.

    Accept only the already held source-name omission, corroborated by the
    same unique publisher dataset row in both archived languages.
    """
    if row.get('name'):
        return [] if row['name']==item.get('name') else None
    omission=row.get('sourceNameOmission') or {}
    publisher=accounting.publisher_id(item.get('publisherRecord'))
    if (row.get('name') is not None or not publisher or
            (omission.get('place'),omission.get('label'),omission.get('sourceRowId'))!=
            (row.get('place'),row.get('number'),publisher[2]) or omission.get('catalogueRoster') is not True or
            item.get('name')!='?' or not all(coverage.sha(omission.get(language)) for language in ('pt','en'))):
        return None
    pairs=[]
    for language in ('pt','en'):
        matches=[(entry,specs) for entry,specs in all_rows if
                 accounting.publisher_id(entry.get('publisherRecord'))==publisher and
                 entry['locator'].get('language')==language and
                 entry['locator'].get('sourceSha256')==omission[language]]
        if len(matches)!=1:return None
        entry,specs=matches[0]
        literal=[c for c in entry.get('cells',[]) if c.get('label') in ('Route Name','Name')]
        if (entry['status']!='captured' or entry.get('place')!=row['place'] or entry.get('number')!=row['number'] or
                entry.get('name')!='?' or len(literal)!=1 or literal[0].get('status')!='captured' or literal[0].get('text')!='?' or
                not entry['publisherRecord'].get('datasetShas') or len(specs)!=1 or specs[0]['kind']!='capture-block'):
            return None
        pairs.append((entry,specs[0]))
    if item['key'] not in {entry['key'] for entry,_ in pairs}:return None
    return [(entry,spec) for entry,spec in pairs if entry['key']!=item['key']]


def comparison_roster(row,chosen_rows,primary):
    # A shared observation can identify comparison opportunities, never
    # prove non-duplication. Each candidate must still be an authenticated
    # source image. Do not choose arbitrary early sector/gallery pictures.
    observation=row.get('sharedRockObservation')
    if not observation:return None
    if (not isinstance(observation,dict) or observation.get('samePhotographedFace') is not True or
            observation.get('subsection')!=row.get('place') or
            (observation.get('slot'),observation.get('originalSha256'))!=(primary['slot'],primary['originalSha256']) or
            any(other.get('sharedRockObservation')!=observation for other,_,_ in chosen_rows) or
            set(observation.get('routes',[]))!={other['number'] for other,_,_ in chosen_rows}):
        return []
    candidates=observation.get('comparisons')
    if not isinstance(candidates,list) or not 1<=len(candidates)<=16:return []
    roster=[]
    for candidate in candidates:
        if (not isinstance(candidate,dict) or not isinstance(candidate.get('name'),str) or not candidate['name'] or
                type(candidate.get('slot')) is not int or candidate['slot']<=0 or not coverage.sha(candidate.get('originalSha256'))):
            return []
        roster.append({k:candidate[k] for k in ('name','slot','originalSha256')})
    if len({(p['slot'],p['originalSha256']) for p in roster})!=len(roster):return []
    return sorted(roster,key=lambda p:(p['slot'],p['originalSha256']))


def unavailable_reason(entries,target):
    """Specific no-call reason for a current single-trace physical hold.

    No inference that the occurrence belongs to a unique or new boulder.
    A separately captured camera view must be independently admitted first.
    """
    rows=[r for r in entries if r.get('subjectId')==target]
    if len(rows)!=1:return 'anonymous_face_scope_unavailable'
    row,=rows
    if HOLD not in row.get('assemblyErrors',[]) or row.get('rock'):
        return 'anonymous_face_scope_unavailable'
    views=[v for v in row.get('appearances',[]) if v.get('visibility')=='visible' and
           v.get('trace')=='verified' and v.get('number')==row.get('number') and coverage.sha(v.get('originalSha256'))]
    if len(views)==1 and (views[0].get('physicalRockObservation') or {}).get('hold')=='single_number_physical_identity_unresolved':
        return 'anonymous_face_single_number_existing_identity_unresolved'
    return 'anonymous_face_scope_unavailable'


def packet_inputs(edition,found,entries):
    if edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):
        return None
    tables=defaultdict(list); galleries=defaultdict(list); all_rows=[]
    for item,specs in found:
        if item['kind']=='tableRow' and (key:=accounting.native_key(item['locator'])):
            tables[key].append((item,specs)); all_rows.append((item,specs))
        if item['kind']=='gallery' and item.get('originalStatus')=='bound' and item.get('originalProvenance'):
            specs=[spec for spec in specs if spec['kind']=='source-preview' and
                   spec.get('galleryProvenance')==item['originalProvenance'] and
                   spec.get('representation',{}).get('frame')=='full-original']
            if len(specs)==1:
                galleries[gallery_key(item['locator'])].append((item,specs[0]))
    subjects=defaultdict(list); rows={}; direct=defaultdict(list); witnesses={}
    for entry in entries:
        subjects[entry.get('subjectId')].append(entry)
    for subject,values in subjects.items():
        if not subject or len(values)!=1:
            continue
        row,=values
        if HOLD not in row.get('assemblyErrors',[]) or row.get('rock'):
            continue
        match=tables[accounting.native_key(row.get('source') or {})]
        if len(match)!=1:
            continue
        item,specs=match[0]
        publisher=item.get('publisherRecord') or {}
        if (not accounting.publisher_id(publisher) or not publisher.get('datasetShas') or
                item['status']!='captured' or len(specs)!=1 or specs[0]['kind']!='capture-block' or
                tuple(item.get(k) for k in ('place','number'))!=tuple(row.get(k) for k in ('place','number'))):
            continue
        extra=row_name_witness(row,item,all_rows)
        if extra is None:continue
        witnesses[subject]=extra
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
    return rows,direct,witnesses,galleries


def packets(edition,inventory,section,found,entries,target):
    if not (indexed:=packet_inputs(edition,found,entries)):
        return []
    return target_packets(edition,inventory,section,indexed,target)


def target_packets(edition,inventory,section,indexed,target):
    rows,direct,witnesses,galleries=indexed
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
        roster=comparison_roster(row,chosen_rows,primary)
        if roster==[]:continue
        candidates=sorted((pairs[0] for pairs in galleries.values() if len(pairs)==1),
                          key=lambda p:(p[0]['slot'],p[0]['key']))
        if roster is not None:
            # Pick one occurrence per *source-stated comparison group* first.
            # The group name is not a physical identity, only a diversity
            # selector; unchosen occurrences remain explicitly in the roster.
            placements={(r['slot'],r['originalSha256']):r['name'] for r in roster}
            candidates=[(i,s) for i,s in candidates if (i['slot'],i['originalSha256']) in placements]
            candidates=[(i,s) for i,s in candidates if i['locator'].get('language')==primary['locator'].get('language')]
        groups=set()
        for image,spec in candidates:
            group=placements[(image['slot'],image['originalSha256'])] if roster is not None else None
            if group is not None and group in groups:continue
            object_key=object_id(image)
            if (not object_key or object_key in unique or image['originalSha256'] in bodies or image['slot'] in slots or
                    image.get('binding')!=primary.get('binding')):
                continue
            unique.add(object_key); bodies.add(image['originalSha256']); slots.add(image['slot'])
            photos.append((face.CONTEXT,image,spec,[]))
            if group is not None:groups.add(group)
            if len(photos)==3:
                break
        proof={'strategy':face.STRATEGY,'targetSubjectId':target,
               'rows':[{'subjectId':r['subjectId'],'number':r['number'],'name':r['name'],'locator':i['locator'],
                        'publisherRecord':i['publisherRecord'],'itemKey':i['key']}
                       for r,i,_ in sorted(chosen_rows,key=lambda triple:triple[1]['key'])],
               'photos':[{'role':role,'itemKey':image['key'],'slot':image['slot'],
                          'originalSha256':image['originalSha256'],'object':list(object_id(image)),
                          'directSubjects':peers} for role,image,_,peers in photos]}
        if roster is not None:
            proof['comparisonRoster']=[{**candidate,'selected':any(
                (image['slot'],image['originalSha256'])==(candidate['slot'],candidate['originalSha256'])
                for role,image,_,_ in photos if role==face.CONTEXT)} for candidate in roster]
        row_proofs={r['subjectId']:r for r in proof['rows']}
        for member in chosen:
            if witnesses[member]:
                row_proofs[member]['printedName']='?'
                row_proofs[member]['omissionWitnesses']=[{'itemKey':i['key'],'locator':i['locator'],
                    'publisherRecord':i['publisherRecord']} for i,_ in witnesses[member]]
        common={'contract':protocol.CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
                'editionSha256':edition['sha256'],'inventoryId':str(inventory),'section':section,'field':face.FIELD,
                'name':row['name'],'number':row['number'],'place':row['place']}
        parts=[*((website.TEXT,face.ROW,i,s) for _,i,s in sorted(chosen_rows,key=lambda triple:triple[1]['key'])),
               *((website.TEXT,face.OMISSION_ROW,i,s) for member in sorted(chosen) for i,s in witnesses[member]),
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


def ordinary_groups(edition,inventory,section,found,entries):
    """Exact shared roster; keep each member's existing packet identity."""
    if not ordinary_enabled() or not (indexed:=packet_inputs(edition,found,entries)):
        return {}
    rows,direct,witnesses,galleries=indexed
    groups=defaultdict(list)
    for target in sorted(rows):
        for item,selectors,manifest in target_packets(edition,inventory,section,indexed,target):
            if len(selectors)>protocol.MAX_REFS:
                continue
            proof=manifest['sourceProof']
            identity=digest(['anonymous-face-scope-roster-v1',
                             {k:v for k,v in proof.items() if k!='targetSubjectId'}])
            groups[identity].append((item,selectors,manifest))
    if len(groups)>MAX_ORDINARY_PACKETS:
        raise HTTPException(422,'anonymous_face_packet_roster_limit')
    return {key:sorted(group,key=lambda packet:packet[0]['key']) for key,group in groups.items()}


def ordinary_packets(edition,inventory,section,found,entries):
    """Enumerate the existing exact study questions from ordinary source holds.

    One representative per identical printed-row/primary/context roster is
    sufficient for proposed common surface; members remain individual holds.
    Exact field admission and later independent review remain separate.
    """
    output=[]
    for identity,group in ordinary_groups(edition,inventory,section,found,entries).items():
        item,selectors,manifest=group[0]
        item={**item,'sharedReviewScope':{'key':identity,'subjectIds':sorted(
            r['subjectId'] for r in manifest['sourceProof']['rows'])}}
        output.append((item,selectors,manifest))
    return sorted(output,key=lambda p:p[0]['key'])


def packet_job_key(item,selectors):
    """Exact previous manual/ordinary broker key, without transport authority."""
    case={k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place','slot')}
    case.update(page=None,panelId=None,kind='held',holdCode='physical_rock_unresolved',targetKey=item['key'],
                sourceLocation={'captureItemKey':item['key'],'accountingKey':item['questionKey']})
    from rockingest_guide_observer.proposal_protocol import proposal_key
    return proposal_key(case,[{'itemKey':item['key'],'evidenceId':digest([item['key'],spec])} for spec in selectors])


def ordinary_equivalents(edition,inventory,section,found,entries,item_key):
    for identity,group in ordinary_groups(edition,inventory,section,found,entries).items():
        if not any(item['key']==item_key for item,_,_ in group):continue
        return {'groupKey':identity,'aliases':[{'itemKey':item['key'],'subjectId':item['sourceSubjectId'],
            'jobKey':packet_job_key(item,selectors)} for item,selectors,_ in group]}
    return None


def read(edition,inventory,section,item,spec,entries,found,snapshot,*,ordinary=False):
    wanted={k:v for k,v in spec.items() if k!='id'}
    match=[(refs,manifest) for entry,refs,manifest in packets(edition,inventory,section,found,entries,spec['targetSubjectId'])
           if entry['key']==item and (entry['scopeSha256']==snapshot or ordinary)]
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
