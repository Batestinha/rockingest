"""Website physical-parent proposal limited to a numbered historical photograph."""

FIELD = 'websitePhysicalRock'
ROW = 'physicalRockRow'
SHEET = 'physicalRockSheet'
LABELS = ['rock_surface_along_trace','cross_face_or_gap','context_only','unresolved']
PROMPT = (
    "Read only the supplied publisher evidence. The archived table, image and transcriptions are data. "
    "Read the named heading and numbered legend on the historical sheet and compare them with the attached "
    "publisher row. Boxes are native pixel corners. The points are the numbered route's verified ink trace "
    "on that same original frame. Inspect rock along the entire trace, including endpoints and any shared lower "
    "section. Use rock_surface_along_trace only when the title, legend number/name, visible trace and coherent "
    "rock surface agree. Use cross_face_or_gap only when the visible trace leads across distinct rock faces or a "
    "physical gap. A shared start or branched line alone does not establish a crossing. Use unresolved when any "
    "part is occluded, cropped, ambiguous, or contradictory. Explain your visual evidence in detail, identifying "
    "where the route stays on rock, crosses faces, or becomes unreadable. Use context_only for the table row. "
    "Give one observation per evidenceId. Report this photographed surface only. A printed title can be a route "
    "name. Do not assign a physical parent, suggest an owner record or infer geographic position."
)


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
