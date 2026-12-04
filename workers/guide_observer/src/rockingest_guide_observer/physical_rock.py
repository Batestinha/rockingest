"""Website physical-parent proposal limited to a numbered historical photograph."""

FIELD = 'websitePhysicalRock'
ROW = 'physicalRockRow'
SHEET = 'physicalRockSheet'
LABELS = ['rock_surface_along_trace','cross_face_or_gap','context_only','unresolved']
STRATEGY = 'rockingest.guide-website-physical-sheet.v1'
CANARY = 'guide-website-physical-sheet-canary-v1'
MAX_UPGRADE_CHECKS = 4
VISUAL_LABELS = ['rock_surface_along_trace','cross_face_or_gap','unresolved']
SHEET_SCHEMA = {'type':'object','additionalProperties':False,'required':['attachmentRole','reading','detail'],
                'properties':{'attachmentRole':{'type':'string','enum':[SHEET]},
                              'reading':{'type':'string','enum':VISUAL_LABELS},
                              'detail':{'type':'string'}}}
PROMPT = (
    "Inspect only the full-frame photo attached as physicalRockSheet. The authenticated route number, name, "
    "panel and trace are provided for orientation. Box coordinates are native pixel corners. "
    "Follow the indicated trace and any shared lower portion over the visible rock. Use rock_surface_along_trace "
    "when the number, legend and visible trace agree on one continuous rock surface. Use cross_face_or_gap "
    "when the trace visibly passes across distinct faces or a physical gap. A shared start or branched line "
    "alone does not establish a crossing. Use unresolved for missing, occluded or contradictory visual evidence. "
    "Return attachmentRole, reading and a short visual detail. Report the photographed surface only. "
    "Do not assign a physical parent, suggest an owner record or infer geographic position."
)
CANARY_PROMPT = (
    "Inspect the blue trace in the attached synthetic commissioning sheet, role physicalRockSheet. "
    "Use rock_surface_along_trace if it stays on one continuous tan area or cross_face_or_gap if it crosses "
    "the white gap between two tan areas. Copy the six-digit number printed above the trace as detail. "
    "Return exactly attachmentRole, reading and detail on the same JSON shape as a numbered sheet inspection."
)


def sheet_answer_error(answer):
    if not isinstance(answer,dict) or set(answer)!=set(SHEET_SCHEMA['required']):
        return 'physical_sheet_answer_shape'
    if answer['attachmentRole']!=SHEET:
        return 'physical_sheet_attachment_role'
    if answer['reading'] not in VISUAL_LABELS:
        return 'physical_sheet_reading_enum'
    if not isinstance(answer['detail'],str):
        return 'detail_type'


def native_inputs(case, manifest, records):
    """The signed publisher row is a source citation, with no text supplied to the model."""
    from . import proposal_protocol as protocol

    by_id = {record['evidenceId']:record for record in records}
    expected = manifest['originals']
    sheet, = [spec for spec in expected if spec['role']==SHEET]
    image = by_id[sheet['id']]
    proof = manifest['sourceProof']
    panel = proof['panel']
    pixels = panel.get('pixels')
    frame = image.get('readFrame') or {}
    width,height = frame.get('width'),frame.get('height')
    if (image.get('attachment')!=1 or not isinstance(pixels,list) or len(pixels)!=2 or
            not all(type(v) is int and v>0 for v in [*pixels,width,height])):
        return None
    scale = min(1,1280/max(pixels))
    if any(abs(actual-original*scale)>1 for actual,original in zip((width,height),pixels)):
        return None

    archived = {row['itemKey']:row for row in proof['publisherRows']}
    identity,bindings = None,[]
    for spec in expected:
        if spec['role']!=ROW:
            continue
        row = by_id[spec['id']]['websiteData']
        attested = archived[spec['archiveItemKey']]
        publisher = attested.get('publisherRecord') or {}
        origin = tuple(publisher.get(k) for k in ('collection','sourceSectorId','sourceRowId'))
        datasets = publisher.get('datasetShas') or []
        if (not all(isinstance(v,str) and 1<=len(v)<=240 and not protocol.protected(v) for v in origin) or
                identity not in (None,origin) or not datasets or not all(protocol.checksum(v) for v in datasets) or
                row.get('status')!='captured'):
            return None
        identity = origin
        for column,literal in ((('#',),case['number']),(('Route Name','Name'),case['name'])):
            cells = [cell for cell in row.get('cells',[]) if cell.get('label') in column]
            if len(cells)!=1 or cells[0].get('status')!='captured' or cells[0].get('text')!=literal:
                return None
        bindings.append({'evidenceId':spec['id'],'sourceRowId':publisher['sourceRowId'],'sourceSha256':spec['sha256'],
                         'number':protocol.sanitized(case['number']),'name':protocol.sanitized(case['name']),
                         'literalRowSha256':protocol.digest([case['number'],case['name']])})
    if len(archived)!=len(bindings):
        return None
    trace = panel['trace']
    scope = {k:panel[k] for k in ('pixels','panelBox','heading','number','legend')}
    scope['trace'] = {k:trace[k] for k in ('points','sharedLower') if k in trace}
    context = {'question':'photographed_surface','attachment':{'role':SHEET,'index':1,'readFrame':frame},
               'climb':protocol.sanitized(case['name']),'number':protocol.sanitized(case['number']),
               'numberedTraceScope':scope}
    return context,sheet['id'],bindings


