#!/usr/bin/env python3
"""Release operator. Measure one bounded page in each application's live read cache."""
import argparse
import json
import re
import subprocess
from uuid import UUID


def command(args,data=None):
    return subprocess.run(args,input=data,text=True,capture_output=True,timeout=120,check=True).stdout.strip()


def image(app):
    reference=command(['docker','inspect',app+'-web-1','--format','{{.Config.Image}}'])
    matched=re.search(r'@sha256:([a-f0-9]{64})$',reference)
    if not matched:
        raise ValueError('immutable_web_release_required')
    return matched.group(1)


def observe(version):
    readers={'rockdev':('rockdev','rockdev_owner','rockdev'),'rockdb':('community','rockdb_bootstrap','rockdb')}
    builds={app:image(app) for app in readers}
    engine=['docker','exec','-i','rockingest-engine-1','python','-m','rockingest_engine.source_observations','--version',version]
    plan=json.loads(command([*engine,'--inventory','--resume','--limit','25','--rockdev-build',builds['rockdev'],'--rockdb-build',builds['rockdb']]))
    if not plan['ids']:
        return {'edition':version,'records':0,'complete':plan.get('complete',False)}
    ids=plan['ids']
    if not 1<=len(ids)<=25 or not all(isinstance(i,str) and re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,512}',i) for i in ids):
        raise ValueError('observer_page_bound')
    samples={}
    for app,(schema,role,database) in readers.items():
        query=f"""WITH expected(id) AS (SELECT jsonb_array_elements_text(:'record_ids'::jsonb)),
              records AS (SELECT e.id,c.revision,coalesce(c.available,false) available FROM expected e
                  LEFT JOIN {schema}.climbing_cache c ON c.id=e.id)
            SELECT jsonb_build_object('through',s.through,'ready',s.ready,'observedAt',statement_timestamp(),
                  'records',(SELECT jsonb_agg(to_jsonb(r) ORDER BY id) FROM records r)) FROM {schema}.climbing_cache_state s"""
        raw=command(['docker','exec','-i','-e','PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=750',
                     app+'-database-1','psql','-XqAt','-v','ON_ERROR_STOP=1','-v','record_ids='+json.dumps(ids),
                     '-U',role,'-d',database],query+';\n')
        sample=json.loads(raw)
        if image(app)!=builds[app]: raise ValueError('web_release_changed_during_observation')
        samples[app]={**sample,'buildSha256':builds[app]}
    report={'contract':'rocksuite.projection-observation.v1','versionId':version,'sourceSha256':plan['sourceSha256'],'ids':ids,'applications':samples}
    result=json.loads(command([*engine,'--projection','-'],json.dumps(report)))
    return {'edition':version,'next':plan['next'],**result}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',required=True,type=UUID)
    args=parser.parse_args()
    print(json.dumps(observe(str(args.version))))
