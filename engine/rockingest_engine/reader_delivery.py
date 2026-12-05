"""Bind narrowly scoped Rules 8 interpretations to ordinary reader evidence."""
import re

from .db import stable_id
from .fact_revisions import wire_digest

POLICY = 'rockingest.reader-pending-source-line.v1'
LINE_REASON = 'Source line requires independent verification'
LINE_CLEANUP_REASON = 'The verified source line awaits independent photograph cleanup before display'
PANEL_CLEANUP_HOLDS = frozenset(('historical_panel_clean_background_unverified',
                                 'historical_panel_unaccounted_neutral_or_access_ink'))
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


def repeated_presence(view, row):
    """An independently read numbered ink attachment is not geometry.

    This additive admission is only for a still-missing line. Do not revise
    already drawn roots merely because a new membership observation exists.
    """
    proof = view.get('pendingLinePresence')
    if not isinstance(proof,dict) or any(view.get(k) for k in
            ('panel','embeddedKey','overlaidKey','sideLegend','unregisteredPanorama','crossViewWall')):
        return False
    if (proof.get('recipe')!='repeated-caption-number-attached-ink-v1' or
            proof.get('originalSha256')!=view.get('originalSha256') or
            proof.get('number')!=view.get('number') or proof.get('number')!=row.get('number') or
            not row.get('name') or proof.get('caption')!=view.get('quote') or
            proof.get('captionSource')!=view.get('source')):
        return False
    markers,attachments=proof.get('verifiedMarkers'),proof.get('attachments')
    if not (isinstance(markers,list) and 2<=len(markers)<=12 and isinstance(attachments,list) and
            1<=len(attachments)<=len(markers) and all(isinstance(m,dict) and m.get('label')==view.get('number') for m in markers)):
        return False
    positions=[(m.get('x'),m.get('y')) for m in markers]
    if (not all(all(type(v) in (int,float) and 0<v<1 for v in pt) for pt in positions) or
            len(set(positions))!=len(markers)):
        return False
    issues=view.get('issues',())
    return (any(i.get('code')=='disconnected_numbered_markers' for i in issues) and
            all(isinstance(a,dict) and a.get('marker') in markers and isinstance(a.get('crop'),dict) and
                a['crop'].get('sourceOriginalSha256')==view.get('originalSha256') and
                isinstance(a['crop'].get('sha256'),str) and HEX.fullmatch(a['crop']['sha256']) and
                any(i.get('code')=='captioned_repeated_number_ink_present_full_trace_unverified' and
                    i.get('crop')==a['crop'] and i.get('label')==view.get('number') for i in issues)
                for a in attachments))



def reopen_presence(view):
    proof=view.get('pendingLinePresence')
    if not proof:
        return True
    if not isinstance(proof,dict) or not isinstance(proof.get('attachments'),list) or not 1<=len(proof['attachments'])<=12:
        return False
    from hashlib import sha256
    import struct
    from . import blobs
    for attachment in proof['attachments']:
        try:
            crop=attachment['crop']
            with blobs.path(crop['sha256']).open('rb') as stream:
                raw=stream.read(512*1024+1)
            if (len(raw)>512*1024 or len(raw)<24 or raw[:8]!=b'\x89PNG\r\n\x1a\n' or raw[12:16]!=b'IHDR' or
                    list(struct.unpack('>II',raw[16:24]))!=crop['pixels'] or sha256(raw).hexdigest()!=crop['sha256']):
                return False
        except (OSError,KeyError,TypeError):
            return False
    return True


def pending_panel_cleanup(view):
    hold=view.get('photoHold') or {}; panel=view.get('panel') or {}
    return bool(view.get('trace')=='verified' and view.get('visibility')=='visible' and
                panel.get('panelId') and panel.get('solidStroke') and not view.get('cleanPhoto') and
                view.get('issues')==[] and hold.get('reason') in PANEL_CLEANUP_HOLDS and
                isinstance(hold.get('inputSha256'),str) and HEX.fullmatch(hold['inputSha256']))


