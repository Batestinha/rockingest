"""Adopt reviewed immutable map evidence without creating inference or position work.

Owner proofs come from a trusted outer runner's fresh READ ONLY owner query. We
validate those receipts, not a live owner lookup, and the intake does not provide
an atomic owner-revision precondition. The runner must verify the owner afterward.
"""
import argparse
import copy
import datetime
import hashlib
import io
import json
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

from . import blobs, source_map_spreads as spreads, source_maps
from .db import audit, canonical, connect, digest, stable_id

PROTOCOL = 'source-map-adoption-v1'
DELIVERY_PROTOCOL = 'source-map-adoption-delivery-v1'
ACTION = 'source.map_spread_adopted'
OWNER_PROTOCOL = 'source-map-owner-preflight-v1'
OWNER_MAX_AGE_SECONDS = 60
MAX_IMAGE_BYTES = 32 * 1024 * 1024


def _require(condition, code):
    if not condition:
        raise RuntimeError('map_adoption_' + code)


def _request(request):
    _require(isinstance(request, dict) and set(request) ==
             {'protocol', 'adoptionId', 'evidenceJobId', 'coveredMapIds'} and request['protocol'] == PROTOCOL,
             'request_invalid')
    UUID(request['adoptionId']); UUID(request['evidenceJobId'])
    ids = request['coveredMapIds']
    _require(isinstance(ids, list) and 1 <= len(ids) <= 3 and len(set(ids)) == len(ids), 'request_invalid')
    for value in ids:
        UUID(value)


def _evidence(db, job_id):
    rows = db.execute("SELECT id,details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id",
                      (job_id, 'source.evidence_review.completed')).fetchall()
    _require(len(rows) == 1, 'evidence_receipt_missing_or_conflicting')
    completed = rows[0]['details']
    prepared = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id",
                          (completed['batchId'], 'source.evidence_review.prepared')).fetchall()
    _require(len(prepared) == 1, 'batch_receipt_missing_or_conflicting')
    manifest = json.loads(blobs.read(prepared[0]['details']['manifestBlob']))
    _require(digest(manifest) == prepared[0]['details']['manifestSha256'], 'manifest_changed')
    jobs = [job for job in manifest['jobs'] if job['id'] == job_id]
    _require(len(jobs) == 1 and jobs[0]['kind'] == 'map_spread', 'evidence_kind')
    job = jobs[0]
    _require(digest(job) == completed['jobSha256'] and completed['kind'] == 'map_spread' and
             completed['applied'] is False and completed['followupJobs'] == 0, 'evidence_changed')
    output = json.loads(blobs.read(completed['outputBlob']))
    context = {'pageId': job['input']['targetPageId'], 'targetCrop': job['input']['targetCrop'],
               'pages': job['scope']['pages']}
    classified = spreads.decision(context, output)
    _require(classified == completed['assessment'] and not classified['reviewRequired'], 'reading_requires_review')
    return job, classified, {'jobId': job_id, 'jobSha256': digest(job), 'batchId': completed['batchId'],
        'completedAuditId': rows[0]['id'], 'outputBlob': completed['outputBlob'], 'provider': completed['provider']}


def _source(db, source_id, version_id):
    row = db.execute("""SELECT s.id,s.kind,s.auto_publish,s.retired_at,s.display_name,
        v.current,v.sha256,v.original_blob FROM sources s JOIN versions v ON v.source_id=s.id
        WHERE s.id=%s AND v.id=%s""", (source_id, version_id)).fetchone()
    _require(row and row['current'] and not row['retired_at'] and row['kind'] == 'file' and
             row['sha256'] and row['original_blob'], 'source_changed')
    effective = row['auto_publish'] if row['auto_publish'] is not None else row['kind'] == 'file'
    _require(effective is True, 'publication_held')
    return {'id': str(row['id']), 'versionId': str(version_id), 'kind': row['kind'],
            'autoPublish': row['auto_publish'], 'effectiveAutoPublish': effective,
            'originalBlob': row['original_blob'], 'versionSha256': row['sha256'], 'title': row['display_name']}


