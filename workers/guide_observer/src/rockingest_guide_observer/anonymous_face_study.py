"""Explicit single-subject, read-only native study; defaults to no spend."""
import argparse
import json
from pathlib import Path
from uuid import UUID
from .__main__ import Feed, FeedError, MAX_BODY
from .proposals import Broker
from . import anonymous_face as face, proposal_protocol as protocol, website_assessment as website


def request(feed,source,edition,inventory,subject):
    source,edition,inventory,subject=map(str,map(UUID,(source,edition,inventory,subject)))
    path=f'/editions/{source}/{edition}/sections/{inventory}/anonymous-face-study/{subject}'
    raw,_=feed.request(path,{},MAX_BODY)
    page=json.loads(raw); item=page['item']
    if ((item['sourceId'],item['editionId'],item['inventoryId'],item['sourceSubjectId'])!=(source,edition,inventory,subject)
            or item['field']!=face.FIELD or item['scopeSha256']!=page['snapshot'] or item['questionKey']!=page['snapshot']):
        raise FeedError(409,'anonymous_face_scope_changed')
    case={k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','place','number','name','slot','field')}
    case.update(page=None,panelId=None,kind='held',holdCode='physical_rock_unresolved',
                targetKey=item['key'],sourceLocation={'captureItemKey':item['key'],'accountingKey':page['snapshot']})
    refs=[{'itemKey':item['key'],'evidenceId':r['id'],'snapshot':page['snapshot'],'capability':r['capability']}
          for r in item['evidence']]
    protocol.request({'contract':protocol.CONTRACT,'case':case,'evidence':refs})
    reads=[]
    for r,spec in zip(refs,item['evidence'],strict=True):
        data,headers=feed.evidence(source,edition,inventory,r['itemKey'],r['evidenceId'],r['snapshot'],r['capability'])
        if (headers.get('X-Evidence-Edition-Sha256')!=item['editionSha256'] or
                headers.get('X-Evidence-Source-Sha256')!=spec['sha256'] or headers.get('X-Evidence-Role')!=spec['role'] or
                headers.get('X-Evidence-Representation')!=spec['kind']):
            raise FeedError(409,'anonymous_face_original_changed')
        reads.append({'evidenceId':r['evidenceId'],'kind':spec['kind'],'role':spec['role'],'sourceSha256':spec['sha256'],
                      'readSha256':headers['X-Evidence-Sha256']})
    manifest_spec=next(spec for spec in item['evidence'] if spec['kind']==website.MANIFEST)
    manifest,headers=feed.evidence(source,edition,inventory,item['key'],manifest_spec['id'],page['snapshot'],manifest_spec['capability'])
    if headers['X-Evidence-Sha256']!=next(r['readSha256'] for r in reads if r['evidenceId']==manifest_spec['id']):
        raise FeedError(409,'anonymous_face_scope_changed')
    manifest=json.loads(manifest)
    if (manifest.get('sourceProof',{}).get('targetSubjectId')!=subject or manifest['questionKey']!=page['snapshot'] or
            manifest['editionSha256']!=case['editionSha256']):
        raise FeedError(409,'anonymous_face_scope_changed')
    return case,refs,{'status':'signed_anonymous_face_plan_ready','dispatchStarted':False,'case':case,
                      'key':protocol.proposal_key(case,refs),'scopeSha256':page['snapshot'],
                      'evidence':reads,'sourceProof':manifest['sourceProof'],'automaticPublication':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('feed-origin','feed-token-file','source','edition','inventory','subject'):
        parser.add_argument('--'+name,required=True)
    operation=parser.add_mutually_exclusive_group()
    operation.add_argument('--dispatch',action='store_true')
    operation.add_argument('--recheck-attempt',help='Exact prior native attempt; read-only optical replay, never a native dispatch')
    parser.add_argument('--expected-key')
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file')
    parser.add_argument('--timeout',type=int,default=90)
    args=parser.parse_args()
    if not 10<=args.timeout<=900 or (args.dispatch or args.recheck_attempt) and not all((args.broker_origin,args.broker_token_file,args.expected_key)):
        parser.error('dispatch or retained replay requires explicit broker, token and previously witnessed exact key')
    try:
        feed=Feed(args.feed_origin,Path(args.feed_token_file),min(15,args.timeout))
        case,refs,plan=request(feed,args.source,args.edition,args.inventory,args.subject)
        print(json.dumps(plan,ensure_ascii=False),flush=True)
        if args.dispatch or args.recheck_attempt:
            if args.expected_key!=plan['key']:
                raise FeedError(409,'anonymous_face_witness_changed')
            broker=Broker(args.broker_origin,Path(args.broker_token_file),args.timeout)
            retained=str(UUID(args.recheck_attempt)) if args.recheck_attempt else None
            receipt=broker.propose(case,refs,recheck_of=retained) if retained else broker.propose(case,refs)
            output={'dispatchRequested':args.dispatch,'receipt':receipt}
            if retained:output['retainedOpticalReplayRequested']=True
            print(json.dumps(output,ensure_ascii=False),flush=True)
    except (FeedError,ValueError,KeyError,TypeError,OSError) as error:
        print(json.dumps({'status':'anonymous_face_study_refused',
                          'reason':error.reason if isinstance(error,FeedError) else type(error).__name__}),flush=True)
        return 2
    return 0


if __name__=='__main__':
    raise SystemExit(main())
