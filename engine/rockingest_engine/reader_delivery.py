"""Bind narrowly scoped Rules 8 interpretations to ordinary reader evidence."""
import re

from .db import stable_id
from .fact_revisions import wire_digest

POLICY = 'rockingest.reader-pending-source-line.v1'
LINE_REASON = 'Source line requires independent verification'
LINE_ERRORS = frozenset(('pending_work:line','recovery_stalled:line','required_work_failed:omission:line'))
HEX = re.compile(r'[a-f0-9]{64}\Z')


def canonical_source_fact(row, version, subject):
    fact = row['payload']
    citation = fact.get('citation') or {}
    return (fact.get('sourceSubjectId')==subject and fact.get('sourceVersionId')==str(version['id']) and
            citation.get('sourceDocumentId')==str(version['id']) and fact.get('operation')=='upsert' and
            isinstance(citation.get('evidenceSha256'),str) and HEX.fullmatch(citation['evidenceSha256']))


def current_inventory(db, version, section, subject):
    row = db.execute('''SELECT u.input->'entries' AS entries FROM versions v
        JOIN source_import_sections s ON s.version_id=v.id AND s.section=%s
        JOIN units u ON u.id=s.inventory_id AND u.kind='source_entry_inventory' AND u.version_id=v.id
        WHERE v.id=%s AND v.source_id=%s AND v.current AND v.sha256=%s AND v.original_blob=v.sha256
          AND u.input->>'section'=s.section AND u.input->>'stage' IN ('1','2','3')''',
        (section,version['id'],version['source_id'],version['sha256'])).fetchone()
    if not row or not isinstance(row['entries'],list) or len(row['entries'])>500:
        return None
    found = [entry for entry in row['entries'] if entry.get('subjectId')==subject and not entry.get('namedVariant')]
    return found[0] if len(found)==1 else None


def registered_frame(db,version,original):
    from .climb_assets import asset_id
    pages = db.execute('''SELECT p.id,p.number,p.url,p.image_blob,p.width,p.height,u.receipt FROM pages p
        JOIN units u ON u.id=p.unit_id AND u.kind='foreground_photo_check' AND u.version_id=p.version_id
        WHERE p.version_id=%s AND p.sha256=%s AND p.blob=p.sha256 LIMIT 2''',(version['id'],original)).fetchall()
    if len(pages)!=1:
        return None
    page, = pages
    projected = page['image_blob']
    receipt = page['receipt'] or {}
    expected = {'originalSha256':original,'imageSha256':projected,'sourceUrl':page['url']}
    if (not page['url'] or not isinstance(projected,str) or not HEX.fullmatch(projected) or
            any(receipt.get(k)!=value for k,value in expected.items())):
        return None
    identifier = asset_id(projected)
    catalog = db.execute('''SELECT sha256,image_blob,width,height,mime_type,receipt FROM climb_media_assets
        WHERE asset_id=%s''',(identifier,)).fetchone()
    if not catalog or (catalog['sha256'],catalog['image_blob'],catalog['mime_type'],catalog['width'],catalog['height'])!=(
            projected,projected,'image/jpeg',page['width'],page['height']):
        return None
    grant = catalog['receipt'] or {}
    expected = {'schemaVersion':1,'contract':'rocksuite.photo-asset.receipt.v1','assetId':identifier,
                'sha256':projected,'width':page['width'],'height':page['height'],'mimeType':'image/jpeg'}
    if (any(grant.get(k)!=value for k,value in expected.items()) or type(grant.get('byteSize')) is not int or
            not 0<grant['byteSize']<=32*1024**2 or
            grant.get('receiptSha256')!=wire_digest({k:v for k,v in grant.items() if k!='receiptSha256'})):
        return None
    return {'pageId':str(page['id']),'page':page['number'],'originalPhotoSha256':original,
            'projectedPhotoSha256':projected,'sourceUrl':page['url'],
            'catalogAssetId':identifier,'catalogReceiptSha256':grant['receiptSha256']}