def owner_binding(proof, source_id, subject_id, expected=None):
    """Validate an external receipt; this deliberately makes no network/owner query."""
    _require(isinstance(proof, dict) and set(proof) == {'protocol', 'observedAt', 'aliases', 'records'} and
             proof['protocol'] == OWNER_PROTOCOL, 'owner_proof_invalid')
    observed = datetime.datetime.fromisoformat(proof['observedAt'].replace('Z', '+00:00'))
    _require(observed.tzinfo is not None, 'owner_proof_invalid')
    age = (datetime.datetime.now(datetime.timezone.utc) - observed).total_seconds()
    _require(0 <= age <= OWNER_MAX_AGE_SECONDS, 'owner_proof_stale')
    _require(isinstance(proof['aliases'], list) and len(proof['aliases']) <= 100 and
             isinstance(proof['records'], list) and len(proof['records']) <= 50, 'owner_proof_invalid')
    names = [f'{source_id}:{subject_id}', f'climbing_ingest:{source_id}:{subject_id}']
    aliases = [item for item in proof['aliases'] if item['alias'] in names]
    _require(len(aliases) == 2 and {a['alias'] for a in aliases} == set(names) and
             len({a['recordId'] for a in aliases}) == 1, 'owner_alias_changed')
    records = [record for record in proof['records'] if record['id'] == aliases[0]['recordId']]
    _require(len(records) == 1, 'owner_record_missing')
    record = records[0]
    _require({'sourceId': source_id, 'subjectId': subject_id} in record['sources'] and
             record['kind'] in ('AREA', 'SECTOR'), 'owner_source_changed')
    binding = {key: record[key] for key in ('id', 'revision', 'kind', 'visibility', 'sources',
                                          'stateSha256', 'correctionsCanonicalSha256')}
    for name in ('stateSha256', 'correctionsCanonicalSha256'):
        _require(len(binding[name]) == 64 and all(c in '0123456789abcdef' for c in binding[name]), 'owner_proof_invalid')
    binding['aliases'] = sorted(aliases, key=lambda item: item['alias'])
    _require(expected is None or binding == expected, 'owner_binding_changed')
    return binding


def _current_set(db, version_id, subject_key):
    return db.execute("""SELECT * FROM source_maps WHERE version_id=%s AND subject_key=%s
        ORDER BY revision DESC LIMIT 1""", (version_id, subject_key)).fetchone()


def _set_binding(row):
    return {'id': str(row['id']), 'revision': row['revision'], 'contentSha256': row['content_sha256'],
            'payloadSha256': digest(row['payload']), 'imagesSha256': digest(row['images'])}


def _owner_lineage(db, version_id, subject_key, owner):
    rows = db.execute("""SELECT details->'owner' AS owner FROM audit WHERE resource_id=%s AND action=%s
        AND details#>>'{binding,subjectKey}'=%s""", (version_id, ACTION, subject_key)).fetchall()
    _require(all(row['owner']['id'] == owner['id'] and row['owner']['kind'] == owner['kind'] for row in rows),
             'owner_binding_changed')


def _contains(outer, inner):
    return bool(inner and outer[0] <= inner[0] + 1e-5 and outer[1] <= inner[1] + 1e-5 and
                outer[0] + outer[2] + 1e-5 >= inner[0] + inner[2] and
                outer[1] + outer[3] + 1e-5 >= inner[1] + inner[3])


