"""Retain native checks when their exact obligations only become narrower.

Identity changes and coverage still require native checks. A retired unused
identity alternative can preserve an actual stronger relationship check.
This module never
changes a candidate or decides a source reading: it can only retain a stronger
accepted native check for the exact same local records and original evidence.
"""
import json

from .db import audit, canonical

LEGACY_POLICY = 'independent-source-support-v1'
POLICY = 'independent-source-support-v2'
RECONCILIATION = 'canonical-native-support-v4'


def defining_subject(item, packet):
    """A value reading retains semantic identity and its defining originals.

    External registry IDs and additional identity-only evidence have their own
    entity checks. Their verification remains a prerequisite for publication.
    """
    from .knowledge import definition_evidence
    result={**item,'existingKey':None,'evidence':list(definition_evidence(item,packet))}
    if 'existingSourceSubjectId' in result:result['existingSourceSubjectId']=None
    return result


def pin(packet):
    return packet if packet.get('independentSupportPolicy') == POLICY else {
        **packet, 'independentSupportPolicy': POLICY}


def proof_sources(db, row, graph, before, after, *, targets=None):
    """Return retained native receipts proving the narrower obligations; read-only."""
    from . import blobs, knowledge as k

    if after.get('independentSupportPolicy') != POLICY or not row.get('revision_id'):
        return {}
    prior = k.dependencies(graph, before)
    current = prior if before==after else k.dependencies(graph, after)
    candidates = {t for t in prior.keys() & current.keys()
                  if t.startswith(('claim:', 'feature:', 'entity:'))}
    if targets is not None:candidates &= set(targets)
    if not candidates:
        return {}
    saved = db.execute('''SELECT c.target,c.dependency_sha256,c.status,c.work_id,u.ordinal
        FROM interpretation_checks c JOIN units u ON u.id=c.work_id
        WHERE c.interpretation_id=%s AND c.target=ANY(%s)''',
        (row['id'], sorted(candidates))).fetchall()
    states = {(s['target'], s['dependency_sha256']): s['status'] for s in saved}
    owners = {(s['target'], s['dependency_sha256']): s['work_id'] for s in saved}
    latest_block={}
    for check in saved:
        if check['status'] in ('pending','rejected'):
            latest_block[check['target']]=max(latest_block.get(check['target'],-1),check['ordinal'])
    candidates = {t for t in candidates
                  if states.get((t, current[t])) != 'accepted'}
    # A new finding, rejection or explicitly requested pending recheck wins
    # over an older acceptance, even when the local source bytes are unchanged.
    blocked = {f['target'] for f in db.execute('''SELECT target FROM interpretation_findings
        WHERE interpretation_id=%s AND state='open' ''', (row['id'],)).fetchall()}
    if 'graph' in blocked:return {}
    candidates -= blocked
    candidates = {t for t in candidates if all(
        states.get((t, signature)) not in ('pending', 'rejected')
        for signature in (prior[t], current[t]))}
    if not candidates:
        return {}
    work = db.execute('''SELECT u.id,u.ordinal,u.input,u.receipt,count(*) AS covered FROM units u
        JOIN interpretation_checks c ON c.work_id=u.id
        WHERE c.interpretation_id=%s AND c.status='accepted' AND c.target=ANY(%s)
        AND u.version_id=%s AND u.input->>'interpretationId'=%s
        AND u.kind='review_interpretation' AND u.receipt IS NOT NULL
        GROUP BY u.id ORDER BY covered DESC,u.ordinal DESC LIMIT 8''',
        (row['id'], sorted(candidates),row['version_id'],str(row['id']))).fetchall()
    proven = {}
    for source in work:
        accepted = {check['target'] for check in
                    source['receipt'].get('assessment', {}).get('checks', [])
                    if check.get('status') == 'accepted'}
        packet = json.loads(blobs.read(source['input']['evidenceBlob']))
        revision=source['input'].get('revisionId')
        if not revision:continue
        checked=db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s AND interpretation_id=%s',
                           (revision,row['id'])).fetchone()
        if not checked:continue
        # Prove what the native reviewer ACTUALLY checked. Its immutable
        # revision must match the retained receipt, and its narrowed source
        # obligation must equal the current one. No inferred acceptance.
        checked_graph=json.loads(blobs.read(checked['graph_blob']))
        legacy = k.dependencies(checked_graph, packet)
        pinned=pin(packet)
        narrowed = legacy if pinned==packet else k.dependencies(checked_graph, pinned)
        from .identity_checks import narrower_dependencies
        identities=narrower_dependencies(checked_graph,packet,after,candidates-proven.keys())
        for target in sorted(candidates - proven.keys()):
            old = legacy.get(target)
            identity=identities.get(target)
            narrow=(identity['dependency'] if identity else None) if target.startswith('entity:') else narrowed.get(target)
            if (not old or narrow != current[target]
                    or target not in accepted
                    or source['ordinal']<=latest_block.get(target,-1)
                    or states.get((target, old)) != 'accepted'
                    or owners.get((target, old)) != source['id']):
                continue
            proven[target] = {'oldDependency': old, 'newDependency': current[target],
                              'nativeWorkId': source['id'],'nativeRevisionId':revision,
                              'nativeEvidenceBlob':source['input']['evidenceBlob'],
                              **({'retiredIdentityKeys':identity['retiredIdentityKeys']} if identity else {})}
    return proven


