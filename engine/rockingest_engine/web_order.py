"""Agent-verified order repairs that preserve rendered pages and fact evidence."""
import json

from psycopg.types.json import Jsonb

from . import blobs
from .db import add_unit, audit, canonical, digest


def page_order(document, original, revised, pages):
    before={g['key']:g for g in original['groups']}
    if before!={g['key']:g for g in revised['groups']}:
        raise ValueError('guidebook_order_changes_meaning')
    if len(original['groups'])!=len(document['outline']):
        raise ValueError('guidebook_order_outline_binding')
    sections={g['key']:section for g,section in zip(original['groups'],document['outline'])}
    outline=[sections[g['key']] for g in revised['groups']]
    blocks=list(dict.fromkeys(b for section in outline for b in section['blocks']))
    ranks={key:index for index,key in enumerate(blocks)}
    def content(page):
        return list(dict.fromkeys(b['id'] for b in page['web_evidence']['sourceBlocks']))
    for page in pages:
        if set(content(page))!=set(page['source_blocks']):raise ValueError('guidebook_order_page_binding')
    ordered=sorted(pages,key=lambda p:(min(ranks[b] for b in content(p)),p['ordinal']))
    actual=list(dict.fromkeys(b for page in ordered for b in content(page)))
    nonvisual=set(document['coverage'].get('nonVisualBlocks',[]))
    if actual!=[b for b in blocks if b not in nonvisual]:
        raise ValueError('guidebook_order_requires_repagination')
    return outline,ordered,blocks


def pending(db,version_id):
    from .web_documents import OUTLINE_RECIPE
    return any('expectedBlocks' in d['coverage'] and d['coverage'].get('orderingRecipe')!=OUTLINE_RECIPE
               for d in selected_documents(db,version_id))


def selected_documents(db,version_id):
    from .web_languages import inventory
    captures,excluded=inventory(db,version_id)
    languages={c['language'] for c in captures if str(c['id']) not in excluded}
    return [d for d in db.execute('SELECT * FROM review_documents WHERE version_id=%s AND complete ORDER BY language',(version_id,)).fetchall()
            if not excluded or d['language'] in languages]