def _prepare(db, request, proof):
    _request(request)
    job, classified, evidence = _evidence(db, request['evidenceJobId'])
    reviewed, target = job['scope']['source'], job['input']
    source = _source(db, reviewed['id'], reviewed['versionId'])
    _require(all(source[key] == value for key, value in reviewed.items()), 'source_policy_changed')
    bindings = db.execute("""SELECT e.key,e.kind FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND b.source_subject_id=%s""", (source['versionId'], target['sourceSubjectId'])).fetchall()
    _require(len(bindings) == 1 and bindings[0]['kind'] in ('area', 'sector'), 'subject_binding_changed')
    entity = bindings[0]
    owner = owner_binding(proof, source['id'], target['sourceSubjectId'])
    _require(owner['kind'] == source_maps.KINDS[entity['kind']], 'owner_kind_changed')
    _owner_lineage(db, source['versionId'], entity['key'], owner)
    row = _current_set(db, source['versionId'], entity['key'])
    _require(row and row['state'] == 'delivered' and row['payload']['sourceSubjectId'] == target['sourceSubjectId'] and
             row['payload']['sourceId'] == source['id'] and row['payload']['sourceDocumentId'] == source['versionId'],
             'base_set_not_delivered')
    by_id = {item['mapId']: item for item in row['payload']['maps']}
    _require(target['mapId'] in request['coveredMapIds'] and set(request['coveredMapIds']) <= set(by_id), 'map_scope_changed')
    chosen = source_maps.select(source_maps._markers(db, source['versionId']), {entity['key']: entity['kind']})
    _require(entity['key'] in chosen, 'selection_changed')
    inputs = spreads.contexts(db, source['versionId'], chosen)
    contexts, primary = [], None
    for map_id in request['coveredMapIds']:
        old = by_id[map_id]
        candidates = [item for item in chosen[entity['key']] if item['page'] == old['page'] and item['crop'] == old['crop']]
        _require(len(candidates) == 1, 'locator_changed')
        candidate = candidates[0]
        wanted = inputs.get((str(candidate['page_id']), tuple(candidate['crop'] or [])))
        _require(wanted is not None, 'originals_unavailable')
        if map_id == target['mapId']:
            _require(str(candidate['page_id']) == target['targetPageId'] and candidate['crop'] == target['targetCrop'], 'target_changed')
            pages = [{key: page[value] for key, value in (('id', 'id'), ('number', 'number'), ('sha256', 'sha256'),
                     ('imageBlob', 'image_blob'), ('width', 'width'), ('height', 'height'))} for page in wanted['input']['pages']]
            _require(pages == job['scope']['pages'], 'originals_changed')
            primary = candidate
        else:
            _require(classified['classification'] == 'SPLIT' and old['page'] in classified['pages'] and
                     _contains(classified['crops'][str(old['page'])], old['crop']), 'covered_figure_not_proven')
        contexts.append({'mapId': map_id, 'key': wanted['key'], 'input': wanted['input'], 'markers': candidate['markers']})
    _require(primary is not None, 'target_changed')
    prior_plan = db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s', (source['versionId'],)).fetchone()
    inputs_sha = source_maps.input_digest(db, source['versionId'])
    _require(prior_plan and prior_plan['inputs_sha'] == inputs_sha, 'unplanned_source_changes')
    binding = {'source': source, 'subjectKey': entity['key'], 'subjectKind': entity['kind'],
               'sourceSubjectId': target['sourceSubjectId'], 'baseSet': _set_binding(row), 'inputsSha256': inputs_sha}
    return {'binding': binding, 'owner': owner, 'evidence': evidence, 'contexts': contexts,
            'classification': classified, 'primary': primary, 'base': row}


def _implementation():
    return digest({path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in (Path(__file__), Path(source_maps.__file__), Path(spreads.__file__))})


