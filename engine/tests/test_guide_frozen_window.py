"""Frozen multi-original normal admission, scope reporting and no-work resumption."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
import json,sys,unittest
from rockingest_guide_observer import proposals,qualification_scope as scope,finite_watch,proposal_protocol as protocol,source_liveness
import frozen_guide_window

def uid(n):return str(UUID(int=n))
def sha(n):return format(n,'064x')

def roster():
    return [{'sourceId':uid(n),'editionId':uid(n+10),'editionSha256':sha(n+20),'fields':['grade'],'routes':[]} for n in (1,2,3)]

def reviewed(rows):
    return {'contract':'rockingest.guide-frozen-roster.v1','notBefore':100,'expires':1000,'maxAttempts':0,'maxCanaries':0,'routes':[],
        'priorCallsSha256':sha(90),'originals':[{'originalSha256':r['editionSha256'],'fields':r['fields'],'routes':r['routes']} for r in rows]}

class FeedFixture:
    def __init__(self,rows):self.rows=rows
    def page(self,path,offset,snapshot,limit):
        assert path=='/editions' and not offset and snapshot is None
        return {'snapshot':sha(80),'items':self.rows,'nextOffset':None,'total':len(self.rows)}

def feed_rows(rows):
    return [{'sourceId':r['sourceId'],'editionId':r['editionId'],'originalSha256':r['editionSha256'],'state':'ready'} for r in rows]

class FrozenWindow(unittest.TestCase):
    def test_exact_three_original_scope_registration_and_zero_routes(self):
        rows=roster();source=feed_rows(rows)
        window=frozen_guide_window.plan(FeedFixture(source),reviewed(rows))
        self.assertEqual(window['scopes'],rows);self.assertEqual(scope.native_fields(window),[])
        self.assertEqual(window,frozen_guide_window.plan(FeedFixture(list(reversed(source))),reviewed(rows)))
        for bad in (source[:2],source+[{**source[0],'sourceId':uid(99)}],[{**source[0],'state':'edition_superseded'},*source[1:]]):
            with self.assertRaises(ValueError):frozen_guide_window.plan(FeedFixture(bad),reviewed(rows))

    def test_explicit_aggregate_grok_subscription_does_not_widen_legacy_grant(self):
        rows=roster()
        route={'connectionId':uid(51),'provider':'xai','model':'grok-fixture','settingsSha256':sha(40),'route':sha(41)}
        rows[1]['routes']=[route['route']]
        requested={**reviewed(rows),'routes':[route],'maxAttempts':2,'maxCanaries':1}
        window=frozen_guide_window.plan(FeedFixture(feed_rows(rows)),requested)
        self.assertEqual(scope.scope_routes(window,{**rows[1],'field':'grade'}),{route['route']})
        self.assertEqual(scope.scope_routes(window,{**rows[0],'field':'grade'}),set())
        legacy={k:window[k] for k in ('id','notBefore','expires','maxAttempts','maxCanaries','routes','priorCallsSha256')}
        legacy.update(contract=scope.CONTRACT,scope={k:rows[1][k] for k in ('sourceId','editionId','editionSha256')},fields=['grade'])
        with self.assertRaises(scope.FenceError):scope.validate(legacy)
        with self.assertRaises(scope.FenceError):scope.validate({**window,'routes':[dict(route,provider='unknown')]})

    def test_sleep_and_durable_no_op_when_all_due_targets_wait_or_abstain(self):
        with TemporaryDirectory(prefix='guide-frozen-schedule-') as tmp,closing(proposals.proposal_db(Path(tmp)/'holds.sqlite')) as db:
            s,e,i=uid(1),uid(2),uid(3);now=1000
            db.execute('INSERT INTO sections(source,edition,section,inventory) VALUES(?,?,?,?)',(s,e,'sector',i))
            db.execute('INSERT INTO capture_scans(source,edition,section,inventory,complete_snapshot) VALUES(?,?,?,?,?)',(s,e,'sector',i,sha(30)))
            db.execute('UPDATE discovery SET last_scan=?',(now,))
            db.execute('UPDATE sections SET last_complete=?',(now,))
            db.execute('INSERT INTO review_item_scans VALUES(?,?,?,?,?,?,?,?)',(s,e,'sector',i,sha(33),sha(31),3,1))
            db.execute('INSERT INTO review_plans VALUES(?,?,?,?,?,?,?,?,?)',(s,e,'sector',i,sha(30),sha(33),proposals.review.POLICY,0,json.dumps({'fieldComparisons':[]})))
            case={'sourceId':s,'editionId':e,'editionSha256':sha(31),'inventoryId':i,'section':'sector','field':'grade','kind':'held','targetKey':sha(32)}
            proposals.target(db,case,now)
            db.execute('UPDATE proposal_targets SET next_at=?,evidence_state=?,runs=0 WHERE key=?',(now+300,protocol.DEFERRED,case['targetKey']))
            status=proposals.turn_schedule(db,now,30,broker_status={'attempts':4,'canaries':1})
            self.assertFalse(status['currentTargetDue']);self.assertEqual(status['nextTargetAt'],1300);self.assertEqual(status['nextInterestingAt'],1060)
            watch=finite_watch.disposition(status,now,2000);self.assertTrue(watch['park']);self.assertFalse(watch['qualificationPassed'])
            counter=db.total_changes
            repeated=proposals.turn_schedule(db,now+1,30,broker_status={'attempts':4,'canaries':1})
            self.assertEqual(status,repeated);self.assertEqual(db.total_changes,counter)
            resumed=proposals.turn_schedule(db,1300,30,broker_status={'attempts':4,'canaries':1})
            self.assertTrue(resumed['currentTargetDue']);self.assertFalse(finite_watch.disposition(resumed,1300,2000)['park'])

    def test_selected_scope_and_fields_prevent_cross_source_work(self):
        rows=roster();route={'connectionId':uid(51),'provider':'openai','model':'fixture','settingsSha256':sha(40),'route':sha(41)}
        rows[1]['routes']=[route['route']];rows[1]['fields']=['grade'];window={**frozen_guide_window.plan(FeedFixture(feed_rows(roster())),reviewed(roster())),
                'scopes':rows,'routes':[route],'maxAttempts':3,'maxCanaries':1}
        scope.validate(window)
        with TemporaryDirectory(prefix='guide-frozen-target-') as tmp,closing(proposals.proposal_db(Path(tmp)/'holds.sqlite')) as db:
            for n,row in enumerate(rows,1):
                inv=uid(10+n);section='sector';db.execute('INSERT INTO sections(source,edition,section,inventory) VALUES(?,?,?,?)',(row['sourceId'],row['editionId'],section,inv))
                case={**{k:row[k] for k in ('sourceId','editionId','editionSha256')},'inventoryId':inv,'section':section,'field':'grade','kind':'held','targetKey':sha(n)}
                proposals.target(db,case,n)
            self.assertEqual(proposals.fair_target(db,100,scope_window=window)['key'],sha(2))
            self.assertEqual(proposals.fair_target(db,100,scope_window=None)['key'],sha(1))
