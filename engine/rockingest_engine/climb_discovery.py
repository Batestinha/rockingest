"""An unverified source entry can own work, never acceptance or a fact binding."""
import json
from psycopg.types.json import Jsonb
from . import blobs,knowledge as k
from .db import stable_id
from .fact_revisions import wire_digest
from .climb_readiness import required_subject_targets
from .climb_context_work import targets as closure
from .field_reconciliation import PROTOCOL as COMPARISON, is_packet

POLICY='climb-entry-discovery-v2'


def remember(db,row):
    db.execute('''INSERT INTO climb_discovery_heads(root_id,revision_id,policy) VALUES(%s,%s,%s)
        ON CONFLICT(root_id) DO UPDATE SET revision_id=excluded.revision_id,policy=excluded.policy,updated_at=now()
        WHERE ROW(climb_discovery_heads.revision_id,climb_discovery_heads.policy)
            IS DISTINCT FROM ROW(excluded.revision_id,excluded.policy)''',(row['id'],row['revision_id'],POLICY))


def register(db,row,graph,packet):
    from .climb_work import enabled
    if not enabled(db,row['version_id']):return
    if is_packet(packet):
        # A field comparison copies existing identities/photos as read-only
        # context. It cannot discover a new climb or reopen source coverage.
        previous=db.execute('SELECT policy FROM climb_discovery_heads WHERE root_id=%s',(row['id'],)).fetchone()
        if not previous or previous['policy']!=POLICY:
            db.execute('''UPDATE climb_work w SET generation=generation+1,updated_at=now()
                WHERE EXISTS(SELECT 1 FROM climb_work_origins o WHERE o.work_id=w.id AND o.root_id=%s)''',(row['id'],))
        remember(db,row)
        return
    from .interpretation_publish import projected_identities,caption_mention
    source=db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id']
    projected=projected_identities(row,graph,packet);hashes=k.dependencies(graph,packet)
    for entity in graph['entities']:
        ref=entity['id'];identity=projected.get(ref)
        if entity['kind'] not in ('problem','route','pitch') or not identity:continue
        fields={c['field'] for c in graph['claims'] if c['subjectId']==ref}
        if caption_mention(entity['kind'],fields,parented=bool(entity['parentId']),labelled=bool(entity['label']),
                drawn=any(ref in f['subjectIds'] for f in graph['features']),
                holds=any(e['parentId']==ref for e in graph['entities'])):continue
        targets=required_subject_targets(graph,packet,ref)
        if not targets:continue
        binding=db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s',(identity['key'],)).fetchone()
        subject=str(binding['source_subject_id']) if binding else entity.get('existingSourceSubjectId') or stable_id(source,'source-subject',identity['key'])
        # Prediction matches bind_subject's deterministic ID. No identity or
        # semantic fact is registered until the independent native publication.
        work_id=stable_id('climb-work-v1',source,subject)
        db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT(source_id,subject_id) DO NOTHING''',(work_id,source,row['version_id'],subject))
        # A climb superseded because its source no longer defined it (source_definition_retired, 2026-11-20) comes back
        # when the source defines it again, unchanged or through another root: the insert above keeps the superseded
        # row, and an origin's fingerprint changing is the only other wake. Other superseded rows (identity splits)
        # keep their owners' rules.
        db.execute('''UPDATE climb_work SET state='pending',blocker='[]',generation=generation+1,updated_at=now()
            WHERE id=%s AND state='superseded' AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) b
                WHERE b LIKE 'source_definition_retired%%')''',(work_id,))
        fingerprint=wire_digest({t:hashes[t] for t in closure(graph,packet,{'targets':sorted(targets)}) if t in hashes})
        previous=db.execute('SELECT * FROM climb_work_origins WHERE root_id=%s AND local_id=%s',(row['id'],ref)).fetchone()
        changed=db.execute('''INSERT INTO climb_work_origins(root_id,local_id,work_id,input_sha256) VALUES(%s,%s,%s,%s)
            ON CONFLICT(root_id,local_id) DO UPDATE SET work_id=excluded.work_id,input_sha256=excluded.input_sha256
            WHERE ROW(climb_work_origins.work_id,climb_work_origins.input_sha256)
                IS DISTINCT FROM ROW(excluded.work_id,excluded.input_sha256) RETURNING work_id''',
            (row['id'],ref,work_id,fingerprint)).fetchone()
        if previous and changed:
            db.execute("UPDATE climb_work SET generation=generation+1,state='pending',updated_at=now() WHERE id=%s",(work_id,))
            if str(previous['work_id'])!=work_id:
                db.execute('''UPDATE climb_work w SET state='superseded',blocker=%s WHERE id=%s
                    AND climb_id IS NULL AND NOT EXISTS(SELECT 1 FROM source_entity_bindings b WHERE b.source_subject_id=w.subject_id)
                    AND NOT EXISTS(SELECT 1 FROM climb_work_origins o WHERE o.work_id=w.id)''',
                    (Jsonb(['source_identity_revised:'+work_id]),previous['work_id']))
    remember(db,row)


def maintain(db):
    from .interpretation import graph_for
    roots=db.execute('''SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id LEFT JOIN climb_discovery_heads h ON h.root_id=i.id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1' AND s.reading_policy IS NULL
        AND i.revision_id IS NOT NULL AND i.state<>'excluded'
        AND (h.revision_id IS DISTINCT FROM i.revision_id OR h.policy IS DISTINCT FROM %s)
        ORDER BY EXISTS(SELECT 1 FROM climb_work_origins o JOIN climb_work w ON w.id=o.work_id
            JOIN interpretation_reconciliations r ON r.interpretation_id=o.root_id AND r.protocol=%s
            WHERE o.root_id=i.id AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))) DESC,
            i.ordinal LIMIT 4''',(POLICY,COMPARISON)).fetchall()
    for row in roots:register(db,row,graph_for(db,row),json.loads(blobs.read(row['evidence_blob'])))


def obligations(db,job,pending,needed):
    """Unpublished entries use their exact native targets, not approved facts."""
    from .interpretation import graph_for,check_status
    from .interpretation_publish import verification_closure
    rows=db.execute('''SELECT i.*,o.local_id FROM climb_work_origins o
        JOIN interpretation_units i ON i.id=o.root_id WHERE o.work_id=%s
        AND i.version_id=%s AND i.state<>'excluded'
        AND NOT EXISTS(SELECT 1 FROM interpretation_reconciliations r WHERE r.interpretation_id=i.id AND r.protocol=%s)
        LIMIT 257''',(job['id'],job['version_id'],COMPARISON)).fetchall()
    if len(rows)>256:raise ValueError('climb_origin_bound')
    for row in rows:
        graph=graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
        if not any(e['id']==row['local_id'] for e in graph['entities']):continue
        targets=closure(graph,packet,{'targets':sorted(required_subject_targets(graph,packet,row['local_id']))})
        hashes,checks=check_status(db,row,graph,packet)
        verified=verification_closure(graph,packet,lambda t:checks.get(t)=='accepted')
        proofs={r['target']:r for r in db.execute('''SELECT target,work_id,dependency_sha256 FROM interpretation_checks
            WHERE interpretation_id=%s AND target=ANY(%s) AND status='accepted' ''',(row['id'],sorted(targets)))
            if hashes.get(r['target'])==r['dependency_sha256']}
        subject=str(job['subject_id']);root=str(row['id']);missing=[]
        root_needs=needed.setdefault(subject,{}).setdefault(root,{})
        for t in sorted(targets&hashes.keys()):
            valid=checks.get(t)=='accepted' and (not t.startswith(('entity:','feature:')) or t in verified)
            root_needs[t]={'sha256':hashes[t],'verified':valid,
                'proof':{'workId':str(proofs[t]['work_id']),'dependencySha256':hashes[t]} if t in proofs else None}
            if not valid:missing.append(t)
        if missing:
            part=pending.setdefault(subject,{}).setdefault(root,{'revisionId':str(row['revision_id']),'targets':[]})
            part['targets']=sorted(set(part['targets'])|set(missing))
