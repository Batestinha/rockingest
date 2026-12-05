"""Source inventory and per-appearance evidence for the deterministic importers."""
from uuid import UUID

from . import climb_requirements as requirements
from .db import digest, foreground_unit


def trace(db, version, resource, source, geometry, issues):
    basis = {**source, 'geometrySha256':digest(geometry) if geometry else None, 'issues':issues}
    row = requirements.require(db, version, resource, 'source_appearance_trace', basis)
    if geometry:
        receipt = {'originalSha256':source['originalSha256'], 'geometrySha256':basis['geometrySha256']}
        requirements.finish(db, row['id'], 'verified', receipt=receipt)
    elif row['state'] != 'blocked':
        requirements.finish(db, row['id'], 'blocked', reason=issues[0]['code'])
    return str(row['id'])


def absent(db,version,resource,evidence):
    row=requirements.require(db,version,resource,'source_appearance_visibility',evidence)
    if row['state']!='absent':
        requirements.finish(db,row['id'],'absent',receipt=evidence)
    return str(row['id'])


def inventory(db, version, section, entries, unresolved, *, basis, stage, documentary_holds=(),
              map_attachments=(), capture_scope=None, sector_subject_id=None):
    """Replace the current pointer atomically. Keep previous readings and proofs addressable."""
    data = {'section':section, 'entries':entries, 'unresolved':unresolved, 'basis':basis, 'stage':stage}
    if documentary_holds:
        data['documentaryMediaHolds'] = list(documentary_holds)
    if map_attachments:
        data['linkedMapAttachments'] = list(map_attachments)
    if capture_scope:
        data.update(captureScope=capture_scope,sectorSubjectId=sector_subject_id)
    key = digest(data)
    identifier = foreground_unit(db, version, 'source_entry_inventory', key, data)
    db.execute('''INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)
        ON CONFLICT(version_id,section) DO UPDATE SET inventory_id=excluded.inventory_id,updated_at=now()
        WHERE source_import_sections.inventory_id IS DISTINCT FROM excluded.inventory_id AND EXISTS (
            SELECT 1 FROM units previous WHERE previous.id=source_import_sections.inventory_id AND
            (previous.input->>'basis' IS DISTINCT FROM %s OR coalesce((previous.input->>'stage')::int,0)<=%s))''',
        (version,section,identifier,basis,stage))


def project_climb_ids(db, version, rows):
    """Read IDs already assigned by assembly, even before a reading saves stage 3."""
    missing = []
    for row in rows:
        if row.get('climbId'):
            continue
        row['climbId'] = None
        try:
            missing.append((row,str(UUID(row.get('subjectId')))))
        except (TypeError, ValueError, AttributeError):
            continue
    identities = {}
    if missing:
        identities = {str(r['subject_id']):r['climb_id'] for r in db.execute(
            """SELECT subject_id,min(climb_id) climb_id FROM climb_assemblies
               WHERE version_id=%s AND subject_id=ANY(%s::uuid[])
               GROUP BY subject_id HAVING count(DISTINCT climb_id)=1""",
            (version, sorted({key for _,key in missing})))}
    for row,key in missing:
        row['climbId'] = identities.get(key)



