"""Canonical inventory reconciliation is independent of source discovery."""
from dbos import DBOS
from psycopg.types.json import Jsonb
from .db import audit, connect, enqueue
from .fact_revisions import wire_digest
import time


def observe(db,version,owner):
    from .climb_work import changed
    source=str(version['source_id'])
    prefixes=('climbing_ingest:'+source+':',source+':')
    aliases={key:value for key,value in owner['aliases'] if key.startswith(prefixes)}
    independent={}
    for state in owner['records']:
        if not state['independent']:continue
        record=state['record'];subjects=sorted(s['subjectId'] for s in record['sources'] if s['sourceId']==source)
        contributions=[c for c in state['contributions'] if not c['key'].startswith(('rocksuite:'+source+':',*prefixes))]
        independent[record['id']]=[wire_digest(contributions),subjects]
    basis={'aliases':aliases,'independent':independent}
    prior=db.execute('SELECT owner_basis FROM climb_reconciliation WHERE source_id=%s',(source,)).fetchone()
    old=prior['owner_basis'] if prior else None
    if old==basis:return
    subjects=set()
    if old:
        for key in old['aliases'].keys()|aliases.keys():
            if old['aliases'].get(key)!=aliases.get(key):subjects.add(key.rsplit(':',1)[1])
        for key in old['independent'].keys()|independent.keys():
            if old['independent'].get(key)!=independent.get(key):
                subjects.update(old['independent'].get(key,[None,[]])[1])
                subjects.update(independent.get(key,[None,[]])[1])
    db.execute('UPDATE climb_reconciliation SET owner_basis=%s WHERE source_id=%s AND owner_basis IS DISTINCT FROM %s',
        (Jsonb(basis),source,Jsonb(basis)))
    if subjects:changed(db,version['id'],subjects=sorted(subjects))


def settle_current_imports(db, version, owner):
    """Project current owner completion onto otherwise idle, exactly delivered work."""
    from .climb_assembly import source_rebuild_held
    source = str(version['source_id'])
    if owner['sourceId'] != source:
        return
    completed = {item['id'] for item in owner['imports'] if item['complete'] is True}
    heads = [{'climb': h['climb_id'], 'revision': h['revision'], 'head': str(h['revision_id'])}
             for h in owner['heads'] if h['operation'] == 'UPSERT' and h['climb_id'] in completed]
    if not heads or not db.execute('''SELECT id FROM versions WHERE id=%s AND source_id=%s AND current
            AND sha256=%s FOR NO KEY UPDATE SKIP LOCKED''', (version['id'], source, version['sha256'])).fetchone():
        return
    if source_rebuild_held(db, source) or db.execute('SELECT 1 FROM climb_withdrawal_requests WHERE source_id=%s',
                                                     (source,)).fetchone():
        return
    # An accepted head needs the exact ready assembly and SHA from this edition.
    # Read the delivered ledger once for this source, and only if it has eligible work.
    rows = db.execute('''WITH eligible AS MATERIALIZED (
        SELECT w.id,w.climb_id,w.assembly_id,w.generation,h.revision,h.head
        FROM jsonb_to_recordset(%s::jsonb) h(climb text,revision bigint,head text)
        JOIN climb_work w ON w.source_id=%s AND w.version_id=%s AND w.climb_id=h.climb
        JOIN sources s ON s.id=w.source_id
        JOIN climb_assemblies a ON a.id=w.assembly_id AND a.version_id=w.version_id
            AND a.climb_id=w.climb_id AND a.subject_id=w.subject_id AND a.dependency_sha256=w.input_sha256
        WHERE s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND w.state='pending' AND w.blocker='[]'::jsonb AND w.retry_at IS NULL
        AND w.generation=w.queued_generation AND w.generation=w.completed_generation
        AND a.state='ready' AND NOT coalesce(a.candidate ? 'retraction',false)
        AND NOT EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation=w.completed_generation AND d.blocking
            AND (r.state NOT IN ('verified','absent') OR r.receipt IS NULL))
        AND NOT EXISTS(SELECT 1 FROM climb_outbox o WHERE o.source_id=w.source_id AND o.climb_id=w.climb_id
            AND o.state IN ('pending','waiting'))
    ), latest AS MATERIALIZED (
        SELECT DISTINCT ON (o.climb_id) o.climb_id,o.id,o.assembly_id,o.version_id,o.revision,o.payload,o.receipt
        FROM climb_outbox o JOIN (SELECT DISTINCT climb_id FROM eligible) e ON e.climb_id=o.climb_id
        WHERE o.source_id=%s AND o.state='delivered' AND EXISTS(SELECT 1 FROM eligible)
        ORDER BY o.climb_id,o.revision DESC,o.id
    ), matched AS (
        SELECT e.id,l.id outbox_id,e.head,e.generation,e.assembly_id FROM eligible e JOIN latest l USING(climb_id)
        WHERE l.assembly_id=e.assembly_id AND l.version_id=%s AND l.revision=e.revision
        AND l.payload->>'sourceSha256'=%s AND l.payload->>'revisionId'=e.head
        AND l.payload->>'operation'='UPSERT' AND l.receipt->'complete'='false'::jsonb
    ), locked AS (
        SELECT m.* FROM matched m JOIN climb_work w ON w.id=m.id
        WHERE w.state='pending' AND w.generation=m.generation AND w.assembly_id=m.assembly_id
        AND w.queued_generation=m.generation AND w.completed_generation=m.generation
        AND w.blocker='[]'::jsonb AND w.retry_at IS NULL
        ORDER BY w.id LIMIT 32 FOR UPDATE OF w SKIP LOCKED
    )
    UPDATE climb_work w SET state='imported',last_progress_at=now(),updated_at=now()
    FROM locked m WHERE w.id=m.id RETURNING w.id,m.outbox_id,m.head''',
        (Jsonb(heads), source, version['id'], source, version['id'], version['sha256'])).fetchall()
    for row in rows:
        audit(db, None, 'rocksuite.climb_work.owner_completion_reconciled', row['id'],
              {'outboxId': str(row['outbox_id']), 'headRevisionId': row['head']})


@DBOS.step(name='reconcile_climb_inventory_once')
def reconcile_once(version_id,attempt=0):
    from .climb_assembly import snapshot,reconcile_inventory
    with connect() as db:
        version=db.execute('SELECT * FROM versions WHERE id=%s AND current',(version_id,)).fetchone()
    if not version:return
    try:
        owner=snapshot(str(version['source_id']))
        with connect() as db:
            reconcile_inventory(db,version,owner)
            observe(db,version,owner)
            settle_current_imports(db,version,owner)
    except Exception:
        # Failure to contact the owner is unknown inventory, never zero.
        with connect() as db:
            enqueue(db,'reconcile_climb_inventory',f'reconcile-climbs:{version_id}:{int(time.time())//60}:retry:{attempt+1}',
                [version_id,attempt+1],queue='climbs',delay=min(3600,60*2**min(attempt,6)))


@DBOS.workflow(name='reconcile_climb_inventory',max_recovery_attempts=None)
def reconcile_workflow(version_id:str,attempt:int=0):
    reconcile_once(version_id,attempt)
