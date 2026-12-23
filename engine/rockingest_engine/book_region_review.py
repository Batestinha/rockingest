"""Two ordinary native calls adjudicate one reviewed publication's regional evidence."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from uuid import UUID

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from .db import add_unit, audit, connect
from .fact_revisions import wire_digest

READ = 'review_book_region'
VERIFY = 'verify_book_region'
REQUESTED = 'sources.book_region_review_requested'
VERIFIED = 'sources.book_region_review_verified'
POLICY = 'reviewed-book-region-v1'
STAGES = (READ, VERIFY)
REGION_KINDS = ('mountain_range', 'coast', 'valley', 'island', 'park', 'other')
ROLES = frozenset(('publication', 'contents', 'region_statement'))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def uuid_text(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def hex_sha(value):
    return isinstance(value, str) and bool(re.fullmatch('[a-f0-9]{64}', value))


def words(value):
    return ' '.join(value.casefold().split())


def shape(scope):
    require(set(scope) == {'guideId','parts','references','previous','proposal'}
            and uuid_text(scope['guideId']), 'book_region_scope_shape')
    parts, refs = scope['parts'], scope['references']
    require(isinstance(parts,list) and 2 <= len(parts) <= 16
            and isinstance(refs,list) and len(refs) == len(ROLES), 'book_region_scope_bound')
    require(all(set(p) == {'sourceId','sourceDocumentId','sourceSha256'}
                and uuid_text(p['sourceId']) and uuid_text(p['sourceDocumentId'])
                and hex_sha(p['sourceSha256']) for p in parts), 'book_region_part_shape')
    require(len({p['sourceId'] for p in parts}) == len(parts)
            and len({p['sourceDocumentId'] for p in parts}) == len(parts), 'book_region_duplicate_part')
    require(all(set(p) == {'sourceDocumentId','pageId','pageNumber','imageBlob','textSha256','role'}
                and uuid_text(p['sourceDocumentId']) and uuid_text(p['pageId'])
                and type(p['pageNumber']) is int and p['pageNumber'] > 0 and hex_sha(p['imageBlob'])
                and hex_sha(p['textSha256'])
                and isinstance(p['role'],str) for p in refs)
            and {p['role'] for p in refs} == ROLES and len({p['pageId'] for p in refs}) == len(refs),
            'book_region_original_shape')
    previous, proposal = scope['previous'], scope['proposal']
    require(set(previous)=={'workId','name','kind','evidence'} and uuid_text(previous['workId'])
            and all(isinstance(previous[key],str) for key in ('name','kind','evidence'))
            and previous['kind']=='municipality', 'book_region_expected_municipality')
    require(set(proposal)=={'name','kind','quote','pageId'} and proposal['kind'] in REGION_KINDS
            and isinstance(proposal['name'],str) and 1 <= len(words(proposal['name'])) <= 120
            and words(previous['name']) != words(proposal['name'])
            and isinstance(proposal['quote'],str) and 1 <= len(proposal['quote']) <= 450
            and words(proposal['name']) in words(proposal['quote'])
            and any(r['role']=='region_statement' and r['pageId']==proposal['pageId'] for r in refs),
            'book_region_explicit_original_name_required')
    require(len(json.dumps(scope,ensure_ascii=False))<=12000,'book_region_scope_bound')


def snapshot(db, scope, *, lock=False):
    shape(scope)
    guide = scope['guideId']
    if lock:
        if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) acquired",
                          (POLICY+':'+guide,)).fetchone()['acquired']:
            raise LockNotAvailable('book_region_review_busy')
        require(db.execute("SELECT id FROM source_guides WHERE id=%s FOR UPDATE NOWAIT",(guide,)).fetchone(),
                'book_region_guide_changed')
    rows = db.execute('''SELECT s.id source_id,v.id version_id,v.sha256,v.capture_closed,s.retired_at,
            s.fact_visibility,p.edition,r.work_id,r.name,r.kind,r.evidence,r.stated
        FROM source_guide_parts p JOIN sources s ON s.id=p.source_id
        JOIN versions v ON v.source_id=s.id AND v.current
        LEFT JOIN source_regions r ON r.source_id=s.id
        WHERE p.guide_id=%s AND p.edition='current' ORDER BY s.id
        LIMIT 17'''+(' FOR NO KEY UPDATE OF v,s,p NOWAIT' if lock else ''),(guide,)).fetchall()
    declared = db.execute('''SELECT source_id FROM source_guide_parts
        WHERE guide_id=%s AND edition='current' ORDER BY source_id LIMIT 17''',(guide,)).fetchall()
    require([r['source_id'] for r in declared] == [r['source_id'] for r in rows],
            'book_region_declared_current_part_has_no_capture')
    require(all(row['capture_closed'] and not row['retired_at'] and row['stated'] for row in rows),
            'book_region_current_part_unavailable')
    actual=[{'sourceId':str(row['source_id']),'sourceDocumentId':str(row['version_id']),
             'sourceSha256':row['sha256']} for row in rows]
    require(actual==sorted(scope['parts'],key=lambda p:p['sourceId']), 'book_region_current_parts_changed')
    require(len({row['fact_visibility'] for row in rows})==1, 'book_region_part_permissions_differ')
    if lock:
        decisions=db.execute('''SELECT source_id,work_id,name,kind,evidence,stated FROM source_regions
            WHERE source_id=ANY(%s::uuid[]) ORDER BY source_id FOR SHARE NOWAIT''',
            ([p['sourceId'] for p in actual],)).fetchall()
    else:
        decisions=rows
    require(len(decisions)==len(actual), 'book_region_original_decision_changed')
    versions={p['sourceDocumentId'] for p in actual}
    for row in decisions:
        require(row['stated'], 'book_region_original_decision_changed')
        previous={'workId':str(row['work_id']),'name':row['name'],'kind':row['kind'],'evidence':row['evidence']}
        require(previous==scope['previous'],'book_region_original_decision_changed')
    refs={p['pageId']:p for p in scope['references']}
    pages=db.execute('''SELECT id,version_id,number,image_blob,text FROM pages
        WHERE id=ANY(%s::uuid[]) AND container_page_id IS NULL ORDER BY id'''
        +(' FOR SHARE NOWAIT' if lock else ''),(sorted(refs),)).fetchall()
    require(len(pages)==len(refs),'book_region_original_changed')
    for row in pages:
        ref=refs[str(row['id'])]
        require(str(row['version_id']) in versions and
                (str(row['version_id']),row['number'],row['image_blob'])==
                (ref['sourceDocumentId'],ref['pageNumber'],ref['imageBlob']), 'book_region_original_changed')
        require(hashlib.sha256((row['text'] or '').encode()).hexdigest()==ref['textSha256'],
                'book_region_statement_text_changed')
    return {'parts':actual,'visibility':[row['fact_visibility'] for row in rows],
            'texts':{str(row['id']):hashlib.sha256((row['text'] or '').encode()).hexdigest() for row in pages}}


def plan(db, scope, by, request, *, expected=None):
    for item in (by,request):
        require(isinstance(item,str) and re.fullmatch(r'[A-Za-z0-9._:@-]{1,120}',item),
                'book_region_operator_reference_required')
    require(not db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'],
            'book_region_service_paused')
    facts=snapshot(db,scope,lock=expected is not None)
    data={'policy':POLICY,'scope':scope,'basis':facts,'by':by,'requestId':request}
    plan_hash=wire_digest(data)
    require(expected is None or expected==plan_hash,'book_region_preview_changed')
    data['planHash']=plan_hash
    existing=db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        ORDER BY created_at DESC,id DESC LIMIT 1''',(scope['guideId'],REQUESTED)).fetchone()
    if existing:
        require(existing['details']['planHash']==plan_hash, 'book_region_already_requested')
        return {'planHash':plan_hash,'guideId':scope['guideId'],'readUnitId':existing['details']['readUnitId'],
                'applied':False,'alreadyRequested':True}
    if expected is None:
        return {'planHash':plan_hash,'guideId':scope['guideId'],'scope':scope,'applied':False}
    anchor=next(p['sourceDocumentId'] for p in scope['references'] if p['role']=='region_statement')
    unit_id=add_unit(db,anchor,'map_calibration',POLICY+':read:'+plan_hash,{'stage':READ,'review':data})
    audit(db,None,REQUESTED,scope['guideId'],{**data,'readUnitId':str(unit_id)})
    return {'planHash':plan_hash,'guideId':scope['guideId'],'readUnitId':str(unit_id),'applied':True}


OUTPUT={'type':'object','additionalProperties':False,'required':['supported','name','kind','pageId','quote','reason'],
        'properties':{'supported':{'type':'boolean'},'name':{'type':'string','maxLength':120},
                      'kind':{'type':'string','enum':list(REGION_KINDS)+['municipality']},
                      'pageId':{'type':'string','maxLength':36},'quote':{'type':'string','maxLength':450},
                      'reason':{'type':'string','minLength':1,'maxLength':1000}}}


def agreed(review, answer):
    import jsonschema
    jsonschema.validate(answer,OUTPUT)
    p=review['scope']['proposal']
    return answer['supported'] is True and all(answer[k]==p[k] for k in ('name','kind','pageId','quote'))


def perform(unit, settings):
    """The independent verifier receives the same originals and may reject the reader."""
    from . import blobs, provider
    data=unit['input']
    review=data['review']
    try:
        with connect() as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            require(snapshot(db,review['scope'])==review['basis'],'book_region_review_basis_changed')
    except ValueError:
        return {'stale':True}
    scope=review['scope']
    originals=sorted(scope['references'],key=lambda r:r['role'])
    for original in originals:
        blob=original['imageBlob']
        try:
            with blobs.path(blob).open('rb') as file:
                data_bytes=file.read(3_000_001)
        except FileNotFoundError:
            return {'stale':True}
        if not 0<len(data_bytes)<=3_000_000 or hashlib.sha256(data_bytes).hexdigest()!=blob:
            return {'stale':True}
    prompt=('Check the operator candidate only against the supplied originals: publication identity, contents, '
            'and the named region statement. The part IDs identify the exact declared current publication roster. '
            'Determine whether the supplied author evidence states this exact named climbing region over '
            'the publication’s areas, including the chapters covered by the roster. '
            'Do not use municipal boundaries, road destinations, map area labels, filenames or known geography '
            'as a substitute. If any relationship or classification is ambiguous, set supported false. '
            'The transcribed quote is a claim to check against the visual original; OCR can interleave columns. '
            'Echo precisely the proposed name, kind, pageId and quote only if each is supported.')
    if data['stage']==VERIFY:
        prompt='Independently verify the prior reader; agreement with it is not evidence. '+prompt
    payload={'candidate':scope,'imagesInOrder':[{k:v for k,v in r.items() if k!='imageBlob'} for r in originals]}
    if data['stage']==VERIFY:
        payload['priorReader']=data['answer']
    result=provider.invoke('topo_extraction',prompt+'\n'+json.dumps(payload,ensure_ascii=False),OUTPUT,
                           str(unit['id']),unit['attempt'],settings,image_blobs=[r['imageBlob'] for r in originals],
                           quality_first=True)
    return {'answer':result['output'],'provider':result['provider']}


def complete(db, unit, result):
    existing=db.execute('SELECT receipt FROM units WHERE id=%s FOR UPDATE',(unit['id'],)).fetchone()
    if existing['receipt'] is not None:
        return existing['receipt']
    data=unit['input']
    review=data['review']
    scope=review['scope']
    receipt={'planHash':review['planHash'],'accepted':False}
    if not result.get('stale'):
        try:
            require(snapshot(db,scope,lock=True)==review['basis'],'book_region_review_basis_changed')
            opened=db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
                ORDER BY created_at DESC,id DESC LIMIT 1''',(scope['guideId'],REQUESTED)).fetchone()
            require(opened and opened['details']=={**review,'readUnitId':(
                str(unit['id']) if data['stage']==READ else data['readUnitId'])},'book_region_request_changed')
        except ValueError:
            result={'stale':True}
    if result.get('stale'):
        receipt['outcome']='evidence_changed'
    elif not agreed(review,result['answer']):
        receipt.update(outcome='not_substantiated',answer=result['answer'],provider=result['provider'])
    elif data['stage']==READ:
        successor=add_unit(db,unit['version_id'],'map_calibration',POLICY+':verify:'+review['planHash'],
                           {'stage':VERIFY,'review':review,'readUnitId':str(unit['id']),'answer':result['answer']})
        receipt.update(outcome='verify_pending',verifyUnitId=str(successor),answer=result['answer'],provider=result['provider'])
    else:
        parent=db.execute('SELECT input,receipt FROM units WHERE id=%s',(data['readUnitId'],)).fetchone()
        require(parent and parent['input']=={'stage':READ,'review':review}
                and parent['receipt']['verifyUnitId']==str(unit['id']) and parent['receipt']['answer']==data['answer']
                and agreed(review,data['answer']), 'book_region_independent_reader_required')
        receipt.update(accepted=True,outcome='verified',answer=result['answer'],provider=result['provider'])
        for part in scope['parts']:
            audit(db,None,VERIFIED,part['sourceDocumentId'],{
                'guideId':scope['guideId'],'sourceId':part['sourceId'],'sourceSha256':part['sourceSha256'],
                'previous':scope['previous'],'proposal':scope['proposal'],'references':scope['references'],
                'basis':review['basis'],
                'planHash':review['planHash'],'readUnitId':data['readUnitId'],'verifyUnitId':str(unit['id']),
                'by':review['by'],'requestId':review['requestId']})
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s',(Jsonb(receipt),unit['id']))
    return receipt


def correction(db, version):
    """An immutable exact-edition override. An unreviewed guide keeps stock governance."""
    row=db.execute('''SELECT a.details FROM audit a WHERE a.resource_id=%s AND a.action=%s
        ORDER BY a.created_at DESC,a.id DESC LIMIT 1''',(version['id'],VERIFIED)).fetchone()
    if not row:
        return None
    proof=row['details']
    if (str(version['source_id']),version['sha256'])!=(proof['sourceId'],proof['sourceSha256']):
        return {'held':True}
    prior=db.execute('SELECT work_id,name,kind,evidence FROM source_regions WHERE source_id=%s',
                     (version['source_id'],)).fetchone()
    if not prior or {'workId':str(prior['work_id']),'name':prior['name'],'kind':prior['kind'],
                     'evidence':prior['evidence']}!=proof['previous']:
        return {'held':True}
    refs={r['pageId']:r for r in proof['references']}
    pages=db.execute('''SELECT p.id,p.version_id,p.number,p.image_blob,p.text,v.sha256,s.fact_visibility,
            s.retired_at,part.guide_id,part.edition FROM pages p JOIN versions v ON v.id=p.version_id AND v.current AND v.capture_closed
        JOIN sources s ON s.id=v.source_id LEFT JOIN source_guide_parts part ON part.source_id=s.id
        WHERE p.id=ANY(%s::uuid[])''',(sorted(refs),)).fetchall()
    sources={part['sourceDocumentId']:part for part in proof['basis']['parts']}
    for page in pages:
        reference=refs[str(page['id'])]
        if ((str(page['version_id']),page['number'],page['image_blob'])!=
                (reference['sourceDocumentId'],reference['pageNumber'],reference['imageBlob'])
                or str(page['guide_id'])!=proof['guideId'] or page['edition']!='current' or page['retired_at']
                or page['fact_visibility'] not in proof['basis']['visibility']
                or page['sha256']!=sources[reference['sourceDocumentId']]['sourceSha256']
                or hashlib.sha256((page['text'] or '').encode()).hexdigest()!=proof['basis']['texts'][str(page['id'])]):
            return {'held':True}
    if len(pages)!=len(refs):
        return {'held':True}
    recipient=db.execute('''SELECT p.guide_id,p.edition,s.retired_at,s.fact_visibility FROM sources s
        JOIN source_guide_parts p ON p.source_id=s.id JOIN versions v ON v.source_id=s.id
        WHERE v.id=%s AND v.current AND v.capture_closed''',(version['id'],)).fetchone()
    if (not recipient or str(recipient['guide_id'])!=proof['guideId'] or recipient['edition']!='current'
            or recipient['retired_at'] or recipient['fact_visibility'] not in proof['basis']['visibility']):
        return {'held':True}
    p=proof['proposal']
    return {'name':p['name'],'kind':p['kind'],'stated':True,'evidence':p['quote'],
            'reviewedRegionProof':proof['planHash']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scope',type=Path)
    parser.add_argument('--by',required=True)
    parser.add_argument('--request',required=True)
    parser.add_argument('--apply',metavar='PLAN_HASH')
    args=parser.parse_args()
    with args.scope.open('rb') as scoped:
        raw=scoped.read(16001)
    require(len(raw)<=16000,'book_region_scope_bound')
    with connect() as db:
        if args.apply is None:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        result=plan(db,json.loads(raw),args.by,args.request,expected=args.apply)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    main()
