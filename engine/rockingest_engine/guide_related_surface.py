"""Read-only signed comparison of a current registered partial face to existing features."""
from functools import lru_cache
from zipfile import ZipFile
import os
import math

from fastapi import HTTPException

from rockingest_guide_observer import related_surface as profile,website_assessment as web
from . import blobs,guide_capture_accounting as accounting,guide_capture_coverage as capture
from . import guide_capture_companions as companions
from .db import canonical,digest
from .guide_anonymous_face import row_name_witness
from .guide_physical_rock import gallery_key
from .guide_observer_evidence import preview

ENV='ENGINE_GUIDE_OBSERVER_RELATED_SURFACE_QUESTIONS'


def enabled():
    return os.environ.get(ENV)=='enabled'


def unique(rows):
    if len(rows)!=1:raise ValueError('related_surface_scope_ambiguous')
    return rows[0]


def native_location(loc):
    return tuple(loc.get(k) for k in ('sourceUrl','sourceSha256','domPath'))


def block_ref(pair):
    return unique([r for r in pair[1] if r['kind']=='capture-block'])


def image_ref(pair):
    item=pair[0]
    if item.get('originalStatus')!='bound' or not capture.sha(item.get('originalSha256')):
        raise ValueError('related_surface_original_unbound')
    return unique([r for r in pair[1] if r['kind']=='source-preview' and
            r.get('galleryProvenance')==item.get('originalProvenance') and
            r.get('representation',{}).get('frame')=='full-original'])


def archive_pair(found,loc,kind=None):
    return unique([p for p in found if (not kind or p[0]['kind']==kind) and
                   native_location(p[0]['locator'])==native_location(loc)])


def candidate_excerpt(edition,spec,candidate):
    """A named feature may be a bounded literal inside a large sector prose block."""
    from .web_sector_reading import described_rocks,place_name
    loc=spec['locator']; cite=candidate['sourceCitation']
    quote=cite['sourceText']
    if (not isinstance(quote,str) or len(quote)>3000 or native_location(cite['locator'])!=native_location(loc)):
        raise ValueError('related_surface_existing_feature_scope_invalid')
    if spec['recordKind']=='gallery':
        import json
        body,_,_=capture.block_evidence(edition,spec)
        shown=json.loads(body);literal='\n'.join((shown['title'],shown['caption']))
        if ' '.join(literal.split())!=' '.join(quote.split()):
            raise ValueError('related_surface_existing_feature_scope_invalid')
    elif spec['recordKind']=='sectionText':
        with ZipFile(blobs.path(edition['original_blob'])) as archive:
            page=capture.json_member(archive,'sha256/'+loc['inventorySha256'],capture.MAX_INVENTORY)
            capture.within_scope(edition,spec['section'],page)
            blocks=[b for b in page['blocks'] if capture.scope_of(page,b,loc['inventorySha256'])==loc]
            unique(blocks)
            matched=described_rocks(page['blocks']).get(place_name(candidate['name']))
            if not matched or matched['block']!=loc['block'] or matched['text']!=quote:
                raise ValueError('related_surface_existing_feature_scope_invalid')
    else:
        raise ValueError('related_surface_existing_feature_scope_invalid')
    return {'kind':spec['recordKind'],'locator':loc,'status':'captured','verifiedExcerpt':quote}


def peer_archive(edition,peer):
    """Metadata and originals are re-opened from the same frozen edition, not the network."""
    path=blobs.path(edition['original_blob'])
    stat=path.stat()
    return _peer_current(str(path),stat.st_mtime_ns,stat.st_size,stat.st_ino,edition['sha256'],canonical(peer).decode())


