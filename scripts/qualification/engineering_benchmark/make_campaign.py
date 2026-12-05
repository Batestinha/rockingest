"""Prepare parent-reviewed shared benchmark authority from exact retained source/closure inputs."""
import argparse
import json
from pathlib import Path
import time
import replay as r

CASES={'grade-systems':'prepared-grade-systems-v2b','legend-cliff':'prepared-legend-cliff-v3','source-number':'prepared-source-number-v3',
       'historical-sheet':'prepared-historical-sheet-v3','catalog-photo':'prepared-catalog-photo-external-v3',
       'approach-proof':'prepared-approach-proof-external-v3','shared-route-context':'prepared-shared-route-context-external-v3',
       'side-legend-trace':'prepared-side-legend-trace-v3'}
REGRESSION_SHA='aa88ac4a88b4c0418114606ec984e6850b8edd4515133694e63e059aed8e1815'
ORIGINAL_COLLECTION_SHA='17ef1926f8c03c537ec3d638f4ff80e56f3bbc0f4b8c4df104dd63fe26b47fc8'

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('root','collection','original-three-collection','source-number-regression','output'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--collection-sha',required=True);p.add_argument('--max-cumulative-attempts',type=int,required=True);p.add_argument('--max-case-attempts',type=int,required=True)
    p.add_argument('--expires-at',type=int,required=True);p.add_argument('--second-response-contract',choices=('reader-source-mapping-edits-v4','reader-source-mapping-edits-v5'),required=True)
    p.add_argument('--policy-sha',help='Exact current independently reviewed commissioned policy, defaults to prior unchanged exact policy');a=p.parse_args()
    raw=r.safe_file(a.collection);r.need(r.sha(raw)==a.collection_sha,'actual_closed_collection_changed')
    original=r.safe_file(a.original_three_collection);r.need(r.sha(original)==ORIGINAL_COLLECTION_SHA,'actual_closed_three_collection_changed')
    collection=json.loads(raw);old={x['caseSha256']:x for x in collection['stages']}
    required=json.loads(original)['stages'];r.need(all(old.get(x['caseSha256'])==x for x in required) and len(old)==len(collection['stages']), 'actual_original_three_prior_rows_changed_or_omitted')
    report=r.safe_file(a.source_number_regression);r.need(r.sha(report)==REGRESSION_SHA,'actual_source_number_independent_regression_changed')
    measured=json.loads(report);r.need(measured['verdict']=='regression' and measured['candidate']=='ff6c415d58164cde56fa15c384f87a195fe86f07','actual_source_number_candidate_not_rejected')
    r.need(not a.output.exists() and 13<=a.max_cumulative_attempts<=53 and 1<=a.max_case_attempts<=5 and int(time.time())<a.expires_at<=int(time.time())+48*3600,'shared_campaign_explicit_budget_required')
    a.output.mkdir(mode=0o700);(a.output/'independent-failures').mkdir(mode=0o700)
    r.save(a.output/'independent-failures'/REGRESSION_SHA,report);r.save(a.output/'closed-collection.json',raw)
    plans=[]
    for name,stage in CASES.items():
        path=a.root/stage;prep=r.json_read(path/'prepared.json');obs=r.json_read(path/'client/observation.json');psha=r.sha(r.safe_file(path/'prepared.json'))
        prior=old.get(prep['caseSha256']);failure=None
        if prior:
            r.need((prior['baseline'],prior['preparedSha256'],prior['sourceSnapshot'])==(prep['baseline'],psha,obs['sourceSnapshot']),'shared_prior_case_reopened_changed')
            if name=='source-number':
                f={'contract':'rockingest.independent-historical-failure.v1','caseSha256':prep['caseSha256'],'requestKey':prior['requestKey'],
                   'candidate':measured['candidate'],'independentReportSha256':REGRESSION_SHA,'passed':False}
                data=r.canonical(f)+b'\n';failure=r.sha(data);r.save(a.output/'independent-failures'/failure,data)
        plans.append({'caseSha256':prep['caseSha256'],'preparedSha256':psha,'baseline':prep['baseline'],'sourceSnapshot':obs['sourceSnapshot'],
            'profiles':([] if prior and name not in ('grade-systems','legend-cliff','source-number') else
                 [{'responseContract':a.second_response_contract if prior else 'reader-source-mapping-edits-v3',
                'maxAttempts':a.max_case_attempts,'previousRequestKey':prior['requestKey'] if prior else None,'independentFailureSha256':failure}])})
    value={'contract':'rockingest.shared-historical-meter.v1','policySha256':a.policy_sha or collection['stages'][0]['policySha256'],
        'priorCollectionSha256':a.collection_sha,'maxCumulativeAttempts':a.max_cumulative_attempts,'expiresAt':a.expires_at,'cases':plans}
    r.save(a.output/'campaign.json',value)
    print(json.dumps({'campaignSha256':r.sha(r.safe_file(a.output/'campaign.json')),'priorCollectionSha256':a.collection_sha,
        'alreadyReserved':sum(len(x['calls']) for x in collection['stages']),'authorizedCumulativeMaximum':a.max_cumulative_attempts,
        'caseCount':len(plans),'secondResponseContract':a.second_response_contract},sort_keys=True))
if __name__=='__main__':main()
