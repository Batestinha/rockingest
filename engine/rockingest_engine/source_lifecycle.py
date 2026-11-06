"""Review availability survives delivery retries and bounded follow-up work."""

# These jobs refine an already captured reading; their outputs still follow the
# normal evidence/approval rules. They are not prerequisites for reviewing it.
PRIMARY_WORK_SQL = "kind NOT IN ('map_calibration','topo_repair') AND coalesce(input->>'stage','') NOT IN ('label_nature','reread','linked_map','access_reading')"


def follow_up(db, version):
    delivery = db.execute("""SELECT count(*) pending,count(*) FILTER(WHERE error_code IS NOT NULL) failed
        FROM deliveries WHERE version_id=%s AND state NOT IN ('delivered','revoked')""", (version['id'],)).fetchone()
    errors = db.execute("""SELECT error_code code,count(*) count FROM deliveries WHERE version_id=%s
        AND state NOT IN ('delivered','revoked') AND error_code IS NOT NULL GROUP BY error_code ORDER BY error_code""",
        (version['id'],)).fetchall()
    work = db.execute(f"""SELECT CASE WHEN kind='topo_repair' THEN 'topo'
        WHEN input->>'stage'='access_reading' THEN 'access'
        WHEN NOT ({PRIMARY_WORK_SQL}) THEN 'map' ELSE 'recheck' END kind,
        count(*) pending,count(DISTINCT input->>'pageId') pages,
        count(*) FILTER(WHERE error_code IS NOT NULL) failed
        FROM units WHERE version_id=%s AND receipt IS NULL GROUP BY 1 ORDER BY 1""", (version['id'],)).fetchall()
    # Initial interpretation is shown in the main processing stages, not as a recheck.
    return {'delivery': {**delivery, 'errors': errors},
            'work': [r for r in work if r['kind'] != 'recheck' or version.get('review_ready_at')]}