@lru_cache(maxsize=12)
def _peer_current(path,mtime,size,inode,source_sha,peer_json):
    from website_related_surfaces import linked_placements, retained_member,MAX_HTML,MAX_PHOTO
    import json
    peer=json.loads(peer_json)
    placements=peer['placements']
    if len(placements)!=2 or {p['source']['language'] for p in placements}!={'pt','en'}:
        raise ValueError('related_surface_peer_scope_invalid')
    with ZipFile(path) as archive:
        manifest=capture.json_member(archive,'manifest.json',capture.MAX_MANIFEST)
        allowed_urls=set()
        for placement in placements:
            loc=placement['source']
            record=unique([d for d in manifest['documents'] if not d.get('alias') and d['url']==loc['sourceUrl']])
            _,page=capture.document(archive,record)
            if page['originalSha256']!=loc['sourceSha256'] or page['language']!=loc['language']:
                raise ValueError('related_surface_peer_scope_invalid')
            raw=retained_member(archive,loc['sourceSha256'],MAX_HTML)
            matches=[p for p in linked_placements(raw,page,placement['linkedSectorUrl']) if
                     all(p[k]==placement[k] for k in ('index','slug','title','caption','binding','declaredUrl',
                        'rawImagePath','rawGroupPath','rawGroupHeading','rawSectorLinkPath','linkedSectorUrl')) and
                     native_location(p['source'])==native_location(loc)]
            if len(matches)!=1 or peer['slug']!=placement['slug'] or peer['title']!=placement['title'] or peer['caption']!=placement['caption']:
                raise ValueError('related_surface_peer_scope_invalid')
            allowed_urls.update((matches[0]['assetUrl'],matches[0]['declaredUrl']))
        urls=set(peer['sourceUrls'])
        if not urls or not urls<=allowed_urls:
            raise ValueError('related_surface_peer_scope_invalid')
        acquired=[r for r in manifest['originals'] if r.get('url') in urls]
        if {r['url'] for r in acquired}!=urls or {r['original'] for r in acquired}!={peer['originalSha256']}:
            raise ValueError('related_surface_peer_scope_invalid')
        retained_member(archive,peer['originalSha256'],MAX_PHOTO)
    return True


def peer_bytes(edition,peer):
    from website_related_surfaces import retained_member,MAX_PHOTO
    with ZipFile(blobs.path(edition['original_blob'])) as archive:
        return retained_member(archive,peer['originalSha256'],MAX_PHOTO)


def registration_valid(value,peer):
    if (not isinstance(value,dict) or type(value.get('inliers')) is not int or value['inliers']<30 or
            type(value.get('correspondences')) is not int or value['correspondences']<value['inliers'] or
            any(type(value.get(k)) not in (int,float) or not math.isfinite(value[k]) for k in
                ('inlierFraction','sourceRouteInlierHullFraction','p90ResidualPixels')) or
            not .70<=value['inlierFraction']<=1 or
            abs(value['inlierFraction']-value['inliers']/value['correspondences'])>.0001 or not .35<=value['sourceRouteInlierHullFraction']<=1 or
            not 0<=value['p90ResidualPixels']<=2.5 or value.get('targetFrame')!=peer.get('sourcePixels')):
        return False
    for key in ('sourceInlierPoints','targetInlierPoints'):
        points=value.get(key)
        if (not isinstance(points,list) or len(points)!=value['inliers'] or
                any(not isinstance(p,list) or len(p)!=2 or any(type(x) not in (float,int) or
                    not math.isfinite(x) or not 0<=x<=1 for x in p) for p in points) or
                len({tuple(p) for p in points})!=len(points)):
            return False
    return True


def trace_matches(db,edition,row,view,observation):
    trace=db.execute("""SELECT id,input,receipt,state FROM climb_requirements WHERE version_id=%s
        AND kind='source_appearance_trace' AND id=%s""",(edition['id'],view['traceRequirementId'])).fetchone()
    if not trace or trace['state']!='verified':return False
    value=trace['input'];receipt=trace.get('receipt') or {}
    sha=view['originalSha256'];g=observation['sourceGeometrySha256']
    return (str(trace['id'])==view['traceRequirementId'] and
           (value.get('subjectId'),value.get('number'),value.get('slot'),value.get('source'),value.get('originalSha256'),
            value.get('geometrySha256'))==(row['subjectId'],row['number'],view['slot'],view['source'],sha,g) and
           receipt.get('geometrySha256')==g and receipt.get('originalSha256')==sha and capture.sha(g))