def blocked_appearances(db,version,row):
    views = row.get('appearances') or []
    if len(views)>80:
        return []
    association = row.get('websiteCliffAssociation')
    original = None
    if association:
        from .guide_legend_cliff import current
        if current(db,version,association):
            original = association['original']

    def held_extent(view):
        if view.get('extent')=='partial' and not view.get('panel'):
            return True
        panel = view.get('panel') or {}
        return bool(original and original['trace']=='blocked' and view.get('originalSha256')==original['originalSha256'] and
                    view.get('slot')==original['slot'] and view.get('traceRequirementId')==original['traceRequirementId'] and
                    panel.get('panelId')==original['panelId'] and not panel.get('solidStroke') and
                    any(issue.get('code')=='composite_panel_trace_unverified' and issue.get('panelId')==original['panelId']
                        for issue in view.get('issues',())))

    # A true sibling absence does not erase the visible, unfinished placement.
    held = [v for v in views if v.get('trace')=='blocked' and v.get('visibility')=='visible' and
            held_extent(v) and v.get('traceRequirementId') and
            v.get('number')==row.get('number') and isinstance(v.get('originalSha256'),str) and
            HEX.fullmatch(v['originalSha256']) and type(v.get('slot')) is int and v['slot']>0 and
            isinstance(v.get('source'),dict) and v['source'] and v.get('issues')]
    if not held or any(sum(peer.get('slot')==view['slot'] for peer in views)!=1 for view in held):
        return []
    accepted = []
    for view in sorted(held,key=lambda value:value['slot']):
        req = db.execute('''SELECT input,state,receipt FROM climb_requirements WHERE version_id=%s AND id=%s
            AND kind='source_appearance_trace' ''',(version['id'],view['traceRequirementId'])).fetchone()
        expected = {**{k:view[k] for k in ('originalSha256','slot','number','source','issues')},
                    'subjectId':row['subjectId'],'geometrySha256':None}
        if (req and req['state']=='blocked' and req['receipt'] is None and
                all(req['input'].get(k)==v for k,v in expected.items()) and
                (frame:=registered_frame(db,version,view['originalSha256']))):
            accepted.append({'traceRequirementId':str(view['traceRequirementId']),'frame':frame,
                             'view':{k:view.get(k) for k in ('slot','originalSha256','number','source','issues','extent')}})
    return accepted


def existing_drawn_originals(fields):
    drawn = set()
    for drawing in (fields.get('climb') or {}).get('drawings',()):
        matches = [media for media in fields.get('media',()) if media.get('kind')=='PHOTO' and
                   (media.get('assetId'),media.get('sha256'))==(drawing.get('photoId'),drawing.get('photoSha256'))]
        if len(matches)!=1:
            return None
        original = (matches[0].get('preparation') or {}).get('originalSha256')
        if not isinstance(original,str) or not HEX.fullmatch(original):
            return None
        drawn.add(original)
    # A legacy original topology illustration has no attributable preparation.
    # Withhold the pending projection unless all own line media is attributable.
    for media in fields.get('media',()):
        if media.get('kind')=='TOPO':
            original = (media.get('preparation') or {}).get('originalSha256')
            if not isinstance(original,str) or not HEX.fullmatch(original):
                return None
            drawn.add(original)
    return drawn


def missing_line(db,version,candidate,raw_rows,section):
    if (not section or version.get('media_type')!='application/zip' or candidate.get('_workId') or
            'photograph' in candidate.get('missing',()) or not candidate.get('records')):
        return None
    root = candidate['records'][0]
    fields = root['fields']
    climb = fields.get('climb') or {}
    if (not climb.get('rockId') or climb.get('ownership')!='ROCK' or
            any(omission['element']=='line' for omission in climb.get('omissions',())) or
            not fields.get('printedLabel') or (drawn:=existing_drawn_originals(fields)) is None):
        return None
    subject = candidate['subjectId']
    row = current_inventory(db,version,section,subject)
    if (not row or row.get('number')!=fields['printedLabel'] or row.get('climbId') not in (None,root['id']) or
            not (held:=blocked_appearances(db,version,row))):
        return None
    labels = sorted({str(r['revision_id']) for r in raw_rows if canonical_source_fact(r,version,subject) and
                     r['payload'].get('field')=='source_label' and not r['payload'].get('uncertain') and
                     r['payload'].get('value')==row['number'] and str(r['revision_id']) in root['evidenceIds']})
    if not labels:
        return None
    readings = []
    for appearance in held:
        frame = appearance['frame']
        hashes = {field:frame[field] for field in ('originalPhotoSha256','projectedPhotoSha256')}
        if hashes['projectedPhotoSha256'] in drawn:
            continue
        statement = {'key':stable_id(POLICY,version['id'],subject,'line',hashes['originalPhotoSha256']),
                     'element':'line','status':'PENDING','reason':LINE_REASON,
                     'source':{'sourceDocumentId':str(version['id']),'sourceSha256':version['sha256'],
                               'evidenceIds':labels,**hashes}}
        readings.append({**appearance,'statement':statement})
    if (not readings or any(len({r['statement']['source'][field] for r in readings})!=len(readings)
                            for field in ('originalPhotoSha256','projectedPhotoSha256'))):
        return None
    return {'section':section,'sourceSubjectId':subject,'readings':readings}


