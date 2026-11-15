"""Ask for missing native proof before rewriting an already resolved draft."""
import json

from psycopg.types.json import Jsonb

from . import blobs, knowledge as k
from .db import audit, digest

POLICY = 'native-resolution-requires-explicit-check-v1'
MARKER = 'resolutionCheckRecovery'
# Units already found to need no check, keyed by everything targets() reads.
# Without this every 5 s maintenance tick re-validated the same graphs.
_NOT_NEEDED = set()


def targets(unit, assessment, issues, graph, packet):
    """A native resolution is intent to verify, never check authority itself."""
    if (not issues or unit['input'].get(MARKER) or unit['input'].get('repairPlan')
            or k.validate(graph, packet)):
        return []
    resolved = {d['id'] for d in assessment.get('dispositions', [])
                if d['status'] in ('resolved', 'not_applicable')}
    checked = {c['target'] for c in assessment.get('checks', [])}
    continuing = {k.finding_id(unit['input']['rootId'], f)
                  for f in assessment.get('findings', [])}
    dependencies = k.dependencies(graph, packet)
    if any(f['origin'] == 'structural' or f['id'] not in resolved
           or f['id'] in continuing or f['target'] not in dependencies
           or f['target'] in checked for f in issues):
        return []
    return sorted({f['target'] for f in issues})


def recover(db, row, packet, graph, review, assessment, issues, *, replaced=None):
    """Keep findings open and obtain an actual independent target check."""
    required = targets(review, assessment, issues, graph, packet)
    if not required:
        return False
    from . import interpretation as engine
    from .image_sources import record_references
    evidence = {ref for f in issues for ref in f.get('evidence', [])}
    for refs in record_references(graph, required).values():
        evidence.update(refs)
    marker = {'policy': POLICY, 'reviewWorkId': str(review['id']),
              'findingIds': sorted(f['id'] for f in issues), 'requiredChecks': required}
    from .climb_context_work import carry
    identifier = engine.work(db, row, 'review_interpretation', packet,
        targets=required, scope=required, evidenceScope=sorted(evidence), findings=issues,
        cycle=str(review['id']), **{MARKER: marker}, **carry(review['input']),
        instructions='The retained native reviewer resolved these findings but omitted their target checks. '
        'Independently inspect the CURRENT candidate and supplied original evidence; return the required '
        'checks and explicit finding dispositions. Prior resolution text is not accepted proof. '
        'The candidate may already contain the correction; reject only a concrete remaining source error. '
        'Do not request a redundant patch merely because the independent check was absent.')
    kind = db.execute('SELECT kind FROM units WHERE id=%s', (identifier,)).fetchone()['kind']
    db.execute('UPDATE interpretation_units SET state=%s,completed_at=NULL WHERE id=%s',
               ('diagnosing' if kind == 'diagnose_interpretation' else 'verifying', row['id']))
    db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s", (row['version_id'],))
    db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (row['version_id'],))
    if replaced:
        db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
            WHERE id=%s''', (Jsonb({'replacedByResolutionCheck': str(identifier), 'policy': POLICY,
                                    'acceptedCoverage': False, 'retainedInputs': True}), replaced['id']))
    audit(db, None, 'interpretation.resolution_check_requested', row['id'], {
        **marker, 'workId': str(identifier),
        'replacedUnattemptedWorkId': str(replaced['id']) if replaced else None,
        'candidateChanged': False, 'nativeChecksAuthored': False, 'findingsResolved': False})
    return True


def refresh(db, version_id):
    """Adopt the handoff for untouched recovery jobs, preserving paid requests."""
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        return 0
    rows = db.execute('''SELECT u.*,p.id AS review_id,p.input AS review_input,p.receipt AS review_receipt
        FROM units u JOIN units p ON p.id=CASE
            WHEN u.input->>'cycle' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN (u.input->>'cycle')::uuid END AND p.version_id=u.version_id
        JOIN interpretation_units i ON i.id::text=u.input->>'rootId'
        WHERE u.version_id=%s AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.attempt=0
        AND u.kind IN ('repair_interpretation','diagnose_interpretation')
        AND NOT(u.input ? %s) AND NOT(p.input ? %s)
        AND coalesce(u.input->'repairPlan','null'::jsonb) IN ('null'::jsonb,'[]'::jsonb)
        AND p.kind='review_interpretation' AND p.receipt ? 'assessment'
        AND i.revision_id::text=u.input->>'revisionId'
        AND i.revision_id::text=p.input->>'revisionId'
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
        AND NOT EXISTS(SELECT 1 FROM units other WHERE other.input->>'rootId'=u.input->>'rootId'
            AND other.receipt IS NULL AND other.id<>u.id)
        ORDER BY u.ordinal LIMIT 8 FOR UPDATE OF u SKIP LOCKED''',
                      (version_id, MARKER, MARKER)).fetchall()
    from . import interpretation as engine
    changed = 0
    if len(_NOT_NEEDED) > 10000:
        _NOT_NEEDED.clear()
    for old in rows:
        row = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE',
                         (old['input']['rootId'],)).fetchone()
        issues = engine.findings(db, row['id'])
        # Unit input, review receipt, revision graph and evidence are immutable
        # for these identifiers; findings are compared by content.
        key = (str(old['id']), str(old['review_id']), str(row['revision_id']), row['evidence_blob'],
               digest(json.dumps(issues, sort_keys=True, default=str)))
        if key in _NOT_NEEDED:
            continue
        packet = json.loads(blobs.read(row['evidence_blob']))
        review = {'id': old['review_id'], 'input': old['review_input']}
        if recover(db, row, packet, engine.graph_for(db, row), review,
                   old['review_receipt']['assessment'], issues, replaced=old):
            changed += 1
        else:
            _NOT_NEEDED.add(key)
    return changed