def packet(db,edition,inventory,section,row,entries,found):
    if row.get('rock') or 'physical_rock_unresolved' not in row.get('assemblyErrors',()):return None
    view=unique([v for v in row.get('appearances',()) if v.get('trace')=='verified' and
                 v.get('visibility')=='visible' and v.get('number')==row['number']])
    obs=view.get('relatedPhotographicSurfaceEvidence') or {}
    singleton=view.get('physicalRockObservation') or {}
    if (singleton.get('hold')!='single_number_physical_identity_unresolved' or
            (singleton.get('traceRequirementId'),singleton.get('originalSha256'),singleton.get('number'),singleton.get('slot'))!=
            (view.get('traceRequirementId'),view.get('originalSha256'),row['number'],view.get('slot')) or
            obs.get('recipe')!='linked-overview-photographed-surface-v1' or
            obs.get('status')!='partial_source_surface_observed' or obs.get('parentUnresolved') is not True or
            obs.get('locationUnresolved') is not True or obs.get('independentRouteGeometryUnchanged') is not True or
            (obs.get('traceRequirementId'),obs.get('sourceOriginalSha256'),obs.get('number'),obs.get('sourcePlacement'))!=
            (view.get('traceRequirementId'),view.get('originalSha256'),row['number'],view['source']) or
            obs.get('nameDisagreement') or not trace_matches(db,edition,row,view,obs)):
        return None
    matches=obs.get('matches')
    if not isinstance(matches,list) or not 1<=len(matches)<=8:return None
    # One exact independently registered peer for one bounded comparative field.
    # The source-observation receipt retains the full other-peer roster.
    chosen=sorted(matches,key=lambda m:(-m['registration']['inliers'],m['peer']['originalSha256']))[0]
    peer,registration=chosen['peer'],chosen['registration']
    if (peer['originalSha256']==view['originalSha256'] or not registration_valid(registration,peer) or
            not peer_archive(edition,peer)):
        return None
    target=archive_pair(found,row['source'],'tableRow'); item=target[0]
    pub=accounting.publisher_id(item.get('publisherRecord'))
    if not pub or not item.get('publisherRecord',{}).get('datasetShas'):return None
    tables=[p for p in found if p[0]['kind']=='tableRow' and accounting.publisher_id(p[0].get('publisherRecord'))==pub and
            p[0]['status']=='captured' and (p[0].get('place'),p[0].get('number'),p[0].get('name'))==
            (row['place'],row['number'],row.get('name') or '?') and p[0]['publisherRecord'].get('datasetShas')]
    if len(tables)!=2 or {p[0]['locator']['language'] for p in tables}!={'pt','en'}:return None
    if row.get('name') is None:
        if row_name_witness(row,item,[(p[0],p[1]) for p in found if p[0]['kind']=='tableRow']) is None:return None
    primary=archive_pair(found,view['source'],'gallery')
    if (primary[0]['slot']!=view['slot'] or primary[0]['originalSha256']!=view['originalSha256'] or
            primary[0].get('binding',[None,None])[1]!=pub[1]):return None
    target_placements=obs.get('bilingualSourcePlacements') or []
    galleries=[archive_pair(found,p['citation'],'gallery')[0] for p in target_placements]
    if (len(galleries)!=2 or {g['locator']['language'] for g in galleries}!={'pt','en'} or
            any((g['slot'],g['originalSha256'],g['title'],g['caption'],g['binding'])!=
                (primary[0]['slot'],primary[0]['originalSha256'],primary[0]['title'],primary[0]['caption'],primary[0]['binding'])
                for g in galleries) or
            {(g['locator']['language'],g['locator']['sourceUrl']) for g in galleries}!=
            {(p['source']['language'],p['linkedSectorUrl']) for p in peer['placements']}):
        return None
    alternatives=singleton.get('namedCandidates') or []
    if (not 1<=len(alternatives)<=3 or singleton.get('namedCandidatesTruncated') or
            singleton.get('namedCandidateCount')!=len(alternatives) or
            any(len({a[k] for a in alternatives})!=len(alternatives) for k in ('sourceSubjectId','recordId','name'))):return None
    parts=[];objects={view['originalSha256'],peer['originalSha256']}
    def stock(role,pair,image=False):
        i,s=pair[0],image_ref(pair) if image else block_ref(pair)
        kind=web.IMAGE if image else web.TEXT;sha=i['originalSha256'] if image else i['locator']['sourceSha256']
        part={'kind':kind,'role':role,'page':None,'sha256':sha,'archiveItemKey':i['key'],
              'archiveEvidenceId':digest([i['key'],s])}
        parts.append(part);return part
    table_parts=[(p[0],stock(profile.TABLE,p)) for p in sorted(tables,key=lambda p:p[0]['locator']['language'])]
    primary_image=stock(profile.PRIMARY,primary,True)
    primary_text=stock(profile.PRIMARY_TEXT,primary)
    peer_image={'kind':web.IMAGE,'role':profile.PEER,'page':None,'sha256':peer['originalSha256'],'relatedPeer':True}
    peer_text={'kind':web.TEXT,'role':profile.PEER_TEXT,'page':None,
               'sha256':peer['placements'][0]['source']['sourceSha256'],'relatedPeer':True}
    parts.extend((peer_image,peer_text))
    candidate_parts=[]
    for alternative in sorted(alternatives,key=lambda a:a['sourceSubjectId']):
        cite=alternative['citation'];loc=cite['locator'];candidate_name=alternative['name']
        if (cite['sourceDocumentId']!=str(edition['id']) or cite['evidenceSha256']!=digest({
                    'pageId':cite['pageId'],'sha256':loc['sourceSha256'],'quote':cite['sourceText']}) or
                not any((r.get('rock') or {}).get('sourceSubjectId')==alternative['sourceSubjectId'] and
                        (r.get('rock') or {}).get('recordId')==alternative['recordId'] and
                        (r.get('rock') or {}).get('name')==candidate_name and r['place']==row['place'] for r in entries)):
            return None
        citation=archive_pair(found,loc,'gallery' if loc.get('captionedBoulder') else 'sectionText')
        candidate_excerpt(edition,block_ref(citation),{'name':candidate_name,'sourceCitation':cite})
        text=stock(profile.CANDIDATE_TEXT,citation)
        photos=alternative.get('verifiedPhotos') or []
        if not 1<=len(photos)<=3 or alternative.get('verifiedPhotosTruncated') or len(photos)!=alternative.get('verifiedPhotoCount'):
            return None
        chosen_photos=[]
        for photo in sorted(photos,key=lambda p:p['slot']):
            original=archive_pair(found,photo['source'],'gallery')
            if (original[0]['slot']!=photo['slot'] or original[0]['originalSha256']!=photo['originalSha256'] or
                    photo['originalSha256'] in objects):return None
            objects.add(photo['originalSha256'])
            p=stock(profile.CANDIDATE,original,True)
            chosen_photos.append((p,original[0]))
        candidate_parts.append((alternative,citation[0],text,chosen_photos))
    if len(parts)>=web.MAX_REFS or len(objects)>web.MAX_IMAGES:return None
    common={'contract':web.CONTRACT,'sourceId':str(edition['source_id']),'editionId':str(edition['id']),
            'editionSha256':edition['sha256'],'inventoryId':str(inventory),'section':section,'field':profile.FIELD,
            'name':row['name'],'number':row['number'],'place':row['place']}
    # Keep exact evidence while suppressing harmless transport/order changes.
    stable_observation={**obs,'matches':sorted(matches,key=lambda m:m['peer']['originalSha256']),
                        'bilingualSourcePlacements':sorted(target_placements,key=lambda p:p['citation']['language'])}
    stable_alternatives=sorted(alternatives,key=lambda a:a['sourceSubjectId'])
    question=digest([profile.STRATEGY,{k:v for k,v in common.items() if k!='inventoryId'},
                     stable_observation,stable_alternatives,parts]);key=digest([profile.STRATEGY,question])
    selectors=[]
    for part in parts:
        spec={**part,'relatedSurfaceItem':key,'targetSubjectId':row['subjectId'],'questionKey':question}
        selectors.append(spec)
    def eid(part):
        return digest([key,unique([s for s in selectors if all(s[k]==v for k,v in part.items())])])
    def photo(part,item):
        return {'evidenceId':eid(part),'role':part['role'],'originalSha256':part['sha256'],
                'title':item['title'],'caption':item['caption']}
    proof={'strategy':profile.STRATEGY,'targetSubjectId':row['subjectId'],'targetNumber':row['number'],
        'name':row['name'],'sourceOriginalSha256':view['originalSha256'],'sourceGeometrySha256':obs['sourceGeometrySha256'],
        'targetGalleryPlacements':[g['locator'] for g in galleries],
        'registeredObservationSha256':digest(stable_observation),'registrationSummary':registration,
        'primaryCaptionEvidenceId':eid(primary_text),'peerCaptionEvidenceId':eid(peer_text),
        'tablePublisherId':list(pub),'tables':[{'evidenceId':eid(part),'locator':i['locator'],'publisherRecord':i['publisherRecord']}
            for i,part in table_parts],
        'photos':[photo(primary_image,primary[0]),photo(peer_image,peer)],
        'candidates':[],'registeredPeer':peer,
        'additionalRegisteredPeerCount':len(matches)-1}
    for a,c,text,photos in candidate_parts:
        proof['photos'].extend(photo(p,i) for p,i in photos)
        proof['candidates'].append({'candidateId':digest([a['sourceSubjectId'],a['recordId'],a['citation']]),
            'name':a['name'],'sourceSubjectId':a['sourceSubjectId'],'recordId':a['recordId'],'locator':c['locator'],
            'sourceCitation':a['citation'],
            'citationEvidenceId':eid(text),'photoEvidenceIds':[eid(p) for p,_ in photos]})
    manifest={**common,'complete':True,'scopeSha256':question,'questionKey':question,
              'sourceProof':proof,'originalsSha256':digest(selectors),
              'originals':[{'id':digest([key,s]),**s} for s in selectors]}
    item={**common,'key':key,'kind':web.KIND,'targeted':True,'questionKey':question,
          'scopeSha256':question,'sourceSubjectId':row['subjectId'],'slot':view['slot']}
    return item,[*selectors,{'kind':web.MANIFEST,'role':'inspectionScope','page':None,
        'relatedSurfaceItem':key,'targetSubjectId':row['subjectId'],'questionKey':question,'sha256':question}],manifest


