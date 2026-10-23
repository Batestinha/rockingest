"""Parser usefulness, version adoption and outstanding improvement work."""


def snapshot(db,version_id=None):
    condition='WHERE e.version_id=%s' if version_id else ''
    args=(version_id,) if version_id else ()
    rows=db.execute('''SELECT e.parser_version,count(*) extractions,sum(e.candidate_count) candidates,
        count(a.extraction_id) assessed,coalesce(sum((a.counts->>'unchanged')::int),0) unchanged,
        coalesce(sum((a.counts->>'corrected')::int),0) corrected,
        coalesce(sum((a.counts->>'rejected')::int),0) rejected,
        coalesce(sum((a.counts->>'missed')::int),0) missed,
        coalesce(sum((a.counts->>'unresolved')::int),0) unresolved
        FROM parser_extractions e LEFT JOIN LATERAL (SELECT * FROM parser_assessments a
            WHERE a.extraction_id=e.id ORDER BY a.created_at DESC,a.revision_id DESC LIMIT 1) a ON true
        '''+condition+' GROUP BY e.parser_version ORDER BY e.parser_version',args).fetchall()
    jobs=db.execute('''SELECT j.state,count(*) n FROM parser_improvement_jobs j
        JOIN parser_extractions e ON e.id=j.extraction_id '''+condition+' GROUP BY j.state ORDER BY j.state',args).fetchall()
    release=db.execute('SELECT parser_version,commit_sha,image_id,activated_at FROM parser_releases WHERE retired_at IS NULL').fetchone()
    if release:release={**release,'activated_at':release['activated_at'].isoformat()}
    return {'enabled':db.execute('SELECT parser_improvement_enabled FROM settings WHERE id=1').fetchone()['parser_improvement_enabled'],
            'versions':rows,'jobs':{r['state']:r['n'] for r in jobs},'activeRelease':release,
            'scope':'Literal route/problem name, grade and source citation; other fields are not yet scored.'}