def pending_gallery_views(row,*,db=None,version=None,section=None):
    """Visible incomplete paths with one scoped whole-photo appearance per slot."""
    views = row.get('appearances') or []
    if len(views)>80:
        return []
    association = row.get('websiteCliffAssociation')
    original = None
    if (association and db is not None and version and
            association.get('section')==section and association.get('sourceSubjectId')==row.get('subjectId')):
        from .guide_legend_cliff import current
        if current(db,version,association):
            original = association['original']

    from . import website_historical_photo_presence as historical

    def held_extent(view):
        if historical.occurrence(row,view)==view.get('historicalPhotoPresence') and view.get('historicalPhotoPresence'):
            return True
        if view.get('extent')=='partial' and not view.get('panel'):
            return True
        if repeated_presence(view,row) and not any(peer.get('trace')=='verified' for peer in views):
            return True
        panel = view.get('panel') or {}
        return bool(original and original['trace']=='blocked' and view.get('originalSha256')==original['originalSha256'] and
                    view.get('slot')==original['slot'] and view.get('traceRequirementId')==original['traceRequirementId'] and
                    panel.get('panelId')==original['panelId'] and not panel.get('solidStroke') and
                    any(issue.get('code')=='composite_panel_trace_unverified' and issue.get('panelId')==original['panelId']
                        for issue in view.get('issues',())))

    # A true sibling absence does not erase the visible, unfinished placement.
    held = [v for v in views if ((v.get('trace')=='blocked' and v.get('visibility')=='visible' and
            held_extent(v) and v.get('issues')) or pending_panel_cleanup(v)) and v.get('traceRequirementId') and
            (v.get('number')==row.get('number') or v.get('historicalPhotoPresence') and historical.occurrence(row,v)==v['historicalPhotoPresence']) and isinstance(v.get('originalSha256'),str) and
            HEX.fullmatch(v['originalSha256']) and type(v.get('slot')) is int and v['slot']>0 and
            isinstance(v.get('source'),dict) and v['source']]
    if any(sum(peer.get('slot')==view['slot'] for peer in views)!=1 for view in held):
        return []
    return sorted(held,key=lambda value:value['slot'])


def gallery_projection(view):
    """Project an independently eligible appearance to its whole original gallery occurrence."""
    return {key:view[key] for key in ('slot','originalSha256','galleryFrame')}


def blocked_appearances(db,version,row,section):
    from .website_catalog_frames import registered_frame
    from . import website_historical_photo_presence as historical

    accepted = []
    for view in pending_gallery_views(row,db=db,version=version,section=section):
        req = db.execute('''SELECT input,state,receipt FROM climb_requirements WHERE version_id=%s AND id=%s
            AND kind='source_appearance_trace' ''',(version['id'],view['traceRequirementId'])).fetchone()
        expected = {**{k:view[k] for k in ('originalSha256','slot','number','source','issues')},
                    'subjectId':row['subjectId'],'geometrySha256':None}
        if view.get('pendingLinePresence'):
            expected['pendingLinePresence']=view['pendingLinePresence']
        cleanup=pending_panel_cleanup(view)
        if cleanup:
            from .reader_local_cliff_pending import verified_trace
            held=verified_trace(req,view,row['subjectId'])
        else:
            held=(req and req['state']=='blocked' and req['receipt'] is None and
                  all(req['input'].get(k)==v for k,v in expected.items()))
        historical_proof=view.get('historicalPhotoPresence')
        if (not held or not reopen_presence(view) or historical_proof and not historical.reopen(historical_proof) or
                not view.get('galleryFrame') or not (frame:=registered_frame(db,version,section,gallery_projection(view)))):
            if historical_proof:continue
            return []
        witness={k:view.get(k) for k in ('slot','originalSha256','number','source','issues','extent')}
        if 'pendingLinePresence' in view:
            witness['pendingLinePresence']=view['pendingLinePresence']
        if historical_proof:witness['historicalPhotoPresence']=historical_proof
        if cleanup:
            witness.update(trace='verified',panelId=view['panel']['panelId'],photoHold=view['photoHold'],
                           geometrySha256=req['receipt']['geometrySha256'])
        accepted.append({'traceRequirementId':str(view['traceRequirementId']),'frame':frame,'view':witness})
    return accepted


