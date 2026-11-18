"""Check whether every entry and its public context can close at one owner snapshot."""
from collections import defaultdict

from . import climb_assembly, source_observations
from .db import digest
from .source_supervision import guide_ledger


def report(db, version, sector):
    edition=source_observations.edition(db,version)
    first=guide_ledger(db,edition['source_id'],version,sector,limit=100)
    inventory=next(s for s in first['sectors'] if s['id']==str(sector))
    exceptions=defaultdict(list)
    if first['unresolvedReadings']:
        exceptions['unresolvedInventoryReadings'].append(first['unresolvedReadings'])
    entries=list(first['entries'])
    for offset in range(100,inventory['entries'],100):
        entries.extend(guide_ledger(db,edition['source_id'],version,sector,offset,100)['entries'])
    receipts={}
    for entry in entries:
        identity=entry['canonicalId']
        if not identity:
            exceptions['unresolvedIdentity'].append(entry['id'])
        elif entry['requirements'] or entry['blockers'] or entry['workState']!='imported' or not entry['complete']:
            exceptions['assemblyIncomplete'].append(entry['id'])
        elif not entry['receipt'] or not entry['receipt']['id'] or entry['receipt']['contract']!='rocksuite.source-contribution.v2':
            exceptions['awaitingV2Receipt'].append(entry['id'])
        else:
            receipts[entry['id']]={'recordId':identity,**entry['receipt']}
    visual_witness={}
    if not exceptions and entries:
        owner=climb_assembly.snapshot(str(edition['source_id']))
        aliases=dict(owner['aliases'])
        records=[state['record'] for state in owner['records']]
        by_id={r['id']:r for r in records}
        heads=defaultdict(list)
        for head in owner['heads']:
            if head['operation']=='UPSERT':
                heads[aliases.get(head['climb_id'],head['climb_id'])].append(head)
        scope=set()
        for row in receipts.values():
            rid=row['recordId']
            active=[h for h in heads[rid] if int(h['revision'])==row['revision'] and h['revision_id']==row['revisionId']]
            if not active:
                exceptions['ownerHeadChanged'].append(rid)
                continue
            for key in [rid,*active[0]['context_ids']]:
                key=aliases.get(key,key)
                record=by_id.get(key)
                if not record or (key==rid and (record['visibility']!='PUBLIC' or record['stage']=='ARCHIVED')):
                    exceptions['missingPublicRecord'].append(key)
                elif record['visibility']=='PUBLIC' and record['stage']!='ARCHIVED':
                    scope.add(key)
        ids=sorted(scope)
        for start in range(0,len(ids),25):
            batch=ids[start:start+25]
            views=climb_assembly.compiler('visualInventory',{'records':records,'ids':batch})
            observed=source_observations.current_reviews(db,version,batch)
            apps=defaultdict(dict)
            for a in db.execute("""SELECT record_id,application,revision,available,build_sha256 FROM source_projection_observations
                WHERE version_id=%s AND record_id=ANY(%s::text[])""",(version,batch)):
                apps[a['record_id']][a['application']]=a
            enumerated={r['id'] for r in views}
            exceptions['missingPublicRecord'].extend(sorted(set(batch)-enumerated))
            for view in views:
                rid=view['id']
                readers=apps[rid]
                if any(app not in readers or not readers[app]['available'] or readers[app]['revision']!=view['revision']
                       for app in source_observations.APPS):
                    exceptions['readerRevisionMismatch'].append(rid)
                    continue
                builds={a:r['build_sha256'] for a,r in readers.items()}
                checks={v['key']:v for v in observed.get(rid,[])}
                evidence={}
                for visual in view['visuals']:
                    key=visual['key']
                    basis=source_observations.visual_basis(visual['originals'],digest(visual['publication']),
                                                            visual['bindings'],view['revision'],builds)
                    check=checks.get(key)
                    if not check or check['basisSha256']!=basis or check['status']!='passed':
                        exceptions['visualReviewRequired'].append({'recordId':rid,'visualKey':key})
                    else:
                        evidence[key]=check['evidenceSha256']
                visual_witness[rid]={'ownerRevision':view['revision'],'webBuilds':builds,'visualEvidence':evidence}
    errors={k:v for k,v in exceptions.items() if v}
    outcome='open' if errors else 'closed' if entries else 'verified_empty'
    witness={'versionId':str(version),'sourceSha256':edition['sha256'],'inventory':inventory,'disposition':outcome,
             'verifiedDeliveries':receipts,'publicRecords':visual_witness,'exceptions':errors}
    return {**witness,'evidenceSha256':digest(witness)}
