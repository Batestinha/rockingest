"""Read-only first eligible comparative grade packet from normal signed coverage."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID
from .__main__ import Feed,FeedError
from .proposals import Broker
from . import grade_conflict as grade, proposal_protocol as protocol, website_assessment as website


def request(feed,source,edition,inventory):
    source,edition,inventory=map(str,map(UUID,(source,edition,inventory)))
    base=f'/editions/{source}/{edition}/sections/{inventory}/coverage'
    offset,snapshot=0,None
    items=[]
    for _ in range(40):
        result=feed.page(base,offset,snapshot,16)
        if ((result['sourceId'],result['editionId'],result['inventoryId'])!=(source,edition,inventory)
                or result['total']>400):
            raise FeedError(409,'grade_conflict_scope_changed')
        snapshot=result['snapshot']
        items.extend(result['items'])
        offset=result['nextOffset']
        if offset is None:
            break
    if offset is not None or len(items)!=result['total'] or len({i['key'] for i in items})!=len(items):
        raise FeedError(409,'grade_conflict_scope_incomplete')
    eligible=[i for i in items if i['kind']==website.KIND and i.get('field')==grade.FIELD and i.get('targeted') is True]
    if not eligible:
        raise FeedError(409,'grade_conflict_no_current_eligible_packet')
    if [i['key'] for i in eligible]!=sorted(i['key'] for i in eligible):
        raise FeedError(409,'grade_conflict_packet_order_changed')
    item=eligible[0]
    if ((item['sourceId'],item['editionId'],item['inventoryId'],item['editionSha256'],item['section'])!=
            (source,edition,inventory,result['originalSha256'],result['section'])):
        raise FeedError(409,'grade_conflict_scope_changed')
    case={k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','place','number','name','slot','field')}
    case.update(page=None,panelId=None,kind='held',holdCode='website_grade_conflict_review_pending',
                targetKey=protocol.digest([website.CONTRACT,source,edition,item['section'],item['key']]),
                sourceLocation={'captureItemKey':item['key'],'accountingKey':item['questionKey']})
    refs=[{'itemKey':item['key'],'evidenceId':r['id'],'snapshot':snapshot,'capability':r['capability']} for r in item['evidence']]
    protocol.request({'contract':protocol.CONTRACT,'case':case,'evidence':refs})
    reads=[]
    records=[]
    manifest=None
    for ref,spec in zip(refs,item['evidence'],strict=True):
        data,h=feed.evidence(source,edition,inventory,item['key'],ref['evidenceId'],snapshot,ref['capability'])
        if (h.get('X-Evidence-Edition-Sha256')!=item['editionSha256'] or h.get('X-Evidence-Source-Sha256')!=spec['sha256'] or
                h.get('X-Evidence-Role')!=spec['role'] or h.get('X-Evidence-Representation')!=spec['kind'] or
                h.get('X-Evidence-Sha256')!=sha256(data).hexdigest() or
                spec['id']!=protocol.digest([item['key'],{k:v for k,v in spec.items() if k not in ('id','capability')}])):
            raise FeedError(409,'grade_conflict_original_changed')
        reads.append({'evidenceId':ref['evidenceId'],'kind':spec['kind'],'role':spec['role'],'sourceSha256':spec['sha256'],
                      'readSha256':h['X-Evidence-Sha256']})
        record={'evidenceId':ref['evidenceId'],'itemKey':item['key'],'sourceSha256':spec['sha256'],'websiteRole':spec['role'],
                'representation':spec['kind'],'websitePage':None,'readSha256':reads[-1]['readSha256']}
        if spec['kind'] in (website.MANIFEST,website.TEXT):
            record.update(kind='websiteData',websiteData=json.loads(data))
        elif spec['kind']==website.IMAGE:
            record.update(kind='image')
            if spec['role']==grade.HIST_CROP:
                if data[:8]!=b'\x89PNG\r\n\x1a\n' or data[12:16]!=b'IHDR':
                    raise FeedError(409,'grade_conflict_crop_changed')
                record['readFrame']={'width':int.from_bytes(data[16:20],'big'),'height':int.from_bytes(data[20:24],'big')}
        else:
            raise FeedError(409,'grade_conflict_role_unavailable')
        records.append(record)
        if spec['kind']==website.MANIFEST:
            manifest=record['websiteData']
    bound=website.binding(case,records)
    if (not bound or bound!=manifest or manifest['sourceProof']['targetSubjectId']!=item['sourceSubjectId'] or
            manifest['sourceProof']['acceptedOwner']['recordId']!=item['climbId'] or
            any(manifest['sourceProof']['acceptedOwner'][k]!=item['ownerReceipt'][k] for k in ('revision','payloadSha256'))):
        raise FeedError(409,'grade_conflict_scope_changed')
    return case,refs,{'status':'signed_grade_conflict_plan_ready','dispatchStarted':False,'case':case,
                      'key':protocol.proposal_key(case,refs),'scopeSha256':item['questionKey'],'coverageSnapshot':snapshot,
                      'evidence':reads,'sourceProof':manifest['sourceProof'],'selectedSubjectId':item['sourceSubjectId'],
                      'selectedItemKey':item['key'],'eligiblePackets':len(eligible),
                      'eligiblePacketKeys':[i['key'] for i in eligible],'automaticPublication':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('feed-origin','feed-token-file','source','edition','inventory'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--dispatch',action='store_true')
    parser.add_argument('--expected-plan-sha')
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file')
    parser.add_argument('--timeout',type=int,default=90)
    args=parser.parse_args()
    if not 10<=args.timeout<=900 or args.dispatch and not all((args.broker_origin,args.broker_token_file,args.expected_plan_sha)):
        parser.error('dispatch requires explicit broker, token and witnessed exact plan digest')
    try:
        feed=Feed(args.feed_origin,Path(args.feed_token_file),min(15,args.timeout))
        case,refs,plan=request(feed,args.source,args.edition,args.inventory)
        print(json.dumps(plan,ensure_ascii=False),flush=True)
        if args.dispatch:
            if args.expected_plan_sha!=protocol.digest(plan):
                raise FeedError(409,'grade_conflict_witness_changed')
            broker=Broker(args.broker_origin,Path(args.broker_token_file),args.timeout)
            receipt=broker.propose(case,refs)
            if receipt.get('key')!=plan['key'] or receipt.get('markedOffer'):
                raise FeedError(409,'grade_conflict_native_receipt_invalid')
            print(json.dumps({'dispatchRequested':True,'receipt':receipt},ensure_ascii=False),flush=True)
    except (FeedError,ValueError,KeyError,TypeError,OSError) as error:
        print(json.dumps({'status':'grade_conflict_study_refused',
                          'reason':error.reason if isinstance(error,FeedError) else type(error).__name__}),flush=True)
        return 2
    return 0


if __name__=='__main__':
    raise SystemExit(main())