def existing_drawn_originals(fields,version):
    drawn,pages = set(),set()
    for drawing in (fields.get('climb') or {}).get('drawings',()):
        matches = [media for media in fields.get('media',()) if media.get('kind')=='PHOTO' and
                   (media.get('assetId'),media.get('sha256'))==(drawing.get('photoId'),drawing.get('photoSha256'))]
        if len(matches)!=1:
            return None
        preparation = matches[0].get('preparation') or {}
        original = preparation.get('originalSha256')
        if not isinstance(original,str) or not HEX.fullmatch(original):
            return None
        drawn.add(original)
        if preparation.get('sourceDocumentId')==str(version['id']):
            pages.update(preparation.get('sourcePages',()))
    # A legacy original topology illustration has no attributable preparation.
    # Withhold the pending projection unless all own line media is attributable.
    for media in fields.get('media',()):
        if media.get('kind')=='TOPO':
            preparation = media.get('preparation') or {}
            original = preparation.get('originalSha256')
            if not isinstance(original,str) or not HEX.fullmatch(original):
                return None
            drawn.add(original)
            if preparation.get('sourceDocumentId')==str(version['id']):
                pages.update(preparation.get('sourcePages',()))
    return drawn,pages


def source_number_evidence(root,raw_rows,version,subject,number):
    """Catalogue numeral is source identity, even when a ROUTE displays only its name."""
    fields=root['fields']
    if (not isinstance(number,str) or not number or
            fields.get('printedLabel') not in (number,None) or
            fields.get('printedLabel') is None and fields.get('kind') not in ('ROUTE','PITCH')):
        return []
    labels=[r for r in raw_rows if canonical_source_fact(r,version,subject) and
            r['payload'].get('field')=='source_label' and not r['payload'].get('uncertain') and
            str(r['revision_id']) in root['evidenceIds']]
    if not labels or any(r['payload'].get('value')!=number for r in labels):
        return []
    return sorted({str(r['revision_id']) for r in labels})


def missing_line(db,version,candidate,raw_rows,section):
    if (not section or version.get('media_type')!='application/zip' or candidate.get('_workId') or
            'photograph' in candidate.get('missing',()) or not candidate.get('records')):
        return None
    root = candidate['records'][0]
    fields = root['fields']
    climb = fields.get('climb') or {}
    if (not climb.get('rockId') or climb.get('ownership')!='ROCK' or
            any(omission['element']=='line' for omission in climb.get('omissions',())) or
            (drawn:=existing_drawn_originals(fields,version)) is None):
        return None
    subject = candidate['subjectId']
    row = current_inventory(db,version,section,subject)
    if (not row or row.get('climbId') not in (None,root['id']) or
            not (labels:=source_number_evidence(root,raw_rows,version,subject,row.get('number'))) or
            not (held:=blocked_appearances(db,version,row,section))):
        return None
    projected_drawings, drawn_pages = drawn
    readings = []
    for appearance in held:
        frame = appearance['frame']
        hashes = {field:frame[field] for field in ('originalPhotoSha256','projectedPhotoSha256')}
        if frame['page'] in drawn_pages and hashes['projectedPhotoSha256'] not in projected_drawings:
            return None
        if hashes['projectedPhotoSha256'] in projected_drawings:
            continue
        evidence=labels
        if appearance['view'].get('historicalPhotoPresence'):
            from .website_historical_photo_presence import evidence_ids
            source_views=[v for v in row['appearances'] if v.get('traceRequirementId')==appearance['traceRequirementId']]
            if len(source_views)!=1 or not (historical_ids:=evidence_ids(db,raw_rows,version,row,source_views[0],root,frame)):
                continue
            evidence=sorted(set(labels)|set(historical_ids))
        statement = {'key':stable_id(POLICY,version['id'],subject,'line',hashes['originalPhotoSha256']),
                     'element':'line','status':'PENDING','reason':LINE_CLEANUP_REASON if appearance['view'].get('photoHold') else LINE_REASON,
                     'source':{'sourceDocumentId':str(version['id']),'sourceSha256':version['sha256'],
                               'evidenceIds':evidence,**hashes}}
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


