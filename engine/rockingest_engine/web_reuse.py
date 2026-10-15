"""Reuse immutable capture bytes and real native drafts during reconstruction.

Draft reuse never manufactures acceptance: each remapped draft goes through a
new independent native review before it can construct the current guidebook.
"""
import json

from . import blobs
from .db import canonical


def saved_asset(db,version_id,asset):
    # Fresh monitored captures must still fetch their images. Only deliberate
    # reconstruction of retained HTML can reuse a prior snapshot's image bytes.
    if not asset.get('referrer') or not asset.get('url'):return None
    return db.execute('''WITH snapshots AS MATERIALIZED (
        SELECT old.version_id,v.number FROM captured_documents current
        JOIN units origin ON origin.id=(SELECT unit_id FROM pages WHERE id=current.id)
        JOIN versions current_v ON current_v.id=current.version_id
        JOIN captured_documents old ON old.inventory_blob=current.inventory_blob
        JOIN versions v ON v.id=old.version_id AND v.source_id=current_v.source_id AND v.number<current_v.number
        WHERE current.version_id=%s AND current.metadata->>'url'=%s
            AND origin.input ? 'reuseBlob')
        SELECT p.* FROM snapshots s JOIN units u ON u.version_id=s.version_id
        JOIN pages p ON p.unit_id=u.id WHERE u.kind='asset' AND u.input_key=%s AND p.image_blob IS NOT NULL
        ORDER BY s.number DESC LIMIT 1''',(version_id,asset.get('referrer'),asset['url'])).fetchone()


def plan_draft(db,captured):
    from .web_documents import PLANNING_EVIDENCE, validate_plan
    prior=db.execute('''SELECT u.id,u.input,c.id capture_id FROM captured_documents c
        JOIN versions old ON old.id=c.version_id
        JOIN versions current ON current.id=%s AND current.source_id=old.source_id AND old.number<current.number
        JOIN units u ON u.version_id=old.id AND u.input->>'captureId'=c.id::text
        WHERE c.inventory_blob=%s AND c.metadata->>'url'=%s AND u.kind='verify_web_plan'
        AND u.receipt->'assessment'->>'accepted'='true'
        AND u.receipt->>'evidenceRecipe'=%s
        ORDER BY old.number DESC,u.ordinal DESC LIMIT 1''',
        (captured['version_id'],captured['inventory_blob'],captured['metadata']['url'],PLANNING_EVIDENCE)).fetchone()
    if not prior:return None
    plan=json.loads(blobs.read(prior['input']['planBlob']))
    if validate_plan(plan,json.loads(blobs.read(captured['inventory_blob']))):return None
    return {'planBlob':prior['input']['planBlob'],'reusedDraftFromUnit':str(prior['id']),
            'reusedDraftInventory':captured['inventory_blob'],'reusedDraftCapture':str(prior['capture_id'])}


def outline_draft(db,version_id,language,groups):
    from .web_documents import order_outline
    prior=db.execute('''SELECT u.* FROM units u JOIN versions old ON old.id=u.version_id
        JOIN versions current ON current.id=%s AND current.source_id=old.source_id AND old.number<current.number
        WHERE u.kind='verify_web_outline' AND u.input->>'language'=%s
        AND u.receipt->'assessment'->>'accepted'='true' ORDER BY old.number DESC,u.ordinal DESC LIMIT 1''',
        (version_id,language)).fetchone()
    if not prior:return None
    captures={str(c['id']):c for c in db.execute('SELECT id,inventory_blob FROM captured_documents WHERE version_id=%s',
                                               (version_id,)).fetchall()}
    by_content={}
    for group in groups:
        capture_id=group['key'].rsplit(':',1)[0]
        by_content[(group['url'],captures[capture_id]['inventory_blob'],tuple(b['key'] for b in group['blocks']))]=group['key']
    plans=db.execute('''SELECT c.id,c.inventory_blob,c.metadata,u.input FROM captured_documents c JOIN units u
        ON u.version_id=c.version_id AND u.input->>'captureId'=c.id::text
        WHERE c.version_id=%s AND c.language=%s AND u.kind='verify_web_plan'
        AND u.receipt->'assessment'->>'accepted'='true' ORDER BY u.ordinal''',(prior['version_id'],language)).fetchall()
    native={}
    for row in plans:native[str(row['id'])]=row
    mapped={}
    for capture_id,row in native.items():
        for index,group in enumerate(json.loads(blobs.read(row['input']['planBlob']))['groups']):
            key=by_content.get((row['metadata']['url'],row['inventory_blob'],tuple(group['blocks'])))
            if key:mapped[f'{capture_id}:{index}']=key
    old=json.loads(blobs.read(prior['input']['planBlob']))
    retained=[{**g,'key':mapped[g['key']]} for g in old['groups'] if g['key'] in mapped]
    if not retained:return None
    used={g['key'] for g in retained}
    plan={'groups':[*retained,*[{k:g[k] for k in ('key','role','path')} for g in groups if g['key'] not in used]]}
    ordered,issues=order_outline(plan,groups)
    if issues:return None
    return {'planBlob':blobs.put(canonical(ordered)),'reusedDraftFromUnit':str(prior['id']),
            'reusedDraftBindingsBlob':blobs.put(canonical(mapped)),
            'reusedDraftGroups':len(retained),'newDraftGroups':len(groups)-len(retained)}
