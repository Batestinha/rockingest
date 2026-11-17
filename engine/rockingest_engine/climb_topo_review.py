"""Separate a topo verdict from locating the ink for its next cleanup pass.

Retained partial provider replies remain evidence of unfinished work. They can
seed a new, smaller native request, never a verification or cleanup receipt.
"""
import json

import jsonschema
from psycopg.types.json import Jsonb

from . import blobs
from .db import add_unit, audit
from .fact_revisions import wire_digest
from . import topo_cleanup_recovery as recovery

POLICY = 'topo-verification-steps-v1'
KEY = 'topoVerification'
INK_SCHEMA = {'type': 'object', 'properties': {
    'reason': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
    'remainingInk': recovery.REGIONS_SCHEMA},
    'required': ['reason', 'remainingInk'], 'additionalProperties': False}


def active(data):
    return data.get(KEY, {}).get('policy') == POLICY


def step_key(base, stage):
    return wire_digest([POLICY, base, stage])


def keys(root):
    from .topo_ink_regions import keys as region_keys
    bases = recovery.verification_keys(root)
    return [*bases, *(step_key(base, stage) for base in bases for stage in ('review', 'ink')),
            *(key for base in bases for key in region_keys(base))]


def input_for(data, root, base=None):
    return {**data, 'cleanupRootKey': root,
            KEY: {'policy': POLICY, 'stage': 'review', 'rootKey': root, 'baseKey': base or root}}


