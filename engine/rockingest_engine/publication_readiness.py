"""Publication waits on a subject's evidence, never an unrelated source branch.

Keep unresolved identities and their descendants together. This does not decide
facts or bypass review: ordinary clean-fact and human-approval rules still apply.
"""


def held_subjects_cte(version):
    """SQL CTEs shared by selection and positioning; version is a SQL placeholder."""
    from .current_publications import active_sql
    return f"""open_publication_roots AS (
        SELECT id FROM interpretation_units WHERE version_id={version} AND state NOT IN ('complete','excluded')
    ), publication_holds(subject_key) AS (
        SELECT DISTINCT f.subject_key FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
          WHERE f.version_id={version} AND NOT f.superseded AND NOT f.removed
            AND {active_sql(keyed_absence=True)}
            AND p.interpretation_id IN (SELECT id FROM open_publication_roots)
        UNION SELECT r.subject_key FROM interpretation_reconciliations r
          WHERE r.version_id={version} AND r.interpretation_id IN (SELECT id FROM open_publication_roots)
        UNION SELECT (regexp_matches(f.details::text,
          '([0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}})','g'))[1]
          FROM interpretation_findings f WHERE f.interpretation_id IN (SELECT id FROM open_publication_roots)
            AND f.code='identity' AND f.state='open'
        UNION SELECT f.subject_key FROM facts f WHERE f.version_id={version}
          AND NOT f.superseded AND NOT f.removed AND NOT f.ready
          AND {active_sql(keyed_absence=True)}
        UNION SELECT f.subject_key FROM units u JOIN facts f ON f.page_id::text=u.input->>'pageId'
          WHERE u.version_id={version} AND f.version_id={version}
            AND u.kind='map_calibration' AND u.receipt IS NULL AND NOT f.superseded AND NOT f.removed
            AND {active_sql(keyed_absence=True)}
    ), held_publication_subjects(subject_key) AS (
        SELECT subject_key FROM publication_holds WHERE subject_key IS NOT NULL
        UNION SELECT e.key FROM entities e JOIN held_publication_subjects h ON h.subject_key=e.parent_key
          WHERE e.version_id={version}
    )"""


def settled_subjects(db, version_id):
    rows = db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')}
        SELECT e.key FROM entities e WHERE e.version_id=%(version)s
          AND NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=e.key)
        ORDER BY e.key LIMIT 50001''', {'version': version_id}).fetchall()
    if len(rows) > 50000:
        raise ValueError('Settled publication exceeds its subject bound')
    return frozenset(row['key'] for row in rows)
