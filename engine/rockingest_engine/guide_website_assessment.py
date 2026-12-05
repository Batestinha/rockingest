"""Read-only, authoritatively scoped website assessment packets for the proposal broker."""

from collections import defaultdict
from hashlib import sha256
from fastapi import HTTPException
from .db import canonical, digest, stable_id


CONTRACT = 'rockingest.guide-website-assessment.v1'
KIND = 'websiteAssessment'
MANIFEST = 'website-assessment-manifest'
TEXT = 'website-assessment-page'
MAP = 'website-assessment-map'
IMAGE = 'website-assessment-image'
MAX_IMAGES = 8
MAX_REFS = 14


def image_provenance(image, page_urls, map_sha):
    from .website_sector_overview import digest as is_sha, https_url, same_asset

    flat = image.get('supplementSha256')
    acquisition = image.get('acquisition')
    linked_map = image.get('mapSha256')
    provenance = {key:image[key] for key in ('mapSha256','pageUrls') if key in image}
    if not any(key in image for key in ('supplementSha256','acquisition','mapSha256')):
        return provenance
    pages = image.get('pageUrls')
    if (not isinstance(pages,list) or not pages or not all(isinstance(url,str) and url in page_urls for url in pages) or
            not https_url(image.get('url')) or 'supplementSha256' in image and not is_sha(flat)):
        return None
    if 'mapSha256' in image and (not is_sha(linked_map) or linked_map!=map_sha or
                                 'acquisition' in image or 'supplementSha256' in image):
        return None
    if 'acquisition' in image:
        if not isinstance(acquisition,dict) or set(acquisition)-{'requestedUrl','finalUrl','redirectUrls','supplementSha256'}:
            return None
        requested,final,hops = (acquisition.get(key) for key in ('requestedUrl','finalUrl','redirectUrls'))
        enrolled = acquisition.get('supplementSha256')
        if (not isinstance(hops,list) or not 1<=len(hops)<=8 or hops[0]!=requested or hops[-1]!=final or
                not same_asset(image['url'],requested) or not all(same_asset(requested,hop) for hop in hops) or
                'supplementSha256' in acquisition and not is_sha(enrolled) or flat and flat!=enrolled):
            return None
        provenance['acquisition'] = acquisition
        flat = enrolled
    if flat:
        provenance['supplementSha256'] = flat
    return provenance