def assemble(answer, sheet_id, row_bindings):
    photos = {'evidenceId':sheet_id,'reading':answer['reading'],'detail':answer['detail']}
    rows = [{'evidenceId':row['evidenceId'],'reading':'context_only','detail':'Authenticated publisher row for this numbered route.'}
            for row in row_bindings]
    return {'observations':[photos,*rows]}


def predecessor(receipt):
    from . import proposal_protocol as protocol

    attempt = receipt.get('provider') or {}
    identifier = attempt.get('attemptId')
    if (receipt.get('physicalStrategy') or receipt.get('status') not in (
            'website_assessment_invalid_reading','website_assessment_incomplete_citations') or
            not protocol.checksum(receipt.get('inputSha256')) or not protocol.checksum(attempt.get('nativeResponseSha256')) or
            not isinstance(identifier,str)):
        return None
    try:
        return identifier if protocol.identifier(identifier)==identifier else None
    except (ValueError,TypeError):
        return None



def bind(case, manifest, records):
    from . import proposal_protocol as protocol, website_assessment as website

    proof = manifest.get('sourceProof') or {}
    panel = proof.get('panel') or {}
    trace = panel.get('trace') or {}
    by_id = {record['evidenceId']:record for record in records}
    sheets = [spec for spec in manifest['originals'] if spec.get('role')==SHEET and spec.get('kind')==website.IMAGE]
    rows = [spec for spec in manifest['originals'] if spec.get('role')==ROW and spec.get('kind')==website.TEXT]
    cited = proof.get('publisherRows') or []
    if (case['kind']!='held' or len(sheets)!=1 or not 1<=len(rows)<=4 or len(rows)!=len(cited) or
            len(sheets)+len(rows)!=len(manifest['originals']) or
            (panel.get('panelId'),panel.get('slot'))!=(case['panelId'],case['slot']) or
            (panel.get('number') or {}).get('label')!=case['number'] or
            protocol.normalized((panel.get('legend') or {}).get('name') or '')!=protocol.normalized(case['name']) or
            not (panel.get('heading') or {}).get('text') or panel.get('originalSha256')!=sheets[0]['sha256'] or
            trace.get('state') not in ('confined_to_panel','leaves_panel','trace_unavailable','trace_binding_unverified')):
        return False
    if trace['state'] in ('confined_to_panel','leaves_panel') and not (
            protocol.checksum(trace.get('geometrySha256')) and 2<=len(trace.get('points',[]))<=100):
        return False
    item = case['sourceLocation']['captureItemKey']
    if any(spec.get('physicalRockItem')!=item or
           spec['id']!=protocol.digest([item,{k:v for k,v in spec.items() if k!='id'}])
           for spec in manifest['originals']):
        return False
    indexed = {source['itemKey']:source for source in cited}
    for spec in rows:
        signed = indexed.get(spec.get('archiveItemKey'))
        observed = by_id[spec['id']].get('websiteData') or {}
        if (not signed or observed.get('kind')!='tableRow' or observed.get('locator')!=signed['locator'] or
                (observed.get('number'),observed.get('name'))!=(case['number'],case['name'])):
            return False
    return True


def pending(reason, manifest=None):
    checks = {'ownerDisposition':'refused','ownerRefusal':reason,'physicalParentPending':True,
              'locationDisposition':'outside_scope','independentReviewRequired':True}
    if manifest:
        checks['sourceProof'] = manifest['sourceProof']
    return checks