def bind_line(candidate, binding):
    if set(candidate['errors'])-LINE_ERRORS:
        return
    climb = candidate['records'][0]['fields']['climb']
    if (any(o['element']=='line' for o in climb.get('omissions',())) or
            any(record.get('unverified') for record in candidate['records'])):
        return
    climb['processing'] = [reading['statement'] for reading in binding['readings']]
    candidate.setdefault('readerDelivery',{})['line'] = binding
    candidate['readerDelivery']['lineBlockers'] = candidate['errors']
    candidate['errors'] = []


def keep_only_authorized_combination(candidate):
    witness = candidate.get('readerDelivery') or {}
    if not witness.get('line') or not (candidate['errors'] or candidate.get('humanReview') and not witness.get('cliff')):
        return
    candidate['records'][0]['fields']['climb'].pop('processing',None)
    candidate['errors'] = sorted(set(candidate['errors'])|set(witness.pop('lineBlockers')))
    del witness['line']
    if not witness:
        del candidate['readerDelivery']


def assessed_scope(candidate):
    return {**candidate,'missing':[part for part in candidate['missing'] if part!='line']}


def spatial_unknown(record):
    spatial = record['fields'].get('spatial') or {}
    return spatial.get('precision')=='UNKNOWN' and not any(spatial.get(k) for k in ('point','footprint','measurements'))


def known_position(record,version,rows,subject):
    if spatial_unknown(record):
        return True
    spatial = record['fields'].get('spatial') or {}
    own = set(spatial.get('evidenceIds') or ())
    supported = {str(row['revision_id']) for row in rows if canonical_source_fact(row,version,subject) and
                 row['payload'].get('field') in ('map_position','spatial_observation') and
                 not row['payload'].get('uncertain') and str(row['revision_id']) in record['evidenceIds']}
    return bool(own and own<=supported)


def marked_cliff(version,candidate,rows,owner):
    from .pending_delivery import doubtful
    from .climb_assembly import context_reference
    if not candidate.get('records') or version.get('media_type')!='application/zip':
        return None
    root,*context = candidate['records']
    fields = root['fields']
    climb = fields.get('climb') or {}
    rock = climb.get('rockId')
    subject = candidate['subjectId']
    if (fields.get('kind')!='ROUTE' or not rock or fields.get('parentId')!=rock or climb.get('ownership')!='ROCK' or
            not known_position(root,version,rows,subject)):
        return None
    cliffs = [record for record in context if record['id']==rock and record['fields']['kind']=='CLIFF']
    if len(cliffs)!=1:
        return None
    cliff, = cliffs
    relations = [row for row in rows if canonical_source_fact(row,version,subject) and
                 row['payload'].get('field')=='subject_relation' and doubtful(row['payload']) and
                 isinstance(row['payload'].get('value'),dict) and row['payload']['value'].get('relation')=='parent' and
                 str(row['revision_id']) in root['evidenceIds']]
    if len(relations)!=1:
        return None
    witness = relations[0]
    parent = witness['payload']['value'].get('targetSourceSubjectId')
    source_id = str(version['source_id'])
    existing = [state['record'] for state in owner.get('records',()) if state['record']['id']==rock]
    if len(existing)>1 or not parent:
        return None
    reference = None
    if existing:
        record, = existing
        pair = f'climbing_ingest:{source_id}:{parent}',rock
        if (record.get('stage')=='ARCHIVED' or record.get('kind')!='CLIFF' or
                sum(tuple(alias)==pair for alias in owner.get('aliases',()))!=1 or
                {s['subjectId'] for s in record.get('sources',()) if s['sourceId']==source_id}!={parent} or
                record['parentId']!=cliff['fields']['parentId']):
            return None
        reference = context_reference(record)
    else:
        subjects = {s['subjectId'] for s in cliff['fields'].get('sources',()) if s['sourceId']==source_id}
        if 'referenceRevision' in cliff or subjects!={parent} or not spatial_unknown(cliff):
            return None
        names = {cliff['fields'].get('name'),cliff['fields'].get('printedLabel')}-{None,''}
        if not any(canonical_source_fact(row,version,parent) and not doubtful(row['payload']) and
                   row['payload'].get('field') in ('name','source_label') and
                   isinstance(row['payload'].get('value'),str) and row['payload']['value'] in names and
                   str(row['revision_id']) in cliff['evidenceIds'] for row in rows):
            return None
    mark = {'field':'climb','key':'rockId','reason':'DOUBTFUL' if witness['payload'].get('uncertain') else 'SETTLED_UNREVIEWED',
            'evidenceIds':[str(witness['revision_id'])]}
    return {'statement':mark,'cliffId':rock,'cliffSubjectId':parent,'rootId':root['id'],'reference':reference}


