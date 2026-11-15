"""Bounded native inspections followed by an independent whole-record review.

An inspection is an observation, never an accepted interpretation check. Only
the final native reviewer can accept the complete current dependency. Every
retained observation binds its actual response and supplied original pixels.
"""
import json
from functools import lru_cache

from . import blobs, knowledge as k
from .db import canonical
from .image_sources import attached, original, required, delivered

POLICY = 'bounded-native-original-inspections-v1'
STAGE = 'imageInspectionStage'
HISTORY = 'nativeImageInspections'
REQUIREMENTS = 'nativeImageInspectionRequirements'


@lru_cache(maxsize=256)
def certified(source_blob, response_blob, target, dependency):
    """Read exact native observation bytes; a history label alone proves nothing."""
    try:
        packet = json.loads(blobs.read(source_blob))
        output = json.loads(blobs.read(response_blob))
        stage = packet.get(STAGE, {})
        if stage.get('policy') != POLICY or stage.get('dependencies', {}).get(target) != dependency:
            return frozenset()
        if not any(c.get('target') == target and c.get('status') == 'accepted'
                   for c in output.get('checks', [])):
            return frozenset()
        if any(f.get('target') in (target, 'graph') for f in output.get('findings', [])):
            return frozenset()
        return delivered(source_blob)
    except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError):
        return frozenset()


def prior_originals(packet, target, dependency):
    result = set()
    if not dependency:
        return result
    for entry in packet.get(HISTORY, []):
        if (isinstance(entry,dict) and entry.get('sourcePacketBlob') and entry.get('responseBlob')
                and entry.get('target') == target and entry.get('dependency') == dependency):
            result.update(certified(entry['sourcePacketBlob'], entry['responseBlob'], target, dependency))
    return result


def observations(db, row, deps, current=None):
    rows = db.execute('''SELECT id,input,receipt FROM units
        WHERE version_id=%s AND input->>'rootId'=%s
        AND input ? %s AND receipt ? 'imageInspection'
        ORDER BY ordinal DESC LIMIT 128''', (row['version_id'], str(row['id']), STAGE)).fetchall()
    if current:
        unit, result = current
        rows = [{'id': unit['id'], 'input': unit['input'], 'receipt': result}, *rows]
    result = []
    seen = set()
    for unit in rows:
        receipt = unit['receipt']
        if not receipt.get('responseBlob'):
            continue
        stage = unit['input'].get(STAGE, {})
        for target, dependency in stage.get('dependencies', {}).items():
            if deps.get(target) != dependency:
                continue
            source = unit['input']['evidenceBlob']
            pixels = certified(source, receipt['responseBlob'], target, dependency)
            key = (str(unit['id']), target)
            if not pixels or key in seen:
                continue
            seen.add(key)
            raw = json.loads(blobs.read(receipt['responseBlob']))
            result.append({'workId': str(unit['id']), 'target': target, 'dependency': dependency,
                'sourcePacketBlob': source, 'responseBlob': receipt['responseBlob'],
                'originals': sorted(pixels), 'checks': [c for c in raw['checks'] if c['target'] == target]})
    return result