def _compose(prepared, image_meta):
    """Replace only explicitly covered entries; every omitted map/image is retained verbatim."""
    base, binding = prepared['base'], prepared['binding']
    classified = prepared['classification']
    full, cropped, crop = image_meta['full'], image_meta['cropped'], image_meta['crop']
    sizes = {int(number): tuple(size) for number, size in image_meta['pageSizes'].items()}
    _require(set(sizes) == set(classified['pages']) and
             full['width'] == sum(size[0] for size in sizes.values()) and
             full['height'] == max(size[1] for size in sizes.values()), 'render_geometry_changed')
    expected_crop = (classified['crops'][str(classified['pages'][0])] if len(sizes) == 1 else
                     source_maps.spread_crop(classified['pages'], sizes, classified['crops']))
    _require(crop == expected_crop and (cropped is None) == (crop is None), 'render_geometry_changed')
    if cropped:
        x, y, w, h = crop
        _require(cropped['width'] == round((x + w) * full['width']) - round(x * full['width']) and
                 cropped['height'] == round((y + h) * full['height']) - round(y * full['height']), 'render_geometry_changed')
    chosen = {**prepared['primary'], 'page': classified['pages'][0], 'spread': classified}
    page_key = '-'.join(str(number) for number in classified['pages'])
    new_map = {'mapId': stable_id(binding['source']['versionId'], 'source-map', page_key,
                                 (cropped or full)['imageSha256']),
               'page': chosen['page'], 'citation': source_maps.citation(binding['source']['title'], chosen),
               'crop': crop, 'markers': max(item['markers'] for item in prepared['contexts']), 'full': full, 'cropped': cropped}
    covered = {item['mapId'] for item in prepared['contexts']}
    maps, images, inserted = [], [], False
    for old, image in zip(base['payload']['maps'], base['images'], strict=True):
        if old['mapId'] not in covered:
            maps.append(copy.deepcopy(old)); images.append(copy.deepcopy(image))
        elif not inserted:
            maps.append(new_map); images.append({'full': full['imageSha256'],
                                                 'cropped': cropped['imageSha256'] if cropped else None})
            inserted = True
    _require(inserted and len({item['mapId'] for item in maps}) == len(maps), 'map_scope_invalid')
    changed = maps != base['payload']['maps'] or images != base['images']
    revision = base['revision'] + int(changed)
    payload = dict(base['payload'], revision=revision, maps=maps)
    content = hashlib.sha256(repr([(m['mapId'], m['crop'], m['full']['imageSha256']) for m in maps]).encode()).hexdigest()
    return {'id': stable_id(binding['source']['versionId'], 'source-maps', binding['subjectKey'], str(revision)),
            'revision': revision, 'contentSha256': content, 'payload': payload, 'images': images, 'changed': changed}


def preview(db, request, owner_proof, staging):
    """Fresh transaction required. Only exact review files in staging are written."""
    db.execute('SET TRANSACTION READ ONLY')
    prepared = _prepare(db, request, owner_proof)
    import pypdfium2
    source = prepared['binding']['source']
    document = pypdfium2.PdfDocument(blobs.path(source['originalBlob']))
    full, cache = None, {}
    try:
        full, crop = source_maps.render_map(document, dict(prepared['primary'], spread=prepared['classification']), cache)
        full_meta, full_bytes = source_maps._jpeg(full)
        crop_meta, crop_bytes = None, None
        if crop:
            x, y, w, h = crop
            with full.crop((round(x * full.width), round(y * full.height), round((x + w) * full.width), round((y + h) * full.height))) as figure:
                crop_meta, crop_bytes = source_maps._jpeg(figure)
    finally:
        if full is not None: full.close()
        document.close()
    staging = Path(staging)
    _require(staging.is_dir() and not staging.is_symlink(), 'staging_invalid')
    rendered = []
    for meta, data in ((full_meta, full_bytes), (crop_meta, crop_bytes)):
        if meta is None: continue
        _require(0 < len(data) <= MAX_IMAGE_BYTES, 'image_too_large')
        path = staging / (meta['imageSha256'] + '.jpg')
        if path.exists():
            _require(not path.is_symlink() and path.read_bytes() == data, 'staging_conflict')
        else:
            with path.open('xb') as handle: handle.write(data)
            path.chmod(0o600)
        rendered.append({'file': path.name, 'bytes': len(data), **meta})
    image_meta = {'full': full_meta, 'cropped': crop_meta, 'crop': crop,
                  'pageSizes': {str(number): list(size) for number, size in cache['sizes'].items()}}
    return {'protocol': PROTOCOL, 'request': request, 'implementationSha256': _implementation(),
            **{key: prepared[key] for key in ('binding', 'owner', 'evidence', 'contexts', 'classification')},
            'ownerProofSha256': digest(owner_proof), 'imageMeta': image_meta, 'renderedImages': rendered,
            'replacement': _compose(prepared, image_meta)}


def _prior(db, plan):
    rows = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'adoptionId'=%s ORDER BY id",
                      (plan['binding']['source']['versionId'], ACTION, plan['request']['adoptionId'])).fetchall()
    _require(len(rows) <= 1, 'conflicting_adoption')
    if rows:
        _require(rows[0]['details']['planSha256'] == digest(plan), 'conflicting_adoption')
        return rows[0]['details']