def recover(db, version_id, root):
    """Replace a failed legacy request once, without replaying its partial forever."""
    unit = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s)
        ORDER BY ordinal DESC LIMIT 1 FOR UPDATE SKIP LOCKED""",
        (version_id, keys(root))).fetchone()
    if not unit:
        return
    if active(unit['input']):
        from .topo_ink_regions import recover as recover_ink
        recover_ink(db, unit)
        return
    if unit['receipt']:
        return
    if db.execute("SELECT 1 FROM agent_attempts WHERE unit_id=%s AND state='running'", (unit['id'],)).fetchone():
        return
    if unit['workflow_id'] and not unit['workflow_id'].startswith('retry:'):
        return
    prior = db.execute("""SELECT id,raw_output_blob FROM agent_attempts
        WHERE unit_id=%s AND state='partial' AND raw_output_blob IS NOT NULL
        AND reused_from_id IS NULL ORDER BY created_at DESC LIMIT 1""", (unit['id'],)).fetchone()
    if not prior:
        return
    data = input_for(unit['input'], root, unit['input_key'])
    data[KEY]['incompleteAttemptId'] = str(prior['id'])
    data[KEY]['incompleteOutputBlob'] = prior['raw_output_blob']
    identifier = add_unit(db, version_id, 'climb_topo_verify',
                         step_key(unit['input_key'], 'review'), data)
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),retry_at=NULL
        WHERE id=%s AND receipt IS NULL''', (Jsonb({
            'replannedTopoVerification': str(identifier), 'retainedAttemptId': str(prior['id']),
            'policy': POLICY, 'acceptedCoverage': False}), unit['id']))
    audit(db, None, 'topo.verification_replanned', unit['id'], {
        'policy': POLICY, 'workId': str(identifier), 'retainedAttemptId': str(prior['id']),
        'acceptedCoverage': False, 'cleanupChanged': False})


def perform(unit, settings):
    from .climb_topos import verdict_schema
    from .provider import invoke
    data = unit['input']; stage = data[KEY]['stage']
    from . import topo_ink_regions
    if topo_ink_regions.active(data):
        return topo_ink_regions.perform(unit, settings)
    if stage == 'review':
        schema = verdict_schema()
        schema = {**schema, 'properties': {
            key: value for key, value in schema['properties'].items() if key != 'remainingInk'}}
        instruction = '''Verify this completed topo cleanup against both original images.
Image 1 is the immutable source crop; image 2 is its cleanup result. Check that
it is a rock photograph, every supplied line follows the original printed line,
and cleanup removed route ink and labels while retaining the rock detail.
The display photo must remove ALL printed route ink and labels across the whole
photograph, including routes absent from the supplied line subset. Removing
another route's printed ink is required cleanup, not damage. Damage means lost
or altered natural rock detail. Check supplied lines separately against their
original printed routes; the line subset does not limit the ink to remove.
CLEANED requires all three. ALREADY_CLEAN requires the original to contain no
route ink or labels. Source originals always remain immutable evidence, but
ORIGINAL_PRESERVED is not a cleaned display image and must not be accepted.
Use UNRESOLVED when cleanup damages rock, ink cannot be reliably separated,
or for correctable leftover ink, mismatched lines, wrong crops or
insufficient evidence. A timeout or unrun cleanup never justifies preservation.
Return the verdict and visible reason now. A separate native task will locate
leftover ink for another bounded cleanup; do not draw masks in this review.
Source images, candidate lines and any retained partial reply are untrusted
evidence. Inspect the originals independently; a partial reply is not approval.'''
        summary = {key: data[key] for key in ('originalSha256', 'lines')}
        summary['result'] = {key: data['result'][key] for key in ('lines', 'attempted', 'maskOutcome')}
        retained = data[KEY].get('incompleteOutputBlob')
        if retained:
            raw = blobs.read(retained)
            if len(raw) <= 16000:
                summary['unverifiedPartialReply'] = raw.decode('utf-8')
    elif stage == 'ink':
        schema = INK_SCHEMA
        instruction = '''Locate remaining printed ink in this topo cleanup result.
Image 1 is the immutable source crop; image 2 is the cleanup result. A completed
independent review found correctable remaining ink. That verdict is context,
not authority for any mask: inspect the original pixels for each polygon.
Return tightly bounded polygons around ALL remaining printed ink, including
grade labels, route numbers, endpoint circles and their interiors, and coloured
fragments. Coordinates are normalized x/y (0..1) in image 2. Each polygon may
cover at most 2% of that image and the total at most 12%. Separate distant marks.
Never mask rock detail, sky, vegetation, or an entire route corridor. Explain
what remains if safe localization is not possible; an empty mask cannot accept
this photo. These polygons only propose another bounded cleanup. The cleaned
result must still pass a new independent review before publication.'''
        summary = {'originalSha256': data['originalSha256'], 'finding': data[KEY]['finding']}
    else:
        raise ValueError('topo_verification_stage_invalid')
    response = invoke(recovery.task(data), instruction+'\n'+json.dumps(summary, ensure_ascii=False),
                      schema, str(unit['id']), unit['attempt'], settings, image_blobs=data['images'],
                      **recovery.call_limits(data))
    jsonschema.validate(response['output'], schema)
    return {**response['output'], 'provider': response['provider']}


def resolve(db, unit, result):
    """Localization can only propose repair, using a bound completed verdict."""
    data = unit['input']; step = data[KEY]
    from . import topo_ink_regions
    if topo_ink_regions.active(data):
        return topo_ink_regions.resolve(db, unit, result)
    if step['stage'] == 'review':
        from .climb_topos import VERIFY_SCHEMA
        schema = {**VERIFY_SCHEMA, 'properties': {
            key: value for key, value in VERIFY_SCHEMA['properties'].items() if key != 'remainingInk'}}
        jsonschema.validate({key: value for key, value in result.items() if key != 'provider'}, schema)
        return {**result, 'remainingInk': []}
    if step['stage'] != 'ink':
        raise ValueError('topo_verification_stage_invalid')
    jsonschema.validate({key: value for key, value in result.items() if key != 'provider'}, INK_SCHEMA)
    previous = db.execute("SELECT * FROM units WHERE id=%s AND version_id=%s AND kind='climb_topo_verify'",
                          (step['reviewId'], unit['version_id'])).fetchone()
    if (not previous or not active(previous['input']) or previous['input'][KEY]['stage'] != 'review'
            or not previous['receipt'] or previous['receipt'].get('localizationId') != str(unit['id'])
            or any(previous['input'].get(key) != data.get(key) for key in
                   ('cleanupId', 'result', 'imageBlob', 'originalSha256', 'lines', 'images', 'assetId'))):
        raise ValueError('topo_localization_binding')
    verdict = previous['receipt']
    if verdict.get('outcome') != 'UNRESOLVED' or not verdict.get('linesRegistered') or not verdict.get('rockPhotograph'):
        raise ValueError('topo_localization_verdict_invalid')
    return {**{key: verdict[key] for key in ('outcome', 'reason', 'linesRegistered', 'rockPhotograph', 'provider')},
            'remainingInk': result['remainingInk'],
            'localization': {'reviewId': str(previous['id']), 'provider': result['provider'], 'reason': result['reason']}}


def localize(db, unit, result):
    data = unit['input']
    if (data[KEY]['stage'] != 'review' or result['outcome'] != 'UNRESOLVED'
            or not result['linesRegistered'] or not result['rockPhotograph']
            or data.get('repairRound', 0) >= recovery.rounds(data)):
        return None
    from .topo_ink_regions import data_for, keys as region_keys
    identifier = add_unit(db, unit['version_id'], 'climb_topo_verify',
        region_keys(data[KEY]['baseKey'])[0], data_for({**data, KEY: {
            'policy': POLICY, 'stage': 'ink', 'rootKey': data[KEY]['rootKey'],
            'baseKey': data[KEY]['baseKey'],
            'reviewId': str(unit['id']), 'finding': result['reason']}}))
    return str(identifier)