def ensure(db,version_id):
    """Called under source arbitration; only independent acceptance applies order."""
    from .web_documents import OUTLINE_RECIPE, order_outline, upgrade
    def reconstruct(code,document):
        # A new current version reuses retained captures and assets through the
        # normal native planning pipeline. Historical facts, decisions, pages
        # and completed receipts remain bound to the old version unchanged.
        source_id=db.execute('SELECT source_id FROM versions WHERE id=%s',(version_id,)).fetchone()['source_id']
        upgrade(db,source_id,rebuild_version=version_id,reason={
            'code':code,'documentId':str(document['id']),'orderingRecipe':OUTLINE_RECIPE})
        return False
    documents=selected_documents(db,version_id)
    ready=True
    for document in documents:
        if 'expectedBlocks' not in document['coverage'] or document['coverage'].get('orderingRecipe')==OUTLINE_RECIPE:continue
        work=db.execute('''SELECT * FROM units WHERE version_id=%s AND input->>'documentId'=%s
            AND input->>'orderingRepair'=%s AND input->>'priorRevision'=%s
            ORDER BY ordinal DESC LIMIT 1''',(version_id,str(document['id']),OUTLINE_RECIPE,document['revision'])).fetchone()
        if work:
            if work['kind']!='verify_web_outline' or not (work['receipt'] or {}).get('assessment',{}).get('accepted'):
                ready=False;continue
            data=work['input'];original=json.loads(blobs.read(data['orderingBeforePlanBlob']))
            revised=json.loads(blobs.read(data['planBlob']))
            pages=db.execute('''SELECT r.*,p.web_evidence FROM review_document_pages r JOIN pages p ON p.id=r.page_id
                WHERE r.document_id=%s ORDER BY r.ordinal''',(document['id'],)).fetchall()
            try:outline,ordered,blocks=page_order(document,original,revised,pages)
            except (ValueError,KeyError) as error:return reconstruct(str(error),document)
            revision=digest({'priorRevision':document['revision'],'outline':outline,
                             'pages':[str(p['page_id']) for p in ordered],'orderingRecipe':OUTLINE_RECIPE})
            db.execute('UPDATE review_document_pages SET ordinal=-ordinal WHERE document_id=%s',(document['id'],))
            for number,page in enumerate(ordered,1):
                db.execute('UPDATE review_document_pages SET ordinal=%s,section=%s WHERE page_id=%s',
                           (number,Jsonb({**page['section'],'order':[number],'orderingRecipe':OUTLINE_RECIPE}),page['page_id']))
            coverage={**document['coverage'],'expectedBlocks':blocks,'orderingRecipe':OUTLINE_RECIPE,
                      'orderingVerifiedBy':str(work['id']),'orderingBeforeBlob':data['orderingBeforeBlob']}
            db.execute('UPDATE review_documents SET revision=%s,outline=%s,coverage=%s WHERE id=%s',
                       (revision,Jsonb(outline),Jsonb(coverage),document['id']))
            audit(db,None,'guidebook.order_repaired',document['id'],{'recipe':OUTLINE_RECIPE,
                'priorRevision':document['revision'],'revision':revision,'verificationUnit':str(work['id']),
                'beforeBlob':data['orderingBeforeBlob'],'planBlob':data['planBlob'],'pages':len(ordered),
                'renderedBytesChanged':False,'factPayloadsChanged':False})
            continue
        accepted=db.execute('''SELECT * FROM units WHERE version_id=%s AND kind='verify_web_outline'
            AND input->>'language'=%s AND receipt->'assessment'->>'accepted'='true'
            ORDER BY ordinal DESC LIMIT 1''',(version_id,document['language'])).fetchone()
        if not accepted:return reconstruct('guidebook_order_original_verification_missing',document)
        original=json.loads(blobs.read(accepted['input']['planBlob']))
        revised,issues=order_outline(original,accepted['input']['groups'])
        if issues:return reconstruct('guidebook_order_original_invalid',document)
        if revised==original:
            db.execute('UPDATE review_documents SET coverage=%s WHERE id=%s',
                       (Jsonb({**document['coverage'],'orderingRecipe':OUTLINE_RECIPE}),document['id']))
            audit(db,None,'guidebook.order_checked',document['id'],{'recipe':OUTLINE_RECIPE,
                'revision':document['revision'],'originalVerification':str(accepted['id']),'orderUnchanged':True})
            continue
        pages=db.execute('''SELECT r.*,p.web_evidence FROM review_document_pages r JOIN pages p ON p.id=r.page_id
            WHERE r.document_id=%s ORDER BY r.ordinal''',(document['id'],)).fetchall()
        try:page_order(document,original,revised,pages)
        except (ValueError,KeyError) as error:return reconstruct(str(error),document)
        before=blobs.put(canonical({'documentId':str(document['id']),'revision':document['revision'],
            'outline':document['outline'],'coverage':document['coverage'],
            'pages':[{'pageId':str(p['page_id']),'ordinal':p['ordinal'],'section':p['section'],
                      'sourceBlocks':p['source_blocks']} for p in pages]}))
        verifier=add_unit(db,version_id,'verify_web_outline',f'order:{document["id"]}:{OUTLINE_RECIPE}:{document["revision"]}',
            {'language':document['language'],'groups':accepted['input']['groups'],
             'planBlob':blobs.put(canonical(revised)),'orderingRepair':OUTLINE_RECIPE,
             'documentId':str(document['id']),'priorRevision':document['revision'],
             'orderingBeforePlanBlob':accepted['input']['planBlob'],'orderingBeforeBlob':before})
        audit(db,None,'guidebook.order_recheck',document['id'],{'recipe':OUTLINE_RECIPE,
            'priorRevision':document['revision'],'verificationUnit':verifier,'beforeBlob':before,
            'summary':'Rechecking introductory illustrations alongside their source explanations and captions.'})
        ready=False
    return ready


def maintain(db):
    from .web_documents import OUTLINE_RECIPE
    from .db import schedule_next
    versions=db.execute('''SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND EXISTS(SELECT 1 FROM review_documents d
            WHERE d.version_id=v.id AND d.complete AND d.coverage ? 'expectedBlocks'
            AND d.coverage->>'orderingRecipe' IS DISTINCT FROM %s)
        ORDER BY v.id LIMIT 2 FOR NO KEY UPDATE OF v SKIP LOCKED''',(OUTLINE_RECIPE,)).fetchall()
    for version in versions:schedule_next(db,version['id'])
