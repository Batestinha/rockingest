"""Resume native plans after independently checked climb dependency work.

The original plan unit is the immutable checkpoint. It supplies intent, never
source facts or accepted checks. An executing or attempted step cannot yield.
"""
from .db import audit

POLICY = 'climb-plan-checkpoint-v1'
KEY = 'climbPlanCheckpoint'


def eligible(unit):
    data = unit['input']
    return (unit['kind'] in ('repair_interpretation', 'review_interpretation')
            and not unit.get('workflow_id') and not unit.get('attempt', 0)
            and bool(data.get('scope')) and isinstance(data.get('repairPlan'), list)
            and not any(data.get(key) for key in ('climbContext', KEY, 'feedbackId',
                'imageInspectionStage', 'imageVariantComparison', 'reconciliationProtocol',
                'planInspectionPolicy', 'formatSourceBlob')))


def carry(data):
    saved = data.get(KEY)
    return {KEY: saved} if isinstance(saved, dict) and saved.get('policy') == POLICY else {}


def resume(db, row, graph, packet, unit, checks, issues):
    """Only a verified context releases its saved plan, on the current graph."""
    from .climb_context_work import active, pending
    data = unit['input']
    saved = carry(data).get(KEY)
    if (not saved or not active(data.get('climbContext')) or data.get('repairPlan')
            or pending(graph, packet, data, checks, issues)):
        return False
    original = db.execute('SELECT * FROM units WHERE id=%s', (saved['workId'],)).fetchone()
    if (not original or str(original['version_id']) != str(row['version_id'])
            or original['input'].get('rootId') != str(row['id'])
            or not eligible(original)
            or not (original['receipt'] or {}).get('checkpointedForClimb')):
        raise ValueError('climb_plan_checkpoint_invalid')
    from . import interpretation as engine
    extra = {key: value for key, value in original['input'].items() if key not in
             ('recipe', 'interpretationId', 'rootId', 'evidenceBlob', 'revisionId', 'strategy')}
    extra.update(findings=issues, cycle=str(unit['id']), resumedPlanFrom=str(original['id']))
    work_id = engine.work(db, row, original['kind'], packet, **extra)
    kind = db.execute('SELECT kind FROM units WHERE id=%s', (work_id,)).fetchone()['kind']
    db.execute('UPDATE interpretation_units SET state=%s,completed_at=NULL WHERE id=%s',
               ('diagnosing' if kind == 'diagnose_interpretation' else
                'verifying' if kind == 'review_interpretation' else 'repairing', row['id']))
    audit(db, None, 'rocksuite.native_plan_resumed', row['id'], {
        'policy': POLICY, 'checkpointWorkId': str(original['id']), 'workId': str(work_id),
        'climbId': data['climbContext']['climbId'], 'revisionId': str(row['revision_id']),
        'acceptedCoverage': False, 'nativeChecksAuthored': False})
    return True
