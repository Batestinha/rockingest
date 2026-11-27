"""Live climbs re-assembled when a release changes what a delivered climb holds.

User 2026-11-19, on stale parkings and approaches in Serra de Sintra: "we need to make relevant new code releases
automatically retire obsolete records so this doesnt happen again". A release that changes delivered content, or a rule
that holds climbs, adds a generation here: a JSON path selecting the delivered records the change can alter, and the
blockers whose rule it changes. Each current source version then re-requests, once, every climb whose latest delivery
holds such a record and every climb held by such a blocker. The climb's ordinary completion re-delivers it under the
new code, leaves it as it is when nothing changed, releases or keeps a hold by the new rule, or withdraws it when it
no longer passes: no person re-requests anything. climb_work_events marks a version done for a generation, so a restart neither repeats
nor misses one. The owner marks the window until re-delivery once its climb-obsolete notices are live (2.4.3).
"""
import logging

# (generation, JSON path over a delivered climb payload or None, blocker codes whose rule changed). Append only: a
# shipped generation never changes meaning.
GENERATIONS = (
    # Location attribution (train 3a, a1ca55f): holds on the original evidence's location signal are judged anew.
    ('location-attribution-v1', None, ('original_location_signal',)),
    # Parking road check (climb_approach_routing.PARKING_CHECK_RECIPE): every delivered parking with a position.
    ('parking-road-check-v1', '$.records[*] ? (@.fields.kind == "PARKING" && @.fields.spatial.point != null)', ()),
    # Rules 6: approaches are delivered without Rockingest's rating and ranking, and no climb waits for that rating.
    ('rules6-producer-v1', '$.records[*] ? (@.fields.kind == "APPROACH")', ('approach_classification_pending',)),
    # One subject per entity (current_publications.advance, source_identity): pitches held for a route their split
    # reading hid, and both sides of a split, are judged anew once the projection keeps one subject. So are climbs train
    # 4's pitch guards no longer fail (85630f2, 4ea50fb): 9 Cabo pitches sat in assembly backoff for hours, 2026-11-20.
    ('identity-rekey-v1', None, ('owning_route_unresolved', 'source_identity_split', 'assembly_failed')),
)
VERSIONS_PER_TICK = 2
REVOKED_HOLDS = 'revoked-source-review-holds-v1'
HOLDS_PER_TICK = 16


def rejudge_revoked_holds(db):
    """Revisit idle climbs whose last judgement missed a held reading with a retained proof."""
    from .climb_requirements import current_generation_sql
    from .climb_work import held_root_sql

    version = db.execute("""SELECT v.id,s.climb_rollout_subjects FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.scope<>'attachment' AND s.reading_policy IS NULL
        AND s.climb_workflow='requirements-v1' AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h
            WHERE h.source_id=s.id AND h.released_at IS NULL)
        AND NOT EXISTS(SELECT 1 FROM climb_work_events e WHERE e.version_id=v.id AND e.event_key=%s)
        ORDER BY v.id LIMIT 1""", (REVOKED_HOLDS,)).fetchone()
    if not version:
        return
    # Serialize the cursor without taking a source-version lock away from its readers.
    if not db.execute('SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS acquired', (REVOKED_HOLDS,)).fetchone()['acquired']:
        return
    # Let an outstanding generation run normally. Mark each requested climb within the
    # transaction so another unresolved assembly error cannot reopen it every pass.
    rows = db.execute(f"""SELECT w.id FROM climb_work w WHERE w.version_id=%s AND w.state='blocked'
        AND w.assembly_id IS NOT NULL AND w.generation=w.completed_generation
        AND (%s::uuid[] IS NULL OR w.subject_id=ANY(%s::uuid[]))
        AND NOT EXISTS(SELECT 1 FROM climb_work_events e WHERE e.version_id=w.version_id AND e.event_key=%s||':'||w.id)
        AND EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.blocking AND d.generation={current_generation_sql()}
            AND r.version_id=w.version_id AND r.state='blocked' AND r.receipt IS NOT NULL
            AND r.reason='native_proof_revoked' AND {held_root_sql('r')}
            AND NOT (w.blocker ? ('source_review_held:' || (r.input->>'rootId')))
        )
        ORDER BY w.id LIMIT %s FOR UPDATE OF w""",
        (version['id'],version['climb_rollout_subjects'],version['climb_rollout_subjects'],REVOKED_HOLDS,HOLDS_PER_TICK)).fetchall()
    ids = [row['id'] for row in rows]
    if ids:
        db.execute("""UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE id=ANY(%s::uuid[])""", (ids,))
        db.execute("""INSERT INTO climb_work_events(version_id,event_key)
            SELECT %s,%s||':'||id FROM unnest(%s::uuid[]) id ON CONFLICT DO NOTHING""", (version['id'], REVOKED_HOLDS, ids))
    if len(ids) < HOLDS_PER_TICK:
        db.execute('INSERT INTO climb_work_events(version_id,event_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                   (version['id'], REVOKED_HOLDS))


def maintain(db):
    """A few versions per tick; versions with nothing delivered are done at once."""
    from .climb_assembly import request
    for generation, path, blockers in GENERATIONS:
        key = 'content-generation:' + generation
        # A blocker is stored as a JSON array of codes, each optionally ':'-qualified.
        held = [f'%"{code}"%' for code in blockers] + [f'%"{code}:%' for code in blockers]
        db.execute('''INSERT INTO climb_work_events(version_id,event_key)
            SELECT v.id,%s FROM versions v WHERE v.current
            AND (%s::text IS NULL OR NOT EXISTS(
                SELECT 1 FROM climb_outbox o WHERE o.source_id=v.source_id AND o.state='delivered'))
            AND NOT EXISTS(SELECT 1 FROM climb_work w WHERE w.version_id=v.id AND w.blocker::text LIKE ANY(%s::text[]))
            ON CONFLICT DO NOTHING''', (key, path, held))
        due = db.execute('''SELECT v.id,v.source_id FROM versions v WHERE v.current AND NOT EXISTS(
            SELECT 1 FROM climb_work_events e WHERE e.version_id=v.id AND e.event_key=%s)
            ORDER BY v.id LIMIT %s''', (key, VERSIONS_PER_TICK)).fetchall()
        for version in due:
            # Only each climb's latest delivered payload is read, never the history behind it.
            climbs = [row['climb_id'] for row in db.execute('''WITH latest AS (
                    SELECT DISTINCT ON (climb_id) id FROM climb_outbox WHERE source_id=%s AND state='delivered'
                    ORDER BY climb_id,created_at DESC,id)
                SELECT o.climb_id FROM climb_outbox o JOIN latest l ON l.id=o.id
                WHERE o.payload->>'operation'='UPSERT' AND jsonb_path_exists(o.payload,%s::jsonpath)
                ORDER BY o.climb_id''', (version['source_id'], path)).fetchall()] if path else []
            subjects = [str(row['subject_id']) for row in db.execute('''SELECT subject_id FROM climb_work
                WHERE version_id=%s AND blocker::text LIKE ANY(%s::text[]) ORDER BY subject_id''',
                (version['id'], held)).fetchall()] if held else []
            for climb in climbs:
                request(db, version['id'], climb_id=climb)
            if subjects:
                request(db, version['id'], subjects=subjects)
            db.execute('INSERT INTO climb_work_events(version_id,event_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                       (version['id'], key))
            if climbs or subjects:
                logging.getLogger(__name__).info('content generation %s re-requested %d delivered and %d held climbs of version %s',
                                                 generation, len(climbs), len(subjects), version['id'])