def packets(db,edition,inventory,section,found,entries,target=None):
    if not enabled() or edition['media_type']!='application/zip' or edition['sha256']!=edition.get('original_blob'):
        return []
    rows=[r for r in entries if r.get('subjectId') and (target is None or target==r['subjectId']) and
          any(v.get('relatedPhotographicSurfaceEvidence') for v in r.get('appearances',()))]
    if len(rows)>16:return []
    output=[]
    for row in rows:
        if sum(r.get('subjectId')==row['subjectId'] for r in entries)!=1:continue
        try:
            if p:=packet(db,edition,inventory,section,row,entries,found):output.append(p)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,IndexError,HTTPException):
            continue
    return sorted(output,key=lambda p:p[0]['key'])


def read(db,edition,inventory,section,item,spec,entries,found):
    wanted={k:v for k,v in spec.items() if k!='id'}
    matches=[(refs,m) for i,refs,m in packets(db,edition,inventory,section,found,entries,spec['targetSubjectId'])
             if i['key']==item and i['questionKey']==spec['questionKey']]
    if len(matches)!=1 or wanted not in matches[0][0] or spec['id']!=digest([item,wanted]):
        raise HTTPException(409,'related_surface_scope_stale')
    _,manifest=matches[0];ref=spec['sha256']
    if spec['kind']==web.MANIFEST:return canonical(manifest),'application/json',ref
    if spec.get('relatedPeer'):
        proof=manifest['sourceProof'];peer=proof['registeredPeer']
        if spec['kind']==web.IMAGE:return preview(peer_bytes(edition,peer),ref,retained_gallery=True),'image/jpeg',ref
        from website_related_surfaces import retained_member,MAX_HTML
        with ZipFile(blobs.path(edition['original_blob'])) as archive:
            for placement in peer['placements']:
                retained_member(archive,placement['source']['sourceSha256'],MAX_HTML)
        return canonical({'contract':profile.STRATEGY,**peer,
                    'registeredObservationSha256':proof['registeredObservationSha256']}),'application/json',ref
    originals=[r for source,refs in found for r in refs if source['key']==spec['archiveItemKey'] and
               digest([source['key'],r])==spec['archiveEvidenceId']]
    if len(originals)!=1:raise HTTPException(409,'related_surface_original_stale')
    original=originals[0]
    if spec['role']==profile.CANDIDATE_TEXT:
        candidate=unique([c for c in manifest['sourceProof']['candidates'] if c['citationEvidenceId']==spec['id']])
        return canonical(candidate_excerpt(edition,original,candidate)),'application/json',ref
    if spec['kind']==web.TEXT:return capture.block_evidence(edition,original)
    return preview(companions.reopen(original['galleryProvenance']),ref,retained_gallery=True),'image/jpeg',ref