def held_context(case, hold, source, capture, packets):
    """Select separately archived, route-bound evidence for an ordinary website hold."""
    from . import admission, proposal_protocol as protocol

    subject = hold.get('sourceSubjectId')
    identity = tuple(case.get(key) for key in ('place','number','name'))
    for item in packets:
        if item['field']!=FIELD or not item['targeted']:
            continue
        if subject and item.get('sourceSubjectId')==subject:
            return [],'physical_rock_current_scoped_replacement'
        if not item.get('sourceSubjectId') and tuple(item.get(key) for key in ('place','number','name'))==identity:
            return [],'physical_rock_scoped_replacement_subject_unavailable'

    def native_key(locator):
        key = tuple(locator.get(k) for k in ('sourceUrl','sourceSha256','domPath'))
        return key if key[0] and protocol.checksum(key[1]) and key[2] else None

    native = native_key(source)
    if not subject or not native or not all(identity):
        return [],'physical_rock_native_subject_unavailable'
    rows = [item for item in capture if item['kind']=='tableRow' and native_key(item['locator'])==native and
            all(source.get(key) is None or item['locator'].get(key)==source[key] for key in ('stateSha256','stateRow'))]
    if len(rows)>1:
        return [],'physical_rock_native_row_ambiguous'
    if (not rows or rows[0]['status']!='captured' or
            tuple(rows[0].get(key) for key in ('place','number','name'))!=identity):
        return [],'physical_rock_native_row_unverified'
    row, = rows
    if row.get('reviewRow') and (row['reviewRow']['status']!='bound' or row['reviewRow'].get('sourceSubjectId')!=subject):
        return [],'physical_rock_native_row_unverified'
    text = [ref for ref in row['evidence'] if ref['kind']=='capture-block']
    if len(text)!=1:
        return [],'physical_rock_native_row_unverified'

    appearances = {(ref.get('slot'),ref['originalSha256']) for ref in hold['evidence']
                   if ref['kind']=='source-preview' and ref.get('appearanceKey') and
                   protocol.checksum(ref.get('originalSha256'))}
    retained = []
    for item in capture:
        place = (item.get('slot'),item.get('originalSha256'))
        if item['kind']!='gallery' or place not in appearances or item.get('originalStatus')!='bound':
            continue
        previews = admission.original_previews(item)
        if len(previews)!=1 or previews[0].get('representation',{}).get('frame')!='full-original':
            continue
        provenance = previews[0].get('galleryProvenance') or {}
        if provenance!=item.get('originalProvenance') or not protocol.checksum(provenance.get('archiveSha256')):
            continue
        retained.append((item,previews[0]))
    if not retained:
        return [],'physical_rock_authenticated_original_unavailable'

    traced,captioned = [],[]
    for item,preview in retained:
        reads = item.get('accounting',[])
        checked = [read for read in reads if read['field'] in ('appearance','panel') and
                   read['status']=='read' and read['reason']=='current_source_trace_recorded' and
                   read.get('slot')==item['slot'] and read.get('printedLabel')==case['number'] and
                   tuple((read.get('subject') or {}).get(key) for key in ('place','number','name'))==identity and
                   any(protocol.identifier(ref) for ref in read.get('readingIds',[]))]
        if len(checked)==1:
            traced.append((item,preview))
        lines = [read.get('line') for read in reads if read['field']=='photoCaption' and read['status']=='read' and
                 read['reason']=='exact_current_caption_line' and read.get('slot')==item['slot'] and
                 tuple((read.get('subject') or {}).get(key) for key in ('place','number','name'))==identity]
        if len(lines)==1 and protocol.slot(lines[0]) and any(
                read['field']=='photoMembership' and read['status']=='read' and read.get('slot')==item['slot'] and
                read.get('line')==lines[0] and read.get('printedLabel')==case['number'] for read in reads):
            captioned.append((item,preview))

    def distinct(candidates):
        selected,originals,objects,slots = [],set(),set(),set()
        for item,preview in candidates:
            provenance = preview['galleryProvenance']
            publisher_object = (provenance.get('publisherTransform') or {}).get('publisherObjectUrl') or provenance.get('sourceUrl')
            original,slot = preview['originalSha256'],item['slot']
            blocks = [ref for ref in item['evidence'] if ref['kind']=='capture-block']
            if not publisher_object or original in originals or publisher_object in objects or slot in slots or len(blocks)!=1:
                continue
            selected.append([(item['key'],ref['id']) for ref in (preview,blocks[0])])
            originals.add(original)
            objects.add(publisher_object)
            slots.add(slot)
            if len(selected)==2:
                break
        return selected

    selected = distinct(traced)
    if not selected:
        selected = distinct(captioned)
        if len(selected)<2:
            return [],('physical_rock_second_publisher_view_unavailable' if selected else
                       'physical_rock_numbered_trace_unverified')
    return [*(ref for view in selected for ref in view),(row['key'],text[0]['id'])],None


def reopened_context(case, records):
    from . import proposal_protocol as protocol

    tables = [record for record in records if record['kind']=='tableRow' and
              protocol.subject_match(case,record)=='matched']
    images = [record for record in records if record['kind']=='image']
    return (len(tables)==1 and 1<=len(images)<=2 and all(r['representation']=='source-preview' for r in images) and
            len({r['sourceSha256'] for r in [*images,*tables]})==len(images)+1)
