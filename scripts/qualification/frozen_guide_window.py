"""Bind a reviewed source-original roster to normal authenticated read API editions.

This is an admission preparation only. It never starts a native client,
changes a source, reads references or writes an existing configuration.
"""
from pathlib import Path
import argparse,json,os
from rockingest_guide_observer.__main__ import Feed
from rockingest_guide_observer import qualification_scope as scope, proposal_protocol as protocol


def plan(feed, reviewed):
    top={'contract','notBefore','expires','maxAttempts','maxCanaries','routes','originals','priorCallsSha256'}
    scope.require(isinstance(reviewed,dict) and set(reviewed)==top and reviewed['contract']=='rockingest.guide-frozen-roster.v1')
    entries=reviewed['originals'];scope.require(isinstance(entries,list) and len(entries)==3)
    requested={}
    for row in entries:
        scope.require(isinstance(row,dict) and set(row)=={'originalSha256','fields','routes'} and protocol.checksum(row['originalSha256']))
        scope.require(row['originalSha256'] not in requested);requested[row['originalSha256']]=row
    observed={};offset=0;snapshot=None;seen=set()
    for _ in range(16):
        page=feed.page('/editions',offset,snapshot,16)
        scope.require(not offset or page['snapshot']==snapshot);snapshot=page['snapshot']
        for row in page['items']:
            original=row.get('originalSha256')
            # A broad grant is not an adequate private qualification grant.
            scope.require(original in requested and original not in observed and row['state'] in ('ready','partial','awaiting_inventory'))
            identity=(row['sourceId'],row['editionId']);scope.require(identity not in seen);seen.add(identity)
            observed[original]={'sourceId':identity[0],'editionId':identity[1],'editionSha256':original,
                'fields':requested[original]['fields'],'routes':requested[original]['routes']}
        following=page['nextOffset']
        if following is None:break
        scope.require(type(following) is int and following>offset);offset=following
    else:raise ValueError('frozen_scope_pagination_bound')
    scope.require(set(observed)==set(requested),'frozen_scope_not_current_or_not_registered')
    result={k:reviewed[k] for k in ('notBefore','expires','maxAttempts','maxCanaries','routes','priorCallsSha256')}
    result.update(contract=scope.MULTI,scopes=[observed[x] for x in sorted(observed)])
    result['id']=protocol.digest(['frozen-three-original-roster-v1',result])
    return scope.validate(result)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feed-origin',required=True);parser.add_argument('--feed-token-file',required=True,type=Path)
    parser.add_argument('--reviewed',required=True,type=Path);parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    with args.reviewed.open('rb') as stream:raw=stream.read(65537)
    scope.require(len(raw)<=65536)
    window=plan(Feed(args.feed_origin,args.feed_token_file,35),json.loads(raw))
    payload=protocol.canonical(window)
    fd=os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o400)
    with os.fdopen(fd,'wb') as stream:stream.write(payload);stream.flush();os.fsync(stream.fileno())
    print(json.dumps({'contract':window['contract'],'windowSha256':protocol.digest(window),'scopes':len(window['scopes']),
        'approvedRoutes':len(window['routes']),'nativeCalls':0,'sourceWrites':0,'ownerPosts':0}))
if __name__=='__main__':main()