def marked_location_records(records,assessment):
    cliff=assessment.get('markedCliffPlacement')
    if not cliff:
        return True
    roots=[row for row in records if row['id']==cliff['rootId']]
    cliffs=[row for row in records if row['id']==cliff['cliffId']]
    if len(roots)!=1 or len(cliffs)!=1:
        return False
    root,wall=roots[0],cliffs[0]
    from .reader_pending_assessments import unknown_position
    marks=[mark for mark in root.get('unverified',()) if (mark['field'],mark.get('key'))==('climb','rockId')]
    evidence=cliff['statement']['evidenceIds']
    return (marks==[cliff['statement']] and len(evidence)==1 and
            set(evidence)<=set(root['evidenceIds']) and set(evidence)<=set(wall['evidenceIds']) and
            assessment['statement']['sourceAssessment']['evidenceIds']==evidence and
            root['fields']['parentId']==cliff['cliffId']==root['fields']['climb']['rockId'] and
            wall['fields']['kind']=='CLIFF' and unknown_position(wall['fields']) and unknown_position(root['fields']))


def exact_marked_location(candidate,assessment):
    cliff=assessment.get('markedCliffPlacement')
    if not cliff:
        return True
    witness=candidate.get('readerDelivery') or {}
    return bool(witness.get('cliff')==cliff and candidate.get('humanReview')=='REQUIRED' and
                marked_location_records(candidate['records'],assessment))


def keep_marked_location_combination(candidate):
    """A prospective doubtful association never leaves as an unmarked pending assessment."""
    witness=candidate.get('readerDelivery') or {}
    assessments=witness.get('assessments') or []
    kept=[item for item in assessments if exact_marked_location(candidate,item)]
    if len(kept)==len(assessments):
        return
    if kept:
        witness['assessments']=kept
    else:
        witness.pop('assessments',None)
    if not witness:
        candidate.pop('readerDelivery',None)
    candidate['errors']=sorted(set(candidate['errors'])|{'pending_work:location'})


def assessed_scope(candidate,*,provisional_line=False):
    witness=candidate.get('readerDelivery') or {}
    omitted={'line'} if witness.get('line') else set()
    if any(item['statement']['element']=='location' for item in witness.get('assessments',())):
        omitted.add('location')
    # The provisional line check is also called before its witness is attached.
    if provisional_line:
        omitted.add('line')
    return {**candidate,'missing':[part for part in candidate['missing'] if part not in omitted]}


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