def adopt(db, row, graph, before, after, *, targets=None):
    proven = set()
    proofs=proof_sources(db,row,graph,before,after,targets=targets)
    if proofs:
        from . import blobs
        evidence_blob=blobs.put(canonical(after))
    for target, proof in proofs.items():
        copied = db.execute('''INSERT INTO interpretation_checks
            (interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
            SELECT interpretation_id,target,%s,revision_id,work_id,status,evidence
            FROM interpretation_checks WHERE interpretation_id=%s AND target=%s
                AND dependency_sha256=%s AND work_id=%s AND status='accepted'
            ON CONFLICT DO NOTHING''',
            (proof['newDependency'], row['id'], target, proof['oldDependency'],
             proof['nativeWorkId'])).rowcount
        if copied:
            from .identity_checks import NARROWING_POLICY
            audit(db, None, 'interpretation.source_support_reused', row['id'], {
                'policy': NARROWING_POLICY if target.startswith('entity:') else POLICY, 'target': target,
                **{key: value if isinstance(value,list) else str(value) for key,value in proof.items()},
                'candidateRevisionId':str(row['revision_id']),'candidateEvidenceBlob':evidence_blob,
                'candidateChanged': False, 'nativeResponseChanged': False,
                'identityAndCoverageChecksReused': target.startswith('entity:'),
                'coverageChecksReused':False})
        current = db.execute('''SELECT status FROM interpretation_checks
            WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s''',
            (row['id'], target, proof['newDependency'])).fetchone()
        if current and current['status'] == 'accepted':
            proven.add(target)
    return proven


