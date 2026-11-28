"""Look up the work recorded for historical omission and claim rechecks."""

UNIT_COLUMNS = 'id,kind,receipt,error_code,workflow_id,attempt,eligible_at,completed_at,ordinal'
RECHECK_AUDIT = 'interpretation.claim_recheck_requested'


def _units(db, ids):
    """Units by primary key, without their input (read by key only where a step needs it)."""
    return db.execute(f'''SELECT {UNIT_COLUMNS} FROM units WHERE id=ANY(%s::uuid[]) ORDER BY ordinal''',
                      ([str(i) for i in ids],)).fetchall() if ids else []


def _roots(db, version_id, subjects, pages):
    """Roots publishing these subjects' live facts on these pages: the readings recover_missing asks."""
    from .current_publications import active_sql
    return [r['interpretation_id'] for r in db.execute('''SELECT DISTINCT p.interpretation_id
        FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND b.source_subject_id=ANY(%s::uuid[]) AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+''' AND (f.page_id=ANY(%s::uuid[]) OR EXISTS(SELECT 1 FROM fact_evidence e
            WHERE e.fact_id=f.id AND e.page_id=ANY(%s::uuid[])))''',
        (version_id, subjects, pages, pages)).fetchall()] if subjects and pages else []


def _answer_rechecks(db, version_id, answer_ids, memo):
    """Work ids of the claim rechecks an answer itself requested (audit requestId = the answer, at or after its
    completion, which is the same transaction), on the roots its recovery targets (19l): recover_missing asks them,
    and they were never a cycle of it (Meca, 2026-11-22: 06fc6077's recheck 3b563d0e ran and completed, and its 27
    requirements read 'unplanned'). The audit is read by resource and action only (its index); details only for those
    rows."""
    found = []
    for answer_id in answer_ids:
        key = str(answer_id)
        if key not in memo:
            answer = db.execute('SELECT input, receipt, completed_at FROM units WHERE id=%s', (key,)).fetchone()
            pages = sorted({p for a in ((answer or {}).get('receipt') or {}).get('assessments', []) for p in a.get('pageIds', [])})
            roots = _roots(db, version_id, ((answer or {}).get('input') or {}).get('subjectIds') or [], pages) if answer else []
            memo[key] = [r['details']['workId'] for r in db.execute('''SELECT details FROM audit
                WHERE resource_id=ANY(%s::uuid[]) AND action=%s AND created_at>=%s ORDER BY id''',
                ([str(r) for r in roots], RECHECK_AUDIT, answer['completed_at'])).fetchall()
                if (r['details'] or {}).get('requestId') == key and (r['details'] or {}).get('workId')] if roots else []
        found.extend(memo[key])
    return found
