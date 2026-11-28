"""Cursor through retained source work; observations keep the original event time."""
from . import model_trials


def group(db, work_id):
    row=db.execute("""SELECT v.source_id, u.input->>'originalSha256' original,
        coalesce(u.input#>>'{climbContext,climbId}',u.input#>>'{climb,id}',u.input->>'sourceSubjectId') subject,
        u.input->>'sectorSubjectId' sector,
        (SELECT array_agg(DISTINCT p.sha256 ORDER BY p.sha256)
         FROM interpretation_units i JOIN LATERAL jsonb_array_elements_text(i.page_ids) leaf(id) ON true
         JOIN pages p ON p.id=leaf.id::uuid AND p.version_id=i.version_id
         WHERE i.id=(u.input->>'interpretationId')::uuid AND i.version_id=v.id) pages
        FROM units u JOIN versions v ON v.id=u.version_id WHERE u.id=%s""", (work_id,)).fetchone()
    if not row:
        return None
    return model_trials.case_key(row['source_id'],row['original'],row['subject'],row['sector'],row['pages'])


def seed_human(db, cursor, limit):
    from .model_learning import human_decision
    if cursor['human_history_complete']:
        return 0
    # The UUID primary key bounds I/O even when a whole page contains system decisions.
    rows=db.execute("""WITH batch AS MATERIALIZED (SELECT id,fact_id,request_id,fact_sha256,evidence_sha256,decision,actor_id,created_at
        FROM decisions WHERE id>%s ORDER BY id LIMIT %s)
        SELECT d.id,d.decision,d.created_at,r.source_id,f.id fact_id,f.unit_id,f.fact_sha256,f.inherited_decision_id,
            r.state='committed' AND r.actor_id=d.actor_id AND (r.payload IS NULL OR r.authorization_id IS NOT NULL)
            AND r.input ? 'body' AND NOT r.input ? 'system' AND f.fact_sha256=d.fact_sha256
            AND f.evidence_sha256=d.evidence_sha256 qualifies
        FROM batch d LEFT JOIN facts f ON f.id=d.fact_id LEFT JOIN decision_requests r ON r.id=d.request_id ORDER BY d.id""",
        (cursor['human_cursor'],limit)).fetchall()
    for row in rows:
        if row['qualifies']:
            fact={**row, 'id':row['fact_id']}
            human_decision(db,fact,row['decision'],row['id'],row['source_id'],observed_at=row['created_at'])
    db.execute('UPDATE model_routing_refresh SET human_cursor=%s,human_history_complete=%s WHERE id=1',
                   (rows[-1]['id'] if rows else cursor['human_cursor'],len(rows)<limit))
    return len(rows)


def seed_reviews(db, cursor, limit):
    from .model_learning import assess
    if cursor['review_history_complete']:
        return 0
    rows=db.execute("""WITH batch AS MATERIALIZED (SELECT u.id,u.kind,u.input->>'readUnitId' author_work,
        u.receipt#>>'{provider,attemptId}' reviewer,u.receipt->'verified' verified,u.receipt->'findings' findings,
        u.input->>'interpretationId' root_id,u.completed_at FROM units u WHERE u.id>%s ORDER BY u.id LIMIT %s)
        SELECT b.*,a.receipt#>>'{provider,attemptId}' author FROM batch b LEFT JOIN units a
        ON a.id=(CASE WHEN b.kind='climb_inventory_verify' THEN b.author_work::uuid END) ORDER BY b.id""",
        (cursor['review_cursor'],limit)).fetchall()
    for row in rows:
        if (row['kind']=='climb_inventory_verify' and row['reviewer'] and row['author']
                and type(row['verified']) is bool and row['completed_at']):
            accepted = row['verified'] and not row['findings']
            assess(db,row['author'],accepted,'inventory-review:'+str(row['id']),reviewer_id=row['reviewer'],
                   observed_at=row['completed_at'])
        if row['kind']=='review_interpretation' and row['root_id'] and row['reviewer'] and row['completed_at']:
            record_checks(db,row['id'],row['root_id'],row['reviewer'],row['completed_at'])
    db.execute('UPDATE model_routing_refresh SET review_cursor=%s,review_history_complete=%s WHERE id=1',
               (rows[-1]['id'] if rows else cursor['review_cursor'],len(rows)<limit))
    return len(rows)


def record_checks(db, work_id, root_id, reviewer_id, observed_at=None):
    from .model_learning import assess
    if not reviewer_id:
        return
    rows = db.execute("""SELECT c.target,c.dependency_sha256,c.status,c.revision_id,a.receipt#>>'{provider,attemptId}' author
        FROM interpretation_checks c JOIN interpretation_revisions r ON r.id=c.revision_id
        JOIN units a ON a.id=r.work_id
        WHERE c.interpretation_id=%s AND c.work_id=%s AND a.kind IN ('understand','repair_interpretation')
        AND c.status IN ('accepted','rejected') AND c.status=c.evidence->>'status'
        AND a.receipt#>>'{provider,attemptId}' IS NOT NULL""", (root_id,work_id)).fetchall()
    cache={}
    for item in rows:
        author=target_author(db,item['revision_id'],item['target'],cache)
        if author != item['author']:
            continue
        facet = item['target'] + ':' + item['dependency_sha256']
        assess(db,item['author'],item['status']=='accepted','native-check:'+str(work_id)+':'+facet,
               reviewer_id=reviewer_id,facet=facet,observed_at=observed_at)


def target_author(db, revision_id, target, cache=None):
    """A repair earns quality evidence only for targets it actually changed.

    Formatting and inherited targets earn no semantic credit. Compare the two
    graphs against the same immutable evidence, so an evidence-only change
    cannot manufacture authorship for a repair model.
    """
    import json
    from . import blobs, knowledge
    cache={} if cache is None else cache
    if revision_id not in cache:
        row=db.execute("""SELECT r.parent_id,r.graph_blob,p.graph_blob parent_blob,u.kind,
            u.input->>'evidenceBlob' evidence_blob,u.receipt#>>'{provider,attemptId}' author
            FROM interpretation_revisions r JOIN units u ON u.id=r.work_id
            LEFT JOIN interpretation_revisions p ON p.id=r.parent_id WHERE r.id=%s""", (revision_id,)).fetchone()
        changed=None
        if row and row['kind']=='repair_interpretation' and row['parent_blob'] and row['evidence_blob']:
            packet=json.loads(blobs.read(row['evidence_blob']))
            current=knowledge.dependencies(json.loads(blobs.read(row['graph_blob'])),packet)
            previous=knowledge.dependencies(json.loads(blobs.read(row['parent_blob'])),packet)
            changed={key for key,value in current.items() if previous.get(key)!=value}
        cache[revision_id]=(row,changed)
    row,changed=cache[revision_id]
    if row and (row['kind']=='understand' or changed is not None and target in changed):
        return row['author']
    return None