def refresh(db, version_id):
    """Bounded automatic policy adoption; paid requests keep their exact input."""
    from . import blobs, interpretation as engine
    from .interpretation_publish import reconcile

    # Source-indexed receipt history is read once. A correlated rootId lookup
    # otherwise rescans every work item for every root on each maintenance pass.
    rows = db.execute('''WITH native AS MATERIALIZED (
            SELECT DISTINCT ON(u.input->>'interpretationId')
                u.input->>'interpretationId' AS root,u.id,u.input
            FROM units u WHERE u.version_id=%s
            AND u.kind='review_interpretation' AND u.receipt ? 'assessment'
            ORDER BY u.input->>'interpretationId',u.ordinal DESC),
        adopted AS MATERIALIZED (
            SELECT resource_id,details FROM audit
            WHERE action='interpretation.source_support_adopted'
            AND details->>'reconciliation'=%s)
        SELECT i.*,native.id AS latest_native_id
        FROM interpretation_units i LEFT JOIN native ON native.root=i.id::text
        WHERE i.version_id=%s
        AND i.revision_id IS NOT NULL AND i.state<>'excluded'
        -- Blocked roots belong to budget recovery and settle_blocked, which
        -- run later in the same pass, and settled roots stay settled until
        -- feedback or a recheck reopens them (the state change clears
        -- settled_reason). Queuing review for either kept a spent root
        -- cycling block -> new work -> block -> settle -> new work (2026-11-01).
        AND i.state<>'blocked' AND i.settled_reason IS NULL
        AND (EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text
            AND u.receipt IS NULL AND u.kind='review_interpretation')
            OR native.input->>'evidenceBlob'<>i.evidence_blob)
        AND NOT EXISTS(SELECT 1 FROM units u JOIN dbos.workflow_status w
            ON w.workflow_uuid=u.workflow_id WHERE u.input->>'interpretationId'=i.id::text
            AND u.receipt IS NULL AND w.status IN ('PENDING','ENQUEUED'))
        AND NOT EXISTS(SELECT 1 FROM adopted a WHERE a.resource_id=i.id
            AND a.details->>'revisionId'=i.revision_id::text
            AND a.details->>'evidenceBlob'=i.evidence_blob
            AND coalesce(a.details->>'nativeWorkId','')=coalesce(native.id::text,''))
        ORDER BY (i.state='complete' AND native.input->>'evidenceBlob'<>i.evidence_blob) DESC,
            NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text
            AND u.receipt IS NULL AND u.kind='review_interpretation'),i.ordinal
        LIMIT 8 FOR UPDATE OF i SKIP LOCKED''',
        (version_id, RECONCILIATION, version_id)).fetchall()
    for row in rows:
        before = json.loads(blobs.read(row['evidence_blob']))
        pending = db.execute('''SELECT 1 FROM units WHERE input->>'interpretationId'=%s
            AND receipt IS NULL LIMIT 1''', (str(row['id']),)).fetchone()
        # Idle legacy completions keep their packet and fact identifiers. A
        # late native reply to an already pinned packet still needs adoption.
        after = pin(before) if pending else before
        graph = engine.graph_for(db, row)
        reused = adopt(db, row, graph, before, after)
        changed = after != before
        if changed:
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                       (blobs.put(canonical(after)), row['id']))
        if changed or reused or after.get('independentSupportPolicy') == POLICY:
            reconcile(db, row, force=True)
            _, checks = engine.check_status(db, row, graph, after)
            from .knowledge import dependencies
            missing = [t for t in dependencies(graph, after) if checks.get(t) != 'accepted']
            pending = db.execute('''SELECT 1 FROM units WHERE input->>'interpretationId'=%s
                AND receipt IS NULL LIMIT 1''', (str(row['id']),)).fetchone()
            if missing:
                db.execute("UPDATE interpretation_units SET state=CASE WHEN state='complete' THEN 'verifying' ELSE state END,completed_at=NULL WHERE id=%s",
                           (row['id'],))
                # A missing historical proof creates ordinary native work;
                # the policy upgrade must never leave a false completion.
                if not pending:
                    engine.next_review(db, row, after, graph, cycle=POLICY)
                db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",
                           (version_id,))
                db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (version_id,))
            elif not engine.findings(db, row['id']) and not engine.k.validate(graph, after):
                waiting = db.execute('''SELECT u.* FROM units u WHERE u.input->>'interpretationId'=%s
                    AND u.receipt IS NULL ORDER BY u.ordinal FOR UPDATE''', (str(row['id']),)).fetchall()
                eligible = all(u['kind']=='review_interpretation' and u['attempt']==0
                    and u['workflow_id'] is None and not any(u['input'].get(f) for f in ('scope','instructions','repairPlan'))
                    and not db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s UNION ALL SELECT 1 FROM execution_spans WHERE unit_id=%s LIMIT 1',
                                       (u['id'],u['id'])).fetchone() for u in waiting)
                if eligible:
                    from psycopg.types.json import Jsonb
                    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
                        WHERE id=ANY(%s::uuid[])''', (Jsonb({'satisfiedByRetainedChecks':POLICY,
                            'acceptedCoverage':False,'newAgentResponse':False}), [str(u['id']) for u in waiting]))
                    engine.finish_verified(db, row)
        audit(db, None, 'interpretation.source_support_adopted', row['id'], {
            'policy': POLICY, 'reconciliation': RECONCILIATION,
            'evidenceBlob': blobs.put(canonical(after)),
            'nativeWorkId': str(row['latest_native_id']) if row['latest_native_id'] else None,
            'revisionId': str(row['revision_id']),
            'reused': sorted(reused), 'candidateChanged': False,
            'nativeResponseChanged': False, 'humanApprovalCreated': False})
    return len(rows)