def prepare(db, row, graph, packet, extra, current=None):
    """Preserve the native plan, but execute overflowing evidence in finite calls."""
    from .source_retrieval import MAX_IDENTITY_IMAGES
    packet={key:value for key,value in packet.items() if key!=STAGE}
    extra={key:value for key,value in extra.items() if key!=STAGE}
    if extra.get('responseKind')=='inspect_interpretation':extra.pop('responseKind')
    needed = required(graph, packet, extra.get('targets', []))
    anchors = {a['id']: a for a in packet['anchors'] if a['kind'] == 'image'}
    from .source_retrieval import required_image_references
    requested=required_image_references(packet,graph,extra.get('targets',[]),
                                       extra.get('findings',[]),extra.get('evidenceScope'))
    for ref,targets in requested.items():
        if ref in anchors:
            for target in targets:
                if target in needed:needed[target].add(original(anchors[ref]))
    deps = None
    retained=packet.get(REQUIREMENTS,{})
    if retained:
        deps=k.dependencies(graph,packet)
        for target,item in retained.items():
            if target in needed and item['dependency']==deps.get(target):
                needed[target].update(item['originals'])
        packet={**packet,REQUIREMENTS:{target:item for target,item in retained.items()
                  if item['dependency']==deps.get(target)}}
    if packet.get(HISTORY):
        deps=deps or k.dependencies(graph,packet)
        packet={**packet,HISTORY:[item for item in packet[HISTORY]
                                  if item['dependency']==deps.get(item['target'])]}
    primary = {original(a) for a in packet['anchors']
               if a['kind'] == 'image' and a['id'] in packet['targets']}
    large = sorted(t for t, pixels in needed.items() if len(pixels - primary) > MAX_IDENTITY_IMAGES)
    if not large:
        return packet, extra
    deps=deps or k.dependencies(graph,packet)
    packet={**packet,REQUIREMENTS:{t:{'dependency':deps[t],'originals':sorted(needed[t])} for t in large}}
    packet = {**packet, HISTORY: observations(db, row, deps, current)}
    missing = {t: needed[t] - prior_originals(packet, t, deps[t]) for t in large}
    pending = set().union(*(missing.values())) - primary
    preferred = set(extra.get('evidenceScope') or [])
    order = sorted(anchors, key=lambda ref: (ref not in preferred, ref))
    selected, pixels = [], set()
    for ref in order:
        sha = original(anchors[ref])
        if sha in primary or (sha in pending and (sha in pixels or len(pixels) < MAX_IDENTITY_IMAGES)):
            selected.append(ref)
            if sha not in primary:
                pixels.add(sha)
    # The final independent reviewer receives retained native observations and
    # at most four originals. Historical observations cannot approve a record.
    inspecting = bool(pending)
    if not inspecting:
        selected = [a['id'] for a in attached(packet) if a['id'] not in packet['targets']]
    packet = {**packet, 'identityImageAttachments': selected}
    extra = {**extra, 'targets': large, 'scope': large,
             'evidenceScope': [a['id'] for a in attached(packet)],
             'responseKind': 'inspect_interpretation' if inspecting else 'review_interpretation'}
    extra.pop(STAGE, None)
    packet.pop(STAGE, None)
    if inspecting:
        stage = {'policy': POLICY, 'dependencies': {t: deps[t] for t in large},
                 'requiredOriginals': {t: sorted(needed[t]) for t in large}}
        extra[STAGE] = stage
        packet[STAGE] = stage
    packet['identityImageContext'] = {**packet.get('identityImageContext', {}),
        'inspectionPolicy': POLICY, 'inspectionStage': inspecting,
        'requiredDeferred': [], 'deferred': [],
        'remainingOriginals': sorted(pending - pixels)}
    return packet, extra


def commit(db, row, packet, graph, unit, result):
    """Keep actual bounded observations without inventing complete checks."""
    from . import interpretation as engine
    assessment = result['imageInspection']
    valid = set(unit['input'].get(STAGE, {}).get('dependencies', {}))
    issues = [f for f in assessment['findings'] if f['target'] in valid or f['target'] == 'graph']
    for check in assessment['checks']:
        if check['target'] in valid and check['status'] == 'rejected' and not any(
                f['target'] == check['target'] for f in issues):
            issues.append(k.finding(check['target'], 'record', 'review_rejection', check['reason']))
    engine.save_findings(db, row, row['revision_id'], issues, 'semantic')
    active = engine.findings(db, row['id'])
    deps, checks = engine.check_status(db, row, graph, packet)
    from .climb_context_work import carry
    context = carry(unit['input'])
    from .native_review_scope import carry as carry_native_review
    context.update(carry_native_review(unit['input']))
    if issues:
        engine.queue_repair(db, row, packet, graph, cycle=str(unit['id']),
                           repairPlan=unit['input'].get('repairPlan'), **context)
    else:
        engine.work(db, row, 'review_interpretation', packet,
            targets=sorted({t for t in deps if checks.get(t) != 'accepted'}|
                           {f['target'] for f in active if f['target'] in deps}), findings=active,
            cycle=str(unit['id']), repairPlan=unit['input'].get('repairPlan'),
            _native_inspection=(unit, result), **context)
        db.execute("UPDATE interpretation_units SET state='verifying',completed_at=NULL WHERE id=%s", (row['id'],))
    result.update(acceptedCoverage=False, nativeChecksAuthored=False, published=0)
