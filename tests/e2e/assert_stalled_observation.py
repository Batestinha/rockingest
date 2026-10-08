"""The completion oracle must reject the actual frozen 27/121 source snapshot."""
import json
import sys
sys.path.insert(0,'/app/scripts/qualification')
from progress_watchdog import ProgressWatchdog

observed=json.load(sys.stdin)
web=next(row for row in observed['sources'] if row['sourceKind']=='web')
stage=web['progress']['extraction']
assert stage=={'completed':27,'total':121}
assert not web['progress']['automatedComplete']
assert web['progress']['remaining']
assert sum(observed['jobs']['rockingest-web-extraction'][cls][state]
           for cls in ['foreground','background'] for state in ['queued','active']) > 0
watcher=ProgressWatchdog()
now=observed['observedAt']
watcher.observe(web['sourceId'],'extraction',completed=27,required=121,now=now)
# Advancing the observer's clock avoids waiting an actual fifteen minutes. No
# source timestamps, jobs, leases or success receipts are edited by this test.
for elapsed in range(30,1830,30):
    watcher.observe('competing-work','review',completed=elapsed,required=9999,now=now+elapsed)
    watcher=ProgressWatchdog(stages=watcher.stages)
    result=watcher.observe(web['sourceId'],'extraction',completed=27,required=121,now=now+elapsed)
assert result['classification']=='defective'
assert result['secondsWithoutProgress']==1800
assert watcher.observe(web['sourceId'],'extraction',completed=28,required=121,now=now+1801)['classification']=='processing'
print(json.dumps({'passed':True,'frozenPages':27,'requiredPages':121,'classification':'defective',
    'competingActivityCannotResetStall':True,'stateSurvivesObserverRestart':True}))