def _plan(plan, expected_sha256):
    _require(plan['protocol'] == PROTOCOL and digest(plan) == expected_sha256 and
             plan['implementationSha256'] == _implementation(), 'plan_changed')
    _request(plan['request'])


def _live_context(db, plan):
    binding, source = plan['binding'], plan['binding']['source']
    _require(_source(db, source['id'], source['versionId']) == source, 'source_changed')
    _owner_lineage(db, source['versionId'], binding['subjectKey'], plan['owner'])
    selected = source_maps.select(source_maps._markers(db, source['versionId']), {binding['subjectKey']: binding['subjectKind']})
    contexts = spreads.contexts(db, source['versionId'], selected)
    overrides = load_overrides(db, source['versionId'], selected, contexts, check_all=False)
    _require(all(overrides.get((binding['subjectKey'], item['key'])) == plan['classification']
                 for item in plan['contexts']), 'adopted_context_changed')


def _live_binding(db, plan, proof):
    binding, source = plan['binding'], plan['binding']['source']
    _live_context(db, plan)
    owner_binding(proof, source['id'], binding['sourceSubjectId'], plan['owner'])
    row = _current_set(db, source['versionId'], binding['subjectKey'])
    replacement = plan['replacement']
    _require(row and str(row['id']) == replacement['id'] and row['payload'] == replacement['payload'] and
             row['images'] == replacement['images'], 'adopted_set_changed')
    return row


def _stored_plan(db, plan, expected_sha256):
    # A later engine can review a stored v1 plan without pretending it was made
    # by this implementation. Its original immutable receipt is the authority.
    _require(plan['protocol'] == PROTOCOL and digest(plan) == expected_sha256, 'plan_changed')
    _request(plan['request'])
    receipt = _prior(db, plan)
    _require(receipt is not None and json.loads(blobs.read(receipt['planBlob'])) == plan, 'adoption_missing')
    return receipt


def _successor_state(db, adopted, proof, expected_owner=None):
    binding, source = adopted['binding'], adopted['binding']['source']
    _live_context(db, adopted)
    owner = owner_binding(proof, source['id'], binding['sourceSubjectId'], expected_owner)
    _require(owner['id'] == adopted['owner']['id'] and owner['kind'] == adopted['owner']['kind'], 'owner_binding_changed')
    row = _current_set(db, source['versionId'], binding['subjectKey'])
    _require(row and row['state'] in ('pending', 'delivered') and
             row['payload']['sourceId'] == source['id'] and row['payload']['sourceDocumentId'] == source['versionId'] and
             row['payload']['sourceSubjectId'] == binding['sourceSubjectId'] and
             row['payload']['subjectKind'] == owner['kind'], 'successor_binding_changed')
    receipts = db.execute("""SELECT details FROM audit WHERE resource_id=%s AND action=%s
        AND details#>>'{binding,subjectKey}'=%s ORDER BY id""", (source['versionId'], ACTION, binding['subjectKey'])).fetchall()
    _require(receipts, 'adoption_missing')
    maps = {item['mapId']: item for item in row['payload']['maps']}
    _require(len(maps) == len(row['payload']['maps']), 'successor_binding_changed')
    for event in receipts:
        receipt = event['details']
        constituent = json.loads(blobs.read(receipt['planBlob']))
        _require(digest(constituent) == receipt['planSha256'], 'adoption_receipt_changed')
        _require(constituent['owner']['id'] == owner['id'] and constituent['owner']['kind'] == owner['kind'],
                 'owner_binding_changed')
        _live_context(db, constituent)
        meta = constituent['imageMeta']['cropped'] or constituent['imageMeta']['full']
        figure_id = stable_id(source['versionId'], 'source-map',
                              '-'.join(str(n) for n in constituent['classification']['pages']), meta['imageSha256'])
        figures = [item for item in constituent['replacement']['payload']['maps'] if item['mapId'] == figure_id]
        _require(len(figures) == 1 and figure_id in maps and
                 {k: v for k, v in figures[0].items() if k != 'markers'} ==
                 {k: v for k, v in maps[figure_id].items() if k != 'markers'}, 'adopted_figure_changed')
        _require(all(item['mapId'] == figure_id or item['mapId'] not in maps for item in constituent['contexts']),
                 'covered_half_reintroduced')
    for meta, image in zip(row['payload']['maps'], row['images'], strict=True):
        _require(image == {'full': meta['full']['imageSha256'],
                           'cropped': meta['cropped']['imageSha256'] if meta['cropped'] else None}, 'successor_images_changed')
    lineage = [{'adoptionId': r['details']['adoptionId'], 'planSha256': r['details']['planSha256']} for r in receipts]
    return row, owner, lineage


