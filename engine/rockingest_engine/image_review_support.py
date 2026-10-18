"""Recover native image review where an old call never received its original."""
import json

from . import blobs,image_sources
from .db import audit,canonical

POLICY='native-original-image-review-proof-v1'


def refresh(db,version_id):
    from . import interpretation as engine
    from .interpretation_publish import reconcile
    rows=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND i.revision_id IS NOT NULL AND i.state<>'excluded'
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
            AND a.action='interpretation.original_image_review_checked'
            AND a.details->>'policy'=%s AND a.details->>'revisionId'=i.revision_id::text
            AND a.details->>'evidenceBlob'=i.evidence_blob)
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i SKIP LOCKED''',(version_id,POLICY)).fetchall()
    for row in rows:
        packet=json.loads(blobs.read(row['evidence_blob']));graph=engine.graph_for(db,row)
        deps=engine.k.dependencies(graph,packet)
        checks=db.execute('''SELECT c.target,c.dependency_sha256,c.status,
            u.input->>'evidenceBlob' AS work_evidence_blob FROM interpretation_checks c
            LEFT JOIN units u ON u.id=c.work_id WHERE c.interpretation_id=%s''',(row['id'],)).fetchall()
        matched=[c for c in checks if deps.get(c['target'])==c['dependency_sha256']]
        missing=image_sources.unseen(graph,packet,matched)
        if missing:
            packet=engine.handoff_context(db,row,packet,identity_scope=sorted(missing))
            db.execute('''UPDATE interpretation_units SET evidence_blob=%s,completed_at=NULL,
                state=CASE WHEN state='complete' THEN 'verifying' ELSE state END WHERE id=%s''',
                (blobs.put(canonical(packet)),row['id']))
            reconcile(db,row,force=True)
            pending=db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL LIMIT 1",
                               (str(row['id']),)).fetchone()
            if not pending:engine.next_review(db,row,packet,graph,cycle=POLICY)
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        audit(db,None,'interpretation.original_image_review_checked',row['id'],{
            'policy':POLICY,'revisionId':str(row['revision_id']),
            'evidenceBlob':blobs.put(canonical(packet)),'targets':sorted(missing),
            'candidateChanged':False,'nativeChecksAuthored':False,'humanApprovalCreated':False})
    return len(rows)
