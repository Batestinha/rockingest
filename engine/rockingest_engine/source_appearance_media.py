"""Conservative source-view photo accounting, distinct from a verified public drawing.

An accepted envelope proves what was delivered, not which card a public
application currently displays. Missing evidence remains a per-view hold.
"""
from collections import Counter
from .website_catalog_frames import registered_frame
from .db import digest
from .fact_revisions import wire_digest

MAX_VIEWS=2048


def bound_root(payload,delivery,source,edition,original,climb):
    if not isinstance(payload,dict) or not delivery:return None
    if (payload.get('sourceId'),payload.get('sourceDocumentId'),payload.get('sourceSha256'),payload.get('climbId'),
            payload.get('revision'))!=(str(source),str(edition),original,climb,delivery['revision']):
        return None
    if payload.get('operation')!='UPSERT' or wire_digest(payload)!=delivery['payload_sha256']:return None
    return record_root(payload,climb)


def record_root(payload,climb):
    roots=[r for r in payload.get('records',()) if r.get('id')==climb]
    if len(roots)!=1 or 'referenceRevision' in roots[0]:return None
    return roots[0].get('fields')


def account(view,root,*,source,edition,delivery,frame=None,preparation=None,pages=()):
    """One exact source occurrence, without accounting by asset ID alone."""
    def held(reason):return {'state':'held','code':reason}
    if view.get('visibility')=='absent':
        return {'state':'verified_absent'} if view.get('absenceChecked') else held('source_appearance_visibility_unverified')
    if view.get('visibility')!='visible':
        return held('source_appearance_visibility_unverified')
    if not delivery:return held('source_appearance_climb_delivery_pending')
    if view.get('publicationCheck'):
        return {'state':'public_verified','publishedRevisionId':view['publicationCheck']['publishedRevisionId'],
                'publishedSha256':view['publicationCheck']['publishedSha256']}
    if isinstance(delivery,dict) and delivery.get('operation') not in (None,'UPSERT'):
        return held('source_appearance_current_receipt_unavailable')
    if root is None:return held('source_appearance_current_receipt_unavailable')
    photos=[p for p in root.get('media',()) if p.get('kind')=='PHOTO']
    clean=view.get('cleanPhoto') or {}
    if frame:
        matches=[m for m in photos if (m.get('assetId'),m.get('sha256'))==
                 (frame['catalogAssetId'],frame['projectedPhotoSha256']) and (m.get('imageView') or {}).get('role')=='ORIGINAL']
        if len(matches)==1:
            return {'state':'receipted','code':'source_appearance_public_photo_unverified','assetId':frame['catalogAssetId'],
                    'projectedSha256':frame['projectedPhotoSha256']}
        if not matches:return held('source_appearance_photo_not_in_current_receipt')
    if view.get('panel'):
        return held('source_appearance_panel_binding_unverified')
    if preparation and clean:
        claim=preparation.get('preparation') or {}
        if (claim.get('sourceId'),claim.get('sourceDocumentId'),claim.get('verificationId'),preparation.get('assetId'))==(
                str(source),str(edition),clean.get('verificationId'),clean.get('assetId')) and any(
                    p['number'] in claim.get('sourcePages',()) and p['sha256']==view['originalSha256'] for p in pages):
            actual=[m for m in photos if m.get('assetId')==clean['assetId'] and m.get('preparation')==claim and
                    m.get('sha256')==claim.get('outputSha256')]
            original=[m for m in photos if m.get('sha256')==claim.get('originalSha256') and
                      (m.get('imageView') or {}).get('role')=='ORIGINAL']
            if len(actual)==len(original)==1:
                return {'state':'receipted','code':'source_appearance_public_photo_unverified','assetId':clean['assetId'],
                        'projectedSha256':claim['originalSha256'],'cleanedSha256':claim['outputSha256']}
            if len(original)==1:
                return {'state':'receipted','code':'source_appearance_public_photo_unverified','assetId':original[0]['assetId'],
                        'projectedSha256':claim['originalSha256']}
            if not actual and not original:return held('source_appearance_photo_not_in_current_receipt')
    return held('source_appearance_photo_binding_unverified' if photos else 'source_appearance_photo_not_in_current_receipt')


