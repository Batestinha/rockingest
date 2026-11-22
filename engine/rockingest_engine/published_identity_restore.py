"""Restore a root's published identities without a model (sidecar-e7, 2026-11-22).

A repair that re-emitted keyless entities left them keyless, and under a changed path they would project to new subjects.
A person's identity recheck asks a model to set the keys back, and at Penoita MAR26 its repair ignored two of three explicit
bindings. This command applies the engine's own identity_continuity rule to a root's CURRENT revision instead: the same
guards (an identity anchor unchanged, no identity finding asking for another key, never a key another entity holds), as an
engine-produced repair committed through the ordinary path (revision with its parent, findings, discovery, the next review).

preview(db, root) writes nothing and returns the plan with its hash. apply(db, root, plan_hash, by) requires that hash and
refuses if the plan changed since, if nothing would be kept, or if the root has open work other than unstarted operator
holds, which it closes as replaced.
"""
import json

from psycopg.types.json import Jsonb

from . import blobs, knowledge as k
from .db import audit, canonical, digest

ACTION = 'interpretation.published_identities_restored'


def _context(db, root_id):
    from .interpretation import continuity_plan, graph_for
    row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root_id,)).fetchone()
    if not row or not row['revision_id']:
        raise ValueError('restore_requires_interpretation')
    graph = graph_for(db, row)
    packet = json.loads(blobs.read(row['evidence_blob']))
    updated, kept = continuity_plan(db, row, graph, packet)
    open_units = db.execute("""SELECT u.id::text id, u.kind, u.error_code, u.workflow_id,
            EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id) attempted
        FROM units u WHERE u.input->>'interpretationId'=%s AND u.receipt IS NULL ORDER BY u.id""", (str(row['id']),)).fetchall()
    return row, graph, packet, updated, kept, open_units


def _plan(row, kept, open_units):
    return {'root': str(row['id']), 'revision': str(row['revision_id']),
            'kept': sorted(kept, key=lambda item: item['entity']),
            'replaces': [u['id'] for u in open_units]}


def preview(db, root_id):
    row, _graph, _packet, _updated, kept, open_units = _context(db, root_id)
    plan = _plan(row, kept, open_units)
    blocking = [u['id'] for u in open_units if not held(u)]
    return {**plan, 'planHash': digest(plan), 'openUnits': [dict(u) for u in open_units], 'refusedBy': blocking}


def held(unit):
    return (str(unit['error_code'] or '').startswith('operator_held:') and not unit['workflow_id'] and not unit['attempted'])


def apply(db, root_id, plan_hash, by):
    from .interpretation import commit, findings as root_findings, resolve_existing_references, work
    if not str(by or '').strip():
        raise ValueError('restore_requires_approver')
    row, graph, packet, updated, kept, open_units = _context(db, root_id)
    plan = _plan(row, kept, open_units)
    if digest(plan) != plan_hash:
        raise ValueError('restore_plan_changed')
    if not kept:
        raise ValueError('restore_nothing_to_keep')
    if any(not held(u) for u in open_units):
        raise ValueError('restore_root_has_open_work')
    request = digest({'restore': plan, 'by': by})
    for unit in open_units:
        db.execute("""UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s AND receipt IS NULL""",
                   (Jsonb({'replacedByIdentityRestore': request, 'acceptedCoverage': False}), unit['id']))
    targets = {'entity:' + item['entity'] for item in kept}
    asked = [f for f in root_findings(db, row['id']) if f['target'] in targets]
    unit_id = work(db, row, 'repair_interpretation', packet, findings=asked, cycle=request, lane='recovery', _release_held=True)
    unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
    if not unit or unit['receipt'] is not None:
        raise ValueError('restore_repair_not_planned')
    keys = {item['entity']: item['key'] for item in kept}
    patch = {'baseRevision': str(row['revision_id']), **{'upsert' + c.title(): [] for c in k.COLLECTIONS},
             **{'remove' + c.title(): [] for c in k.COLLECTIONS}}
    patch['upsertEntities'] = [{**e, 'existingKey': keys[e['id']]} for e in graph['entities'] if e['id'] in keys]
    validation = k.validate(updated, resolve_existing_references(db, row['version_id'], packet, updated))
    version = db.execute('SELECT * FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
    commit(db, unit, version, {'graph': updated, 'validation': validation, 'patch': patch,
                               'responseBlob': blobs.put(canonical(patch)),
                               'provider': {'deterministic': 'identity-continuity', 'requestId': request}})
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',
               (Jsonb({'identityRestore': request, 'kept': kept, 'deterministic': True}), unit_id))
    audit(db, None, ACTION, row['id'], {'plan': plan, 'planHash': plan_hash, 'approvedBy': by, 'requestId': request,
                                        'repairWorkId': str(unit_id), 'validationFindings': len(validation)})
    return {'repairWorkId': str(unit_id), 'kept': kept, 'replaced': plan['replaces'], 'validationFindings': len(validation)}
