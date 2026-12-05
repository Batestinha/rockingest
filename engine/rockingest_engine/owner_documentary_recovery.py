"""Durable exact-seal receiver feature watcher in ordinary deterministic intake."""
from .db import connect
from . import owner_delivery_refusal as refusal

STEP='owner_documentary:'

def admit(db,row):
    from . import source_imports
    if not source_imports.enabled():
        return None
    # One already registered subject and its actual current section (no
    # arbitrary re-admission, whole-source scan or synthetic authorization).
    binding=db.execute("""SELECT a.subject_id,v.media_type,v.sha256 FROM climb_assemblies a
        JOIN versions v ON v.id=a.version_id AND v.current
        WHERE a.id=%s AND a.version_id=%s AND a.climb_id=%s AND v.source_id=%s""",
        (row['assembly_id'],row['version_id'],row['climb_id'],row['source_id'])).fetchone()
    if not binding or binding['sha256']!=row['payload'].get('sourceSha256'):
        return None
    if binding['media_type']=='application/pdf':
        section='numbered PDF'
    else:
        sections=db.execute("""SELECT s.section FROM source_import_sections s
            JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id
            WHERE s.version_id=%s AND EXISTS (SELECT 1 FROM jsonb_array_elements(u.input->'entries') e
            WHERE lower(e->>'subjectId')=%s) ORDER BY section LIMIT 2""",
            (row['version_id'],str(binding['subject_id']).lower())).fetchall()
        if len(sections)!=1:
            return None
        section=sections[0]['section']
    return source_imports.submit(db,row['version_id'],STEP+str(row['id']),section=section,
        deliveryId=str(row['id']),assemblyId=str(row['assembly_id']),climbId=row['climb_id'],
        payloadSha256=row['payload_sha256'],subjectId=str(binding['subject_id']))


def process(job):
    from . import source_imports,operation_modes,climb_assembly
    data=job['input']
    base={'deliveryId':data.get('deliveryId'),'payloadSha256':data.get('payloadSha256')}
    def hold(reason):
        return 'waiting',{**base,'reason':reason,'retryOn':'owner_capability_change',
                          'retryAfterSeconds':refusal.CAPABILITY_RECHECK_SECONDS}
    def stop(reason):
        return 'blocked',{**base,'reason':reason,'retryOn':'source_or_reader_change'}
    if not refusal.uuid_text(data.get('deliveryId')) or data.get('step')!=STEP+str(data.get('deliveryId')):
        return stop('owner_documentary_job_identity_changed')
    with connect() as db:
        row=db.execute("""SELECT o.*,a.subject_id,v.sha256 FROM climb_outbox o
            JOIN climb_assemblies a ON a.id=o.assembly_id AND a.version_id=o.version_id AND a.climb_id=o.climb_id
            JOIN versions v ON v.id=o.version_id AND v.current AND v.source_id=o.source_id
            JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
            WHERE o.id=%s AND o.version_id=%s AND o.source_id=%s""",
            (data['deliveryId'],job['version_id'],job['source_id'])).fetchone()
        if (not row or str(row['assembly_id'])!=data.get('assemblyId') or row['climb_id']!=data.get('climbId')
                or str(row['subject_id'])!=data.get('subjectId') or row['payload_sha256']!=data.get('payloadSha256')
                or row['sha256']!=data.get('sha256') or not refusal.documentary_payload(row)):
            return stop('owner_documentary_seal_changed')
        delivered=row['state']=='delivered' and bool(row['receipt'])
        if not delivered and (row['state'] not in ('pending','waiting') or row.get('error_code') not in (refusal.DOCUMENTARY_HELD,refusal.RULE_RECEIPT_PENDING)):
            return stop('owner_documentary_seal_not_current')
        witness=refusal.retained(db,row['id'])
        if not witness or witness.get('reason')!=refusal.DOCUMENTARY_DISABLED:
            return stop('owner_documentary_refusal_not_bound')
        if operation_modes.current(db)!='automatic':
            return hold('automatic_import_not_enabled')
        # Only the same immutable seal may be retried by this job.
        active=db.execute("""SELECT id FROM climb_outbox WHERE version_id=%s AND source_id=%s AND climb_id=%s
            AND state IN ('pending','waiting') ORDER BY id LIMIT 2""",
            (row['version_id'],row['source_id'],row['climb_id'])).fetchall()
        if not delivered and (len(active)!=1 or active[0]['id']!=row['id']):return hold('climb_receipt_identity_ambiguous')
    from foreground_delivery import deliver
    if delivered:
        # Already acknowledged in the original exact source job; no new POST.
        outcome={'receipts':[{'id':str(row['id']),'payloadSha256':row['payload_sha256'],'climbId':row['climb_id']}]}
    else:
        outcome=deliver(job['version_id'],climb_id=row['climb_id'],current={row['climb_id']:str(row['assembly_id'])})
    if outcome['receipts'] and all(x['id']==str(row['id']) and x['payloadSha256']==row['payload_sha256'] for x in outcome['receipts']):
        owner=climb_assembly.snapshot(str(row['source_id']))
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s AND current',(job['version_id'],)).fetchone()
            if version:climb_assembly.reconcile_inventory(db,version,owner)
        return 'completed',{**base,'reason':'owner_documentary_receipt_recovered','receipt':outcome['receipts'][0]}
    if outcome['receipts']:
        return stop('owner_documentary_receipt_scope_conflict')
    if outcome.get('reassemble'):
        return stop('owner_documentary_source_or_owner_changed')
    return hold((outcome.get('refusals') or [{}])[0].get('code','owner_documentary_receipt_pending'))