def report(db, source, version=None, *, offset=0, limit=50, section=None, history_inventory=None, include_historical_receipts=True):
    edition = db.execute('''SELECT id,sha256,media_type FROM versions WHERE source_id=%s AND
        ((%s::uuid IS NULL AND current) OR id=%s)''',(source,version,version)).fetchone()
    if not edition:
        raise LookupError('source_version_not_found')
    version=edition['id']
    from . import website_inventory_continuity as continuity
    website = edition.get('media_type')=='application/zip'
    if history_inventory is not None:
        if not website or not section:
            raise LookupError('retained_inventory_not_found')
        return continuity.historical(db,version,section,history_inventory,offset=offset,limit=limit,source=source)
    sections=db.execute('''SELECT u.input,s.updated_at FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
        WHERE s.version_id=%s AND (%s::text IS NULL OR s.section=%s) ORDER BY s.section''',(version,section,section)).fetchall()
    rows=[{**entry,'section':s['input']['section']} for s in sections for entry in s['input']['entries']]
    histories=continuity.summaries(db,version,[s['input']['section'] for s in sections]) if website else {}
    pending={name:history['state'] for name,history in histories.items() if history and
             history.get('state') in ('refresh_pending','optics_current_delivery_pending')}
    retained_counts,retained_receipts=continuity.historical_receipt_counts(db,source,version,histories) if pending and include_historical_receipts else ({},{})
    project_climb_ids(db,version,[row for row in rows if row['section'] not in pending])
    for row in rows:
        if row['section'] in pending:
            # No current authorized delivery association is projected while
            # this basis is incomplete; any receipts remain historical.
            row['inventoryState']=pending[row['section']]
            row['climbId']=None
    deliveries={r['climb_id']:r for r in db.execute('''SELECT DISTINCT ON (climb_id) climb_id,payload_sha256,revision,
        receipt->>'revisionId' AS revision_id,receipt->>'operation' AS operation
        FROM climb_outbox WHERE version_id=%s AND state='delivered' AND receipt->>'payloadSha256'=payload_sha256
        ORDER BY climb_id,revision DESC''',(version,))}
    from .owner_delivery_refusal import current_entries
    current_entries(db,source,version,edition.get('sha256'),[r for r in rows if 'inventoryState' not in r],deliveries)
    checks={(r['resource_key'],r['input']['preparation'],r['input']['payloadSha256']):r['receipt']
            for r in db.execute("""SELECT resource_key,input,receipt FROM climb_requirements
                WHERE version_id=%s AND kind='source_appearance_publication' AND state='verified'
                ORDER BY updated_at""",(version,))}
    absence_ids=[v['visibilityRequirementId'] for row in rows for v in row['appearances'] if v.get('visibilityRequirementId')]
    absences={str(r['id']):r['receipt'] for r in db.execute("""SELECT id,receipt FROM climb_requirements
             WHERE version_id=%s AND kind='source_appearance_visibility' AND state='absent' AND id=ANY(%s::uuid[])""",
             (version,absence_ids))} if absence_ids else {}
    latest = db.execute('SELECT publication_observation FROM climb_reconciliation WHERE source_id=%s',(source,)).fetchone()
    observed = (latest or {}).get('publication_observation') or {}
    if observed.get('sourceVersion')!=str(version):
        observed={}
    documentary = [row for row in rows if row.get('documentaryPhotos')]
    if documentary:
        from .documentary_publication import photo_status, sealed_media
        heads = (observed.get('documentaryHeads') or {}) if edition.get('sha256') and observed.get('sourceSha256')==edition['sha256'] else {}
        sealed = sealed_media(db,source,version,edition.get('sha256'),deliveries,heads,documentary)
        for row in documentary:
            row['documentaryPhotos'] = [dict(photo) for photo in row['documentaryPhotos']]
            for photo in row['documentaryPhotos']:
                status,reason = photo_status(row,photo,deliveries,heads,sealed)
                photo['status'] = status
                if reason:
                    photo['statusReason'] = reason
                else:
                    photo.pop('statusReason',None)
    groups={}
    for row in rows:
        delivery=deliveries.get(row.get('climbId'))
        if 'inventoryState' in row:
            row['priorOwnerReceipt']=retained_receipts.get(row.get('subjectId'))
        row['ownerReceipt']={'payloadSha256':delivery['payload_sha256'],'revision':delivery['revision']} if delivery else None
        views=row['appearances']
        for view in views:
            proof=checks.get((view.get('traceRequirementId'),
                view.get('cleanPhoto',{}).get('verificationId'),delivery['payload_sha256'] if delivery else None))
            published=observed.get('publishedDrawings',{}).get(row.get('climbId'),[])
            view['publicationCheck']=proof if 'inventoryState' not in row and proof and [proof.get('publishedRevisionId'),proof['publishedSha256']] in published else None
            if view.get('visibility')=='absent':
                drawn=observed.get('drawnSourcePhotos',{}).get(row.get('climbId'))
                proof=absences.get(view.get('visibilityRequirementId')) or {}
                receiver_photo=proof.get('receiverOriginalSha256')
                view['absenceChecked']=bool('inventoryState' not in row and proof==view.get('visibilityEvidence') and proof.get('originalSha256')==view['originalSha256']
                    and proof.get('number')==view['number'] and proof.get('subjectId')==row.get('subjectId') and receiver_photo and drawn is not None
                    and None not in drawn and receiver_photo not in drawn)
        omission=observed.get('verifiedOmissions',{}).get(row.get('climbId'),{})
        if 'inventoryState' not in row and row.get('namedVariant') and not views and omission.get('element')=='line':
            row['verifiedLineOmission']=omission
        row['allViewsChecked']=bool(delivery and not row.get('assemblyErrors') and not row.get('appearanceHolds') and not row.get('ownerDeliveryRefusals') and
            (row.get('verifiedLineOmission') or (any(v['publicationCheck'] for v in views) and
                all(v['publicationCheck'] or v.get('absenceChecked') for v in views))))
        groups.setdefault(row.get('subjectId') or row.get('sourceRowKey') or (row['section'],row['place'],row['number'],row['name']),[]).append(row)
    if website:
        from .source_appearance_media import annotate
        annotate(db,source,edition,[r for r in rows if 'inventoryState' not in r],deliveries)
        for row in rows:
            if 'inventoryState' in row:
                for v in row['appearances']:
                    v['photoPublication']={'state':'held','code':'source_appearance_inventory_refresh_pending'}
    overview_subjects={}
    for row in rows:
        if row.get('subjectId'):
            for citation in row.get('overviewCitations',[]):
                overview_subjects.setdefault(digest(citation),set()).add(row['subjectId'])
    summaries=[]
    overview_count=0
    for s in sections:
        remaining=[]
        for item in s['input']['unresolved']:
            if item.get('code')=='overview_identity_unverified':
                overview_count+=1
                if len(overview_subjects.get(digest(item['source']),()))==1:
                    continue
            remaining.append(item)
        summaries.append({'section':s['input']['section'],'lastChange':s['updated_at'],'unresolved':remaining})
        if holds := s['input'].get('documentaryMediaHolds'):
            summaries[-1]['documentaryMediaHolds'] = holds
        if attachments := s['input'].get('linkedMapAttachments'):
            summaries[-1]['linkedMapAttachments'] = attachments
        if history:=histories.get(s['input']['section']):
            summaries[-1]['inventoryContinuity']=history
            if s['input']['section'] in retained_counts:
                summaries[-1]['inventoryContinuity']['retainedSameEditionAcknowledgments']=retained_counts[s['input']['section']]
        if capture_scope := s['input'].get('captureScope'):
            summaries[-1]['captureScope'] = capture_scope
    jobs=db.execute("""SELECT input->>'step' step,state,attempts,due_at,outcome,updated_at FROM source_import_runs
        WHERE version_id=%s AND state<>'superseded' ORDER BY updated_at""",(version,)).fetchall()
    photos = [photo for row in documentary for photo in row['documentaryPhotos']]
    media_holds = sum(len(s.get('documentaryMediaHolds',())) for s in summaries)
    unknown_media = {(s['section'],hold.get('slot'),hold.get('code')) for s in summaries
                     for hold in s.get('documentaryMediaHolds',())}
    unknown_media.update((row['section'],photo.get('slot'),photo['statusReason']) for row in documentary
                         for photo in row['documentaryPhotos'] if photo['status']=='held')
    return {'versionId':str(version),'identified':len(groups),'received':sum(any(r['ownerReceipt'] for r in g) for g in groups.values()),
            'priorReceivedDuringRefresh':len(retained_receipts),
            'allViewsChecked':sum(all(r['allViewsChecked'] for r in g) for g in groups.values()),'runs':jobs,
            'unresolvedSourceReadings':sum(len(s['unresolved']) for s in summaries),'overviewPlacements':overview_count,
            'entries':rows[offset:offset+limit],'totalEntries':len(rows),'sections':summaries,
            **({'documentaryMedia':{'documented':len(photos),'supplied':sum(bool(p.get('assetId')) for p in photos),
                                     'received':sum(p['status']=='received' for p in photos),
                                     'pending':sum(p['status']=='pending' for p in photos),
                                     'sourceUnresolved':len(unknown_media),'holds':media_holds}} if photos or media_holds else {})}