def public_literal_binding(db,version,candidate,rows,owner):
    """Bind precisely one previously admitted signed literal to its pinned old owner head.

    Legacy offers have no public intent and are deliberately unaffected.
    No caller-provided label, flag, or fact uncertainty alone authorizes this witness.
    """
    from fastapi import HTTPException
    from . import guide_marked_delivery as marked
    from .guide_literal_offer import sha, NOTE
    from .db import digest
    from .pending_delivery import marked_literal, exact_mark
    literals=[row['payload'] for row in rows if marked_literal(row['payload']) and
              row['payload']['sourceSubjectId']==candidate.get('subjectId')]
    bindings=[]
    for literal in literals:
        locator=(literal.get('citation') or {}).get('locator') or {}
        offer_key=locator.get('offerKey')
        if not sha(offer_key):
            if marked.public_literal_enabled():
                raise ValueError('guide_marked_public_literal_evidence_changed')
            continue
        retained=marked.existing(db,version['id'],offer_key)
        if not retained:
            if marked.public_literal_enabled():
                raise ValueError('guide_marked_public_literal_evidence_changed')
            continue
        if retained['input'].get('publicLiteral') is None:
            continue
        bindings.append((literal,offer_key,retained['input']))
    if not bindings:
        return None
    if len(literals)!=1 or len(bindings)!=1 or owner is None:
        raise ValueError('guide_marked_public_literal_evidence_changed')
    literal,key,data=bindings[0]
    revision=literal['revisionId']
    marks=[(record['id'],mark) for record in candidate['records'] for mark in record.get('unverified',[])]
    if (candidate.get('readerDelivery',{}).keys()-{'literal'} or
            candidate.get('errors') or candidate.get('missing') or
            data['offer']['sourceId']!=str(version['source_id']) or
            data['offer']['editionId']!=str(version['id']) or
            data['target']['climbId']!=candidate['id'] or data['target']['subjectId']!=candidate['subjectId'] or
            data['value']!=literal['value'] or digest(data['offer'])!=key or
            literal.get('sourceVersionId')!=str(version['id']) or literal.get('field')!='description' or
            not literal.get('uncertain') or not exact_mark(candidate['records'],candidate['id'],revision,literal['value']) or
            marks!=[(candidate['id'],{'field':'description','reason':'DOUBTFUL','note':NOTE})]):
        raise ValueError('guide_marked_public_literal_evidence_changed')
    try:
        marked.public_literal_recheck(db,version,data,owner)
    except HTTPException as error:
        raise ValueError(error.detail) from error
    return {'offerKey':key,'factRevisionId':revision,'priorHead':data['publicLiteral']}


def assembly_fields(candidate):
    witness = candidate.get('readerDelivery')
    if not witness:
        return {'rulesVersion':7 if candidate.get('currentApproachBasis') else 6}
    from .reader_delivery_capabilities import RULES
    result = {'rulesVersion':9 if witness.get('assessments') else RULES}
    if witness.get('cliff') or witness.get('literal'):
        result['publication'] = 'MARKED_PENDING'
    return result


def recheck(db,version,candidate,rows,owner):
    expected = candidate.get('readerDelivery') or {}
    if line:=expected.get('line'):
        if not automatic_source(db,version) or missing_line(db,version,candidate,rows,line['section'])!=line:
            return False
    if assessments:=expected.get('assessments'):
        from .reader_pending_assessments import binding
        if not automatic_source(db,version) or any(
                not exact_marked_location(candidate,witness) or
                binding(db,version,candidate,rows,witness['statement']['element'],reopen=True,
                        cliff_owner=owner if witness.get('markedCliffPlacement') else None)!=witness for witness in assessments):
            return False
    if literal:=expected.get('literal'):
        try:
            if public_literal_binding(db,version,candidate,rows,owner)!=literal or candidate.get('humanReview')!='REQUIRED':
                return False
        except ValueError:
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


def pending_assessment_bindings(candidate,payload):
    root=next((record for record in payload.get('records',()) if record['id']==payload['climbId']),{})
    statements=[entry for entry in (root.get('fields',{}).get('climb') or {}).get('processing',()) if entry.get('sourceAssessment')]
    retained=(candidate.get('readerDelivery') or {}).get('assessments') or []
    if statements!=[item['statement'] for item in retained] or any(
            not exact_marked_location(candidate,item) or
            not marked_location_records(payload['records'],item) for item in retained):
        raise ValueError('reader_pending_assessment_binding_changed')
    return [{'key':statement['key'],'element':statement['element'],'source':statement['sourceAssessment'],
             'originals':item['originals']} for statement,item in zip(statements,retained,strict=True)]