def packets(db, edition, inventory):
    from .website_sector_capture import SCHEMA
    from .reader_local_cliff_pending import packet_proof, PACKET_STRATEGY

    if edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):
        return []
    bound = db.execute('''SELECT s.section,u.input->'captureScope' AS capture,u.input->'entries' AS entries,
        u.input->>'sectorSubjectId' AS sector_subject FROM source_import_sections s
        JOIN units u ON u.id=s.inventory_id AND u.kind='source_entry_inventory' AND u.version_id=s.version_id
        WHERE s.version_id=%s AND s.inventory_id=%s AND s.section=u.input->>'section'
        AND (u.input->>'stage')::int=3 AND u.input ? 'captureScope' ''',(edition['id'],inventory)).fetchone()
    if not bound:
        return []
    scope = bound['capture']
    if (scope.get('schema')!=SCHEMA or not scope.get('complete') or scope['holds'] or
            (scope['section'],scope['originalSha256'])!=(bound['section'],edition['sha256']) or
            scope['evidenceSha256']!=digest({k:v for k,v in scope.items() if k!='evidenceSha256'})):
        return []
    if (not scope['pages'] or not scope['images'] or len(scope['images'])>MAX_IMAGES or
            len(scope['pages'])+len(scope['images'])+2>MAX_REFS):
        return []
    subjects = defaultdict(list)
    for row in bound['entries']:
        if row.get('subjectId'):
            proof=row.get('websiteLocationProof') or packet_proof(scope,row,edition['id'])
            if proof:
                subjects[row['subjectId']].append((row,proof))
    originals = []
    for page in scope['pages']:
        if not page.get('page') or not page.get('textSha256'):
            return []  # This archived edition needs an ordinary reader replay for signed page projections.
        originals.append({'kind':TEXT,'role':'publisherPage','page':page['page'],'sha256':page['sha256'],
                          'url':page['url'],'language':page.get('language'),
                          'textSha256':page['textSha256'],
                          'inventorySha256':page['inventorySha256']})
    if scope['mapSha256']:
        originals.append({'kind':MAP,'role':'linkedMap','page':None,'sha256':scope['mapSha256']})
    page_urls = {page['url'] for page in scope['pages']}
    for image in scope['images']:
        provenance = image_provenance(image,page_urls,scope['mapSha256'])
        if provenance is None:
            return []
        originals.append({'kind':IMAGE,'page':None,'sha256':image['sha256'],'url':image['url'],
                          'role':'placemarkImage' if image.get('mapSha256') else 'publisherImage',**provenance})
    common = {'contract':CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
              'inventoryId':str(inventory),'editionSha256':edition['sha256'],'section':bound['section'],
              'scopeSha256':scope['evidenceSha256'],'complete':True}
    jobs = db.execute('''SELECT input->>'dependencySha256' AS dependency, input->'elements'->>0 AS element,
        input->'climb'->>'name' AS name,input->'subjectIds' AS subjects, receipt IS NULL AS pending
        FROM units WHERE version_id=%s AND kind='climb_assess'
        AND input->'sectorCapture'->>'evidenceSha256'=%s AND input->'sectorCapture'->>'complete'='true'
        ORDER BY ordinal DESC LIMIT 128''',(edition['id'],scope['evidenceSha256'])).fetchall()
    output = {}
    for job in jobs:
        if job['element']=='guidebook_map' and bound['sector_subject'] in job['subjects']:
            field, name, number, proof = 'websiteGuideMapImage',None,None,None
            place = job['name']
        elif job['element']=='location':
            matches = [(row,proof) for subject in set(job['subjects']) for row,proof in subjects[subject] if row['name']==job['name']]
            if len(matches)!=1:
                continue
            (row,proof), = matches
            if (proof['scopeSha256']!=scope['evidenceSha256'] or proof['printedNumber']!=row['number'] or
                    proof['proofSha256']!=digest({k:v for k,v in proof.items() if k!='proofSha256'})):
                continue
            field,name,number,place = 'websiteLocation',row['name'],row['number'],row['place']
        else:
            continue
        subject = digest([common['scopeSha256'],field,place,number,name,proof and proof['proofSha256']])
        if subject in output:
            # Each logical subject has one packet, including when native work has several image slices.
            continue
        item_key = digest([CONTRACT,subject,job['dependency']])
        specs = []
        for original in originals:
            role = original['role']
            if proof and original['kind']==IMAGE:
                if proof.get('strategy')==PACKET_STRATEGY:
                    if original['sha256']==proof['sheet'] and role=='publisherImage':
                        role = 'localNumberedCliffSheet'
                elif original['sha256']==proof['photo'] and role=='publisherImage':
                    role = 'numberedCliffPhoto'
                elif original['sha256']==proof['sheet'] and role=='publisherImage':
                    role = 'titledCliffSheet'
            specs.append({**original,'role':role,'websiteItem':item_key,'scopeSha256':scope['evidenceSha256']})
        originals_sha = digest(specs)
        specs.append({'kind':MANIFEST,'role':'inspectionScope','page':None,'sha256':scope['evidenceSha256'],
                      'originalsSha256':originals_sha,
                      'websiteItem':item_key,'scopeSha256':scope['evidenceSha256']})
        identity = {'key':item_key,'kind':KIND,'field':field,'name':name,'number':number,'place':place,
                    'questionKey':job['dependency'],'scopeSha256':scope['evidenceSha256'],'targeted':job['pending']}
        manifest = {**common,**{k:identity[k] for k in ('field','name','number','place','questionKey')},
                    'originalsSha256':originals_sha,
                    'pageLinks':{page['url']:page['links'] for page in scope['pages']},
                    'sourceProof':proof,'originals':[{'id':digest([item_key,spec]),**spec} for spec in specs[:-1]]}
        output[subject] = identity,specs,manifest
    return list(output.values())


def read(db,edition,inventory,item,selector):
    """Reopen the original bytes and recheck the selected live question and image role."""
    from . import capture, linked_maps
    from .guide_observer_evidence import preview, read_blob

    matches = [(identity,specs,manifest) for identity,specs,manifest in packets(db,edition,inventory) if identity['key']==item]
    if not matches:
        raise HTTPException(409,'website_assessment_scope_stale')
    identity,specs,manifest = matches[0]
    selected = {digest([item,spec]):spec for spec in specs}.get(selector.get('id'))
    if not selected or selected!={k:v for k,v in selector.items() if k!='id'}:
        raise HTTPException(409,'website_assessment_scope_stale')
    ref, kind = selected['sha256'],selected['kind']
    if kind==MANIFEST:
        return canonical(manifest),'application/json',ref
    if kind==IMAGE:
        return preview(read_blob(ref,capture.MAX_IMAGE),ref,retained_gallery=True),'image/jpeg',ref
    if kind==MAP:
        # The map assertion here is limited to archived source evidence, with no network or new placement.
        found = linked_maps.parse_map(read_blob(ref,linked_maps.MOST_BYTES))
        data = {'name':found['name'],'markers':found['markers'],
                'trails':[{'name':line['name'],'pointCount':len(line['points'])} for line in found['lines']]}
    else:
        url = selected['url']
        page = db.execute('SELECT url,sha256,text,number FROM pages WHERE version_id=%s AND id=%s',
                          (edition['id'],stable_id(edition['id'],'published-page',url))).fetchone()
        if (not page or (page['sha256'],page['url'],page['number'])!=(ref,url,selected['page']) or
                sha256(page['text'].encode()).hexdigest()!=selected['textSha256']):
            raise HTTPException(409,'website_assessment_page_stale')
        read_blob(ref,capture.MAX_HTML)
        data = {'exactPage':selected['page'],'language':selected['language'],'text':page['text'],
                'originalLinks':manifest['pageLinks'][url]}
    payload = canonical(data)
    if len(payload)>18_000:
        raise HTTPException(422,'website_assessment_text_limit')
    return payload,'application/json',ref