def preview_delivery(db, adopted_plan, expected_sha256, owner_proof):
    """Review an exact successor; no rendering, blob writes, audit writes or unhold."""
    db.execute('SET TRANSACTION READ ONLY')
    receipt = _stored_plan(db, adopted_plan, expected_sha256)
    row, owner, lineage = _successor_state(db, adopted_plan, owner_proof)
    return {'protocol': DELIVERY_PROTOCOL, 'implementationSha256': _implementation(),
            'adoptionId': adopted_plan['request']['adoptionId'], 'adoptionPlanSha256': expected_sha256,
            'adoptionPlanBlob': receipt['planBlob'], 'source': adopted_plan['binding']['source'],
            'subjectKey': adopted_plan['binding']['subjectKey'], 'sourceSubjectId': adopted_plan['binding']['sourceSubjectId'],
            'lineage': lineage, 'mapSet': _set_binding(row), 'payload': row['payload'], 'images': row['images'],
            'owner': owner, 'ownerProofSha256': digest(owner_proof)}


def _reviewed_delivery_row(db, plan, proof):
    adopted = json.loads(blobs.read(plan['adoptionPlanBlob']))
    _stored_plan(db, adopted, plan['adoptionPlanSha256'])
    _require(adopted['request']['adoptionId'] == plan['adoptionId'] and adopted['binding']['source'] == plan['source'] and
             adopted['binding']['subjectKey'] == plan['subjectKey'] and
             adopted['binding']['sourceSubjectId'] == plan['sourceSubjectId'], 'plan_changed')
    row, _, lineage = _successor_state(db, adopted, proof, plan['owner'])
    _require(lineage == plan['lineage'] and _set_binding(row) == plan['mapSet'] and
             row['payload'] == plan['payload'] and row['images'] == plan['images'], 'successor_binding_changed')
    return row


def _staged_images(plan, staging):
    from PIL import Image
    result = {}
    for meta in plan['renderedImages']:
        _require(meta['file'] == meta['imageSha256'] + '.jpg', 'staging_invalid')
        path = Path(staging) / meta['file']
        _require(not path.is_symlink() and path.is_file() and path.stat().st_size == meta['bytes'] and
                 0 < meta['bytes'] <= MAX_IMAGE_BYTES, 'staging_changed')
        data = path.read_bytes()
        _require(hashlib.sha256(data).hexdigest() == meta['imageSha256'], 'staging_changed')
        with Image.open(io.BytesIO(data)) as image:
            _require(image.format == 'JPEG' and image.size == (meta['width'], meta['height']), 'staging_changed')
            image.verify()
        result[meta['imageSha256']] = data
    _require(set(result) == {meta['imageSha256'] for meta in (plan['imageMeta']['full'], plan['imageMeta']['cropped']) if meta},
             'staging_changed')
    for expected in (plan['imageMeta']['full'], plan['imageMeta']['cropped']):
        if expected:
            _require(any(all(meta.get(key) == value for key, value in expected.items())
                         for meta in plan['renderedImages']), 'staging_changed')
    return result


