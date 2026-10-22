"""Evaluate retained qualification evidence without treating missing data as a pass."""
import argparse
import json
from pathlib import Path


def verdict(value):
    return 'unproven' if value is None else 'pass' if value else 'fail'


def compare(metrics,baseline,gold,baseline_gold,manifest):
    gates=[]
    def gate(name,value,source=None,**evidence):
        gates.append({'gate':name,'source':source,'status':verdict(value),'evidence':evidence})
    expected=manifest.get('sourceIds',[])
    gate('three_frozen_sources',len(expected)==3 and len(set(expected))==3 and bool(manifest.get('heldOutSourceId'))
         and manifest['heldOutSourceId'] in expected)
    gate('immutable_candidate',bool(manifest.get('imageId','').startswith('sha256:')) and manifest.get('workers')==2
         and not manifest.get('sourceMounts'))
    gate('native_canary',manifest.get('nativeCanary',{}).get('passed'))
    gate('gold_accepted',True if manifest.get('goldAccepted') is True else None)
    gate('unattended',not manifest['interventions'] if 'interventions' in manifest else None)
    originals={s['source']:s for s in baseline.get('sources',[])}
    observed={s['sourceId']:s for s in metrics.get('sources',[])}
    gate('source_inventory',bool(expected) and set(observed)==set(expected))
    for identifier in expected:
        current=observed.get(identifier)
        if not current:
            gate('source_review_ready',None,identifier);continue
        name=current['source'];prior=originals.get(name);completion=current.get('completion') or {}
        known=current.get('totals',{}).get('unknownUsageCalls')
        gate('complete_usage_accounting',True if known==0 else None,name,unknownCalls=known)
        stages=current.get('logicalStages') or {}
        gate('source_review_ready',bool(completion.get('complete') and completion.get('receipt'))
             and bool(stages) and all(s['outstanding']==0 and s['blocked']==0 for s in stages.values()),name)
        comparable=bool(prior and prior['sourceId']==identifier and prior['versionId']==current['versionId']
                        and prior['pages']['total']==current['pages']['total'] and prior.get('completeAt'))
        gate('comparable_v2',True if comparable else None,name)
        ratio=current['perPage']['inputTokens']/prior['perPage']['inputTokens'] if comparable and prior['perPage']['inputTokens'] else None
        gate('input_tokens_per_page',None if ratio is None else ratio<=.25,name,ratio=ratio,maximum=.25)
        if name=='Baia do Mexilhoeiro':gate('calls_per_page',current['perPage']['calls']<=10,name,actual=current['perPage']['calls'],maximum=10)
        share=current.get('reviewAndRepairShare')
        gate('review_repair_time_share',None if share is None else share<=.5,name,actual=share,maximum=.5)
        first=current['roots'].get('firstPassRate')
        gate('first_independent_review',None if first is None else first>=.6,name,actual=first,minimum=.6)
        fresh=gold.get('sources',{}).get(name);old=baseline_gold.get('sources',{}).get(name)
        comparable_gold=bool(fresh and old and manifest.get('goldAccepted') and fresh['classes'].keys()==old['classes'].keys()
                             and all(fresh['classes'][k]['reference']==old['classes'][k]['reference'] for k in old['classes']))
        no_worse=all(fresh['classes'][k]['found']>=old['classes'][k]['found']
                    and fresh['classes'][k].get('contradict',0)<=old['classes'][k].get('contradict',0)
                    for k in old['classes']) if comparable_gold else None
        gate('gold_by_field_class',no_worse,name)
        safety=fresh.get('safety') if fresh else None
        gate('safety_recall',safety['found']==safety['reference'] if safety and safety['reference'] and manifest.get('goldAccepted') else None,name)
    status='fail' if any(g['status']=='fail' for g in gates) else 'unproven' if any(g['status']=='unproven' for g in gates) else 'pass'
    return {'schemaVersion':1,'status':status,'productionCutoverAuthorized':False,'gates':gates}


def main():
    parser=argparse.ArgumentParser()
    for name in ('metrics','baseline','gold','baseline-gold','manifest'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args()
    values=[json.loads(Path(getattr(args,name.replace('-','_'))).read_text()) for name in ('metrics','baseline','gold','baseline-gold','manifest')]
    print(json.dumps(compare(*values),indent=2))


if __name__=='__main__':main()
