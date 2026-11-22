"""Parser usefulness, version adoption and outstanding improvement work."""
import time

# A source's parser summary is read for its Sources row, which the overview watcher rebuilds every round while the page is
# open; its native-cost join over agent_attempts and units was the watcher's busiest statement (15 of 40 samples, b9 2026-11-22
# 13:53). Kept per version for SNAPSHOT_SECONDS: parser work moves over hours. The whole-system summary is not kept.
SNAPSHOT_SECONDS = 600
MAX_KEPT = 500
_kept = {}


def snapshot(db, version_id=None, *, clock=time.monotonic):
    if version_id is None:
        return _snapshot(db, None)
    now, key = clock(), str(version_id)
    hit = _kept.get(key)
    if hit and now - hit[0] < SNAPSHOT_SECONDS:
        return hit[1]
    value = _snapshot(db, version_id)
    if len(_kept) >= MAX_KEPT:
        _kept.clear()
    _kept[key] = (now, value)
    return value


OBSERVATION_KINDS = ('parser_observe', 'parser_verify_observation')


def _snapshot(db,version_id=None):
    condition='WHERE e.version_id=%s' if version_id else ''
    args=(version_id,) if version_id else ()
    rows=db.execute('''SELECT e.parser_version,e.parser_code_sha256,count(*) extractions,sum(e.candidate_count) candidates,
        count(a.extraction_id) assessed,coalesce(sum((a.counts->>'unchanged')::int),0) unchanged,
        coalesce(sum((a.counts->>'corrected')::int),0) corrected,
        coalesce(sum((a.counts->>'rejected')::int),0) rejected,
        coalesce(sum((a.counts->>'missed')::int),0) missed,
        coalesce(sum((a.counts->>'unresolved')::int),0) unresolved
        FROM parser_extractions e LEFT JOIN LATERAL (SELECT * FROM parser_assessments a
            WHERE a.extraction_id=e.id ORDER BY a.created_at DESC,a.revision_id DESC LIMIT 1) a ON true
        '''+condition+(' AND ' if condition else ' WHERE ')+"e.component='text_candidates' GROUP BY e.parser_version,e.parser_code_sha256 ORDER BY e.parser_version",args).fetchall()
    jobs=db.execute('''SELECT j.state,count(*) n FROM parser_improvement_jobs j
        JOIN parser_extractions e ON e.id=j.extraction_id '''+condition+' GROUP BY j.state ORDER BY j.state',args).fetchall()
    release=db.execute('SELECT parser_version,commit_sha,image_id,activated_at FROM parser_releases WHERE retired_at IS NULL').fetchone()
    if release:release={**release,'activated_at':release['activated_at'].isoformat()}
    components=db.execute('''SELECT e.parser_version,e.parser_code_sha256,e.component,e.measurement_mode,count(*) extractions,
        sum(e.candidate_count) observations,count(a.extraction_id) assessed,sum(e.deterministic_seconds) deterministic_seconds,
        coalesce(sum((a.counts->>'unchanged')::int),0) unchanged,
        coalesce(sum((a.counts->>'corrected')::int),0) corrected,
        coalesce(sum((a.counts->>'rejected')::int),0) rejected,
        coalesce(sum((a.counts->>'missed')::int),0) missed,
        coalesce(sum((a.counts->>'unresolved')::int),0) unresolved
        FROM parser_extractions e LEFT JOIN LATERAL (SELECT * FROM parser_assessments a WHERE a.extraction_id=e.id
          ORDER BY a.created_at DESC,a.revision_id DESC,a.policy DESC LIMIT 1) a ON true
        '''+condition+' GROUP BY e.parser_version,e.parser_code_sha256,e.component,e.measurement_mode ORDER BY 1,2,3,4',args).fetchall()
    visual=db.execute('SELECT state,count(*) n FROM parser_visual_runs '+('WHERE version_id=%s ' if version_id else '')+
                      'GROUP BY state',args).fetchall()
    observations=db.execute('''SELECT o.state,count(*) n FROM parser_component_observations o
        JOIN parser_extractions e ON e.id=o.extraction_id '''+condition+' GROUP BY o.state',args).fetchall()
    # Driven from the observation units only (19l, 2026-11-22): joined from every agent attempt, the observationId lookup
    # detoasted every called unit's input (~1 GB, a sequential scan of units) once per source row, and warm_overview builds
    # every row at start: 19k's restart minute read units TOAST at 3.75 GB/min with this statement on top (sampler 16:35).
    # Only these two kinds carry input.observationId (live, 2026-11-22: 1,967 + 1,163, no other kind); the version's units
    # through units_version_id_kind_input_key_key, their attempts by unit id: 21 ms for Cabo.
    native=db.execute('''SELECT e.component,count(*) attempts,
        coalesce(sum(extract(epoch FROM a.finished_at-a.created_at)),0)::float seconds
        FROM units u JOIN agent_attempts a ON a.unit_id=u.id
        JOIN parser_component_observations o ON o.id::text=u.input->>'observationId'
        JOIN parser_extractions e ON e.id=o.extraction_id
        WHERE u.kind=ANY(%s)'''+(' AND u.version_id=%s AND e.version_id=%s' if version_id else '')+' GROUP BY e.component',
        (list(OBSERVATION_KINDS),)+((version_id, version_id) if version_id else ())).fetchall()
    return {'enabled':db.execute('SELECT parser_improvement_enabled FROM settings WHERE id=1').fetchone()['parser_improvement_enabled'],
            'versions':rows,'jobs':{r['state']:r['n'] for r in jobs},'activeRelease':release,
            'components':components,'visualRuns':{r['state']:r['n'] for r in visual},
            'componentObservations':{r['state']:r['n'] for r in observations},'componentNativeCalls':native,
            'scope':'Text: literal route/problem name, grade and source citation. Visual: independently verified component assertions; retrospective replay is separate from forward reuse.'}