def annotate(db,source,edition,rows,deliveries,*,candidates=None,section=None):
    # Candidate and accepted receipt projections are deliberately separate.
    views=[v for row in rows for v in row['appearances']]
    destination='assemblyPhoto' if candidates is not None else 'photoPublication'
    if not views:return
    if len(views)>MAX_VIEWS:
        for v in views:v[destination]={'state':'held','code':'source_appearance_photo_accounting_limit'}
        return
    # Only current delivered root fields; no complete payload/body fanout.
    ids=sorted({r['climbId'] for r in rows if r.get('climbId') in deliveries})
    roots={}
    if candidates is not None:
        deliveries={}
        for row in rows:
            candidate=candidates.get(row.get('subjectId'))
            if candidate and candidate.get('id')==row.get('climbId'):
                climb=candidate['id'];root=record_root(candidate,climb)
                if root is not None:roots[climb]=root;deliveries[climb]=True
    elif ids:
        for record in db.execute('''SELECT DISTINCT ON(o.climb_id) o.climb_id,o.revision,o.payload_sha256,
            o.payload->>'sourceId' AS source,o.payload->>'sourceDocumentId' AS edition,o.payload->>'sourceSha256' AS original,
            o.payload->>'climbId' AS root_id,rr.root->>'id' AS root_record_id,rr.n AS root_count,
            rr.root ? 'referenceRevision' AS reference_record,
            rr.root->'fields'->'media' AS media,o.receipt->>'revisionId' AS receipt_id
          FROM climb_outbox o CROSS JOIN LATERAL (
            SELECT count(*) n,jsonb_agg(r)->0 AS root
            FROM jsonb_array_elements(o.payload->'records') AS record_values(r) WHERE r->>'id'=o.climb_id
          ) rr WHERE source_id=%s AND version_id=%s AND state='delivered'
             AND receipt->>'payloadSha256'=payload_sha256 AND climb_id=ANY(%s)
          ORDER BY climb_id,revision DESC''',(source,edition['id'],ids)).fetchall():
            d=deliveries.get(record['climb_id'])
            if (d and (record['payload_sha256'],record['revision'],record['receipt_id'])==(d['payload_sha256'],d['revision'],d['revision_id'])
                    and (record['source'],record['edition'],record['original'],record['root_id'],record['root_record_id'])==
                    (str(source),str(edition['id']),edition['sha256'],record['climb_id'],record['climb_id'])
                    and record['root_count']==1 and not record['reference_record'] and isinstance(record['media'],list)):
                roots[record['climb_id']]={'media':record['media']}
    # Reopen only verification/registration metadata, not photo pixels.
    keys=sorted({v['cleanPhoto']['verificationId'] for v in views if v.get('cleanPhoto') and v['cleanPhoto'].get('verificationId')})
    preparations={}
    if keys:
        for u in db.execute('''SELECT id::text,receipt->>'assetId' AS asset_id,receipt->'preparation' AS preparation
            FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND id=ANY(%s::uuid[])
              AND completed_at IS NOT NULL AND error_code IS NULL AND receipt IS NOT NULL
              AND receipt->>'outcome'=receipt->'preparation'->>'outcome'
              AND receipt->>'outcome' IN ('CLEANED','ALREADY_CLEAN')''',(edition['id'],keys)).fetchall():
            preparations[u['id']]={'assetId':u['asset_id'],'preparation':u['preparation']}
    originals=sorted({v['originalSha256'] for v in views if v.get('originalSha256')})
    pages={}
    if originals:
        bound_pages=db.execute('''SELECT p.number,p.sha256 FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
             WHERE p.version_id=%s AND p.sha256=ANY(%s) AND p.blob=p.sha256 AND u.kind='foreground_photo_check'
             AND u.completed_at IS NOT NULL AND u.error_code IS NULL AND u.receipt->>'originalSha256'=p.sha256
             AND u.receipt->>'imageSha256'=p.image_blob AND u.receipt->>'sourceUrl'=p.url
             LIMIT 4097''',(edition['id'],originals)).fetchall()
        for p in bound_pages if len(bound_pages)<=4096 else ():
            pages.setdefault(p['sha256'],[]).append(p)
    cache={}
    for row in rows:
        delivery=deliveries.get(row.get('climbId'));root=roots.get(row.get('climbId'))
        repeated={k for k,n in Counter(v.get('originalSha256') for v in row['appearances']).items() if k and n>1}
        for v in row['appearances']:
            frame=None;prep=preparations.get((v.get('cleanPhoto') or {}).get('verificationId'))
            # Existing prepared/photo proof is cheaper and already sufficient.
            result=account(v,root,source=source,edition=edition['id'],delivery=delivery,preparation=prep,pages=pages.get(v.get('originalSha256'),()))
            if result['state']=='held' and delivery and root and v.get('galleryFrame') and v.get('visibility')=='visible':
                k=(section or row['section'],v['slot'],v['originalSha256'],digest(v['galleryFrame']))
                if k not in cache:
                    cache[k]=registered_frame(db,{'id':edition['id'],'source_id':source,'sha256':edition['sha256']},
                                              section or row['section'],{key:v[key] for key in ('slot','originalSha256','galleryFrame')})
                frame=cache[k]
                if frame:result=account(v,root,source=source,edition=edition['id'],delivery=delivery,frame=frame,preparation=prep,pages=pages.get(v.get('originalSha256'),()))
            if result['state']=='receipted' and v.get('originalSha256') in repeated and not frame:
                result={'state':'held','code':'source_appearance_repeated_frame_scope_unverified'}
            if candidates is not None:
                if result['state']=='receipted':
                    result={k:v for k,v in result.items() if k!='code'}
                    result['state']='candidate_bound'
                elif result['state']=='held':
                    result['code']=result['code'].replace('current_receipt','assembly_candidate').replace('climb_delivery_pending','climb_assembly_pending')
            v[destination]=result
