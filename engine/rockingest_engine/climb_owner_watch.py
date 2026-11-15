"""Canonical inventory reconciliation is independent of source discovery."""
from dbos import DBOS
from psycopg.types.json import Jsonb
from .db import connect,enqueue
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
    except Exception:
        # Failure to contact the owner is unknown inventory, never zero.
        with connect() as db:
            enqueue(db,'reconcile_climb_inventory',f'reconcile-climbs:{version_id}:{int(time.time())//60}:retry:{attempt+1}',
                [version_id,attempt+1],queue='delivery',delay=min(3600,60*2**min(attempt,6)))


@DBOS.workflow(name='reconcile_climb_inventory',max_recovery_attempts=None)
def reconcile_workflow(version_id:str,attempt:int=0):
    reconcile_once(version_id,attempt)