def record_cliff_mark(candidate,binding):
    root,*context = candidate['records']
    index = next(i for i,record in enumerate(context,1) if record['id']==binding['cliffId'])
    cliff = candidate['records'][index]
    evidence = binding['statement']['evidenceIds']
    if binding['reference']:
        candidate['records'][index] = binding['reference']
    else:
        cliff['evidenceIds'] = sorted(set(cliff['evidenceIds'])|set(evidence))
    root['unverified'] = sorted([*root.get('unverified',()),binding['statement']],
                                key=lambda mark:(mark['field'],mark.get('key','')))
    candidate.setdefault('readerDelivery',{})['cliff'] = binding
    candidate['humanReview'] = 'REQUIRED'


def evidence_fingerprint(candidate):
    witness = candidate.get('readerDelivery')
    return wire_digest({key:value for key,value in witness.items() if key!='lineBlockers'}) if witness else None


def automatic_source(db,version):
    from .operation_modes import source_automatic_sql
    record = db.execute(f'''SELECT {source_automatic_sql()} automatic FROM versions v
        JOIN sources s ON s.id=v.source_id WHERE v.id=%s''',(version['id'],)).fetchone()
    return bool(record and record['automatic'])


def assembly_fields(candidate):
    witness = candidate.get('readerDelivery')
    if not witness:
        return {'rulesVersion':6}
    from .reader_delivery_capabilities import RULES
    result = {'rulesVersion':RULES}
    if witness.get('cliff'):
        result['publication'] = 'MARKED_PENDING'
    return result


def recheck(db,version,candidate,rows,owner):
    expected = candidate.get('readerDelivery') or {}
    if line:=expected.get('line'):
        if not automatic_source(db,version) or missing_line(db,version,candidate,rows,line['section'])!=line:
            return False
    if cliff:=expected.get('cliff'):
        from .operation_modes import approves_doubts
        if not approves_doubts(db) or marked_cliff(version,candidate,rows,owner)!=cliff:
            return False
    return True


def pending_photo_bindings(candidate,payload):
    root = next((record for record in payload.get('records',()) if record['id']==payload['climbId']),{})
    processing = (root.get('fields',{}).get('climb') or {}).get('processing',())
    scoped = [entry for entry in processing if {'originalPhotoSha256','projectedPhotoSha256'}&entry.get('source',{}).keys()]
    line = (candidate.get('readerDelivery') or {}).get('line') or {}
    witnessed = line.get('readings') or []
    if not scoped and not witnessed:
        return []
    if len(scoped)!=len(witnessed) or scoped!=[item['statement'] for item in witnessed]:
        raise ValueError('reader_pending_photo_binding_changed')
    bindings = []
    for entry,item in zip(scoped,witnessed,strict=True):
        source = entry['source']
        proof = item['frame']
        if ((source['sourceDocumentId'],source['sourceSha256'])!=(payload['sourceDocumentId'],payload['sourceSha256']) or
                (proof['originalPhotoSha256'],proof['projectedPhotoSha256'])!=(source.get('originalPhotoSha256'),
                                                                              source.get('projectedPhotoSha256'))):
            raise ValueError('reader_pending_photo_binding_changed')
        bindings.append({'key':entry['key'],'sourceDocumentId':source['sourceDocumentId'],'sourceSha256':source['sourceSha256'],
                         **{key:proof[key] for key in ('originalPhotoSha256','projectedPhotoSha256','catalogAssetId',
                                                      'catalogReceiptSha256')}})
    return bindings