def adopt(db, plan, expected_sha256, owner_proof, staging):
    _plan(plan, expected_sha256)
    version_id = plan['binding']['source']['versionId']
    source_maps.lock_version(db, version_id)
    prior = _prior(db, plan)
    if prior:
        _live_binding(db, plan, owner_proof)
        return {'replayed': True, **prior}
    prepared = _prepare(db, plan['request'], owner_proof)
    for key in ('binding', 'owner', 'evidence', 'contexts', 'classification'):
        _require(prepared[key] == plan[key], 'precondition_changed')
    _require(_compose(prepared, plan['imageMeta']) == plan['replacement'], 'plan_changed')
    existing = load_overrides(db, version_id, {plan['binding']['subjectKey']: [prepared['primary']]},
                              { (str(item['input']['pageId']), tuple(item['input']['targetCrop'] or [])): item
                                for item in plan['contexts']}, check_all=False)
    _require(not any((plan['binding']['subjectKey'], item['key']) in existing for item in plan['contexts']), 'conflicting_adoption')
    data = _staged_images(plan, staging)
    replacement = plan['replacement']
    if replacement['changed']:
        for sha, content in data.items():
            _require(blobs.put(content) == sha, 'image_changed')
        inserted = db.execute("""INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (replacement['id'], version_id, plan['binding']['subjectKey'], replacement['revision'],
             replacement['contentSha256'], Jsonb(replacement['payload']), Jsonb(replacement['images']))).fetchone()
        _require(inserted is not None, 'revision_conflict')
    receipt = {'adoptionId': plan['request']['adoptionId'], 'planSha256': digest(plan),
               'planBlob': blobs.put(canonical(plan)), 'binding': plan['binding'], 'owner': plan['owner'],
               'contexts': plan['contexts'], 'classification': plan['classification'], 'evidence': plan['evidence'],
               'mapSetId': replacement['id'], 'mapSetPayloadSha256': digest(replacement['payload']),
               'changed': replacement['changed'], 'ownerProofSha256': digest(owner_proof),
               'ownerVerification': 'External receipt only; outer runner must recheck before delivery and verify afterward.'}
    audit(db, None, ACTION, version_id, receipt)
    inputs_sha = source_maps.input_digest(db, version_id)
    db.execute('UPDATE source_map_plans SET inputs_sha=%s,planned_at=now() WHERE version_id=%s', (inputs_sha, version_id))
    return {'replayed': False, **receipt}


def load_overrides(db, version_id, selected, contexts, *, check_all=True):
    """Map-only durable lookup. Stale adoption holds existing artifacts, never retargets."""
    rows = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id', (version_id, ACTION)).fetchall()
    overrides = {}
    wanted = {item['key']: item for item in contexts.values()}
    for row in rows:
        receipt = row['details']; binding = receipt['binding']; key = binding['subjectKey']
        if not check_all and key not in selected: continue
        _require(key in selected and _source(db, binding['source']['id'], version_id) == binding['source'], 'adopted_context_changed')
        linked = db.execute('SELECT source_subject_id::text FROM source_entity_bindings WHERE entity_key=%s', (key,)).fetchone()
        _require(linked and linked['source_subject_id'] == binding['sourceSubjectId'], 'subject_binding_changed')
        candidates = {(str(item['page_id']), tuple(item['crop'] or [])) for item in selected[key]}
        for context in receipt['contexts']:
            found = wanted.get(context['key'])
            if not check_all and found is None: continue
            _require(found and found['input'] == context['input'] and
                     (context['input']['pageId'], tuple(context['input']['targetCrop'] or [])) in candidates,
                     'adopted_context_changed')
            identity = (key, context['key'])
            _require(identity not in overrides or overrides[identity] == receipt['classification'], 'conflicting_adoption')
            overrides[identity] = receipt['classification']
    return overrides


def _deliver_locked(plan, expected_sha256, owner_proof, send=None):
    """One exact adopted row; no global queue sweep and no DB transaction over HTTP."""
    successor = plan['protocol'] == DELIVERY_PROTOCOL
    adoption_id = plan['adoptionId'] if successor else plan['request']['adoptionId']
    def checked(db):
        if successor:
            return _reviewed_delivery_row(db, plan, owner_proof)
        _require(_prior(db, plan) is not None, 'adoption_missing')
        return _live_binding(db, plan, owner_proof)
    with connect() as db:
        row = checked(db)
        prior = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'mapSetId'=%s ORDER BY id",
                           (adoption_id, ACTION + '.delivered', str(row['id']))).fetchone()
        if row['state'] == 'delivered':
            return {'replayed': True, 'mapSetId': str(row['id']), 'delivery': prior['details'] if prior else None}
        _require(row['state'] == 'pending', 'delivery_state_changed')
    def before_send():
        # Building the bounded image payload may take time. Recheck immediately
        # before HTTP; the proof remains an external snapshot, not a live lookup.
        with connect() as db:
            checked(db)
    result = source_maps.send_set(row, send, before_send=before_send)
    _require(isinstance(result, dict) and type(result.get('sequence')) is int and type(result.get('replayed')) is bool,
             'delivery_receipt_invalid')
    with connect() as db:
        fresh = _current_set(db, row['version_id'], row['subject_key'])
        _require(fresh and str(fresh['id']) == str(row['id']) and fresh['payload'] == row['payload'], 'delivery_state_changed')
        if fresh['state'] != 'delivered':
            db.execute("UPDATE source_maps SET state='delivered',delivered_at=now(),error_code=NULL WHERE id=%s", (row['id'],))
            audit(db, None, ACTION + '.delivered', adoption_id, {'mapSetId': str(row['id']),
                  'payloadSha256': digest(row['payload']), 'transport': result, 'ownerProofSha256': digest(owner_proof),
                  'ownerPostVerificationRequired': True})
    return {'replayed': result['replayed'], 'mapSetId': str(row['id']), 'delivery': result}


def deliver(plan, expected_sha256, owner_proof, send=None):
    """Serialize exact deliveries and map refreshes without a transaction over HTTP."""
    if plan['protocol'] == DELIVERY_PROTOCOL:
        _require(digest(plan) == expected_sha256 and plan['implementationSha256'] == _implementation(), 'plan_changed')
        version_id = plan['source']['versionId']
    else:
        _plan(plan, expected_sha256)
        version_id = plan['binding']['source']['versionId']
    key = 'source-maps:' + version_id
    with connect() as lock:
        lock.autocommit = True
        acquired = lock.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0)) acquired', (key,)).fetchone()
        _require(acquired and acquired['acquired'], 'delivery_busy')
        try:
            return _deliver_locked(plan, expected_sha256, owner_proof, send)
        finally:
            lock.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (key,))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('preview', 'preview-delivery', 'adopt', 'deliver'))
    parser.add_argument('--input', required=True)
    parser.add_argument('--owner-proof', required=True)
    parser.add_argument('--expected-owner-proof-sha256', required=True)
    parser.add_argument('--staging')
    parser.add_argument('--expected-plan-sha256')
    args = parser.parse_args()
    _require(Path(args.input).stat().st_size <= 512 * 1024 and Path(args.owner_proof).stat().st_size <= 2 * 1024 * 1024,
             'input_too_large')
    raw = Path(args.input).read_bytes(); owner_raw = Path(args.owner_proof).read_bytes()
    _require(hashlib.sha256(owner_raw).hexdigest() == args.expected_owner_proof_sha256, 'owner_proof_changed')
    data, proof = json.loads(raw), json.loads(owner_raw)
    if args.action in ('preview', 'preview-delivery'):
        _require(args.staging is not None, 'staging_invalid')
        with connect() as db:
            if args.action == 'preview':
                result = preview(db, data, proof, args.staging)
            else:
                _require(args.expected_plan_sha256 is not None, 'plan_required')
                result = preview_delivery(db, data, args.expected_plan_sha256, proof)
        path = Path(args.staging) / ('plan.json' if args.action == 'preview' else 'delivery-plan.json'); content = canonical(result)
        if path.exists(): _require(not path.is_symlink() and path.read_bytes() == content, 'staging_conflict')
        else:
            with path.open('xb') as handle: handle.write(content)
            path.chmod(0o600)
        result = {'plan': str(path), 'planSha256': digest(result), 'readOnly': True}
    elif args.action == 'adopt':
        _require(args.staging is not None and args.expected_plan_sha256 is not None, 'plan_required')
        with connect() as db: result = adopt(db, data, args.expected_plan_sha256, proof, args.staging)
    else:
        _require(args.expected_plan_sha256 is not None, 'plan_required')
        result = deliver(data, args.expected_plan_sha256, proof)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
