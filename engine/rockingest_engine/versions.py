"""Version comparison is evidence based; inherited approval is a reference.

This module never inserts a human decision. Missing facts become review items
only after every capture and extraction unit for the new version has a receipt.
"""
from psycopg.types.json import Jsonb
from .db import digest, stable_id

SAFETY = {'access', 'closure', 'approach', 'parking', 'hazard', 'protection', 'bolts', 'parent'}


def previous_identical(db, version):
    # Identical source bytes do not make an obsolete guidebook layout reusable.
    # In particular, automatic forward reconstruction must not reactivate the
    # older completed version that triggered it.
    from .web_documents import OUTLINE_RECIPE
    from .interpretation import enabled
    from .knowledge import RECIPE
    return db.execute('''SELECT v.id FROM versions v WHERE source_id=%s AND number<%s AND sha256=%s
        AND complete_at IS NOT NULL AND reused_version_id IS NULL
        AND web_recipe IS NOT DISTINCT FROM %s
        AND (NOT %s OR EXISTS(SELECT 1 FROM interpretation_runs r WHERE r.version_id=v.id
            AND r.recipe=%s AND r.state='complete'))
        AND (web_recipe IS NULL OR (EXISTS(SELECT 1 FROM review_documents d WHERE d.version_id=v.id)
            AND NOT EXISTS(SELECT 1 FROM review_documents d WHERE d.version_id=v.id
                AND (NOT d.complete OR d.coverage->>'orderingRecipe' IS DISTINCT FROM %s))))
        ORDER BY number DESC LIMIT 1''',
        (version['source_id'],version['number'],version['sha256'],version['web_recipe'],enabled(db),RECIPE,OUTLINE_RECIPE)).fetchone()


def identity(fact):
    return fact['citation'].get('locator', {}).get('subject', {}).get('path') or [fact['subject_kind'], fact['subject_name'].casefold()]


def copy_entity(db, key, version_id):
    previous = db.execute('SELECT * FROM entities WHERE key=%s', (key,)).fetchone()
    if previous is None:
        return None
    parent = copy_entity(db, previous['parent_key'], version_id) if previous['parent_key'] else None
    current_key = stable_id(version_id, 'entity', *previous['identity_path'])
    db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
        (current_key, version_id, previous['kind'], previous['name'], previous['source_label'], parent,
         Jsonb(previous['identity_path']), Jsonb(previous['citation'])))
    return current_key


def reconcile(db, version):
    prior = db.execute('''SELECT * FROM versions WHERE source_id=%s AND number<%s
        AND complete_at IS NOT NULL AND reused_version_id IS NULL ORDER BY number DESC LIMIT 1''', (version['source_id'], version['number'])).fetchone()
    if not prior:
        return
    old = db.execute('''SELECT f.*,coalesce(d.id,f.inherited_decision_id) AS approval_id FROM facts f
        LEFT JOIN LATERAL(SELECT id FROM decisions WHERE fact_id=f.id AND decision='approved' ORDER BY created_at DESC LIMIT 1) d ON true
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed''', (prior['id'],)).fetchall()
    current = db.execute('SELECT * FROM facts WHERE version_id=%s AND NOT superseded AND NOT removed', (version['id'],)).fetchall()
    for previous in old:
        candidates = [fact for fact in current if identity(fact) == identity(previous) and fact['field'] == previous['field']]
        siblings = [fact for fact in old if identity(fact) == identity(previous) and fact['field'] == previous['field']]
        if len(siblings) > 1 or len(candidates) > 1:
            # One surviving value does not prove that every previously approved
            # value remains present (e.g. two independently stated hazards).
            candidates = [fact for fact in candidates if fact['value'] == previous['value']]
        for fact in candidates:
            if previous['approval_id'] and not previous['uncertain'] and not fact['uncertain'] and fact['field'] not in SAFETY \
                    and fact['value'] == previous['value'] and fact['citation']['sourceText'] == previous['citation']['sourceText'] \
                    and fact['citation']['locator']['sourceSha256'] == previous['citation']['locator']['sourceSha256']:
                db.execute('''UPDATE facts SET inherited_decision_id=%s WHERE id=%s AND inherited_decision_id IS NULL
                    AND NOT EXISTS(SELECT 1 FROM decisions WHERE fact_id=facts.id)
                    AND NOT EXISTS(SELECT 1 FROM units WHERE id=facts.unit_id AND kind='correct')''',
                           (previous['approval_id'], fact['id']))
        if candidates or not previous['approval_id']:
            continue
        key = stable_id(version['id'], 'removed', previous['id'])
        subject_key = copy_entity(db, previous['subject_key'], version['id']) or stable_id(version['id'], previous['subject_kind'], previous['subject_name'].casefold())
        # Original citation proves what was previously stated. The fully closed
        # new version proves the comparison was not made from a partial crawl.
        citation = {**previous['citation'], 'locator': {**previous['citation']['locator'],
                     'absentFromVersion': str(version['id']), 'completeSourceSha256': version['sha256']}}
        evidence_sha = digest(citation)
        citation['evidenceSha256'] = evidence_sha
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,
            citation,fact_sha256,evidence_sha256,uncertain,verification_note,ready,removed,recipe)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,true,%s) ON CONFLICT DO NOTHING''',
            (key, version['id'], previous['page_id'], previous['unit_id'], subject_key, previous['subject_kind'],
             previous['subject_name'], previous['field'], Jsonb(previous['value']), Jsonb(citation),
             digest({'removed': True, 'value': previous['value'], 'evidenceSha256': evidence_sha}), evidence_sha,
             'Not found in the completely captured and processed new version. Review this removal against the original citation.', previous['recipe']))
