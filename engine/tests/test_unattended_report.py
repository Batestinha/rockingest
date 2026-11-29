import copy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from rockingest_engine import unattended_report as report
from rockingest_engine.db import digest


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.manifest={'sources':[{'sourceId':str(i),'versionId':str(i),'originalSha256':'original'} for i in range(3)],
            'status':'not_started','deadlineHours':48}
        self.baseline={'observedAt':'2026-11-28T00:00:00+00:00','engineRevision':'candidate','policySha256':'policy',
            'accounts':[],'budgets':{},'paused':False,'operationMode':'automatic','auditCursor':10,'auditThrough':10,'actorEvents':[],
            'sources':[dict(source,receipts=[],current=True,retired=False,captureClosed=True,work={},
                openUnits=0,openRoots=0,blockedRoots=0,unresolvedRequirements=0,invalidReceipts=0,ownerIds=[])
                for source in self.manifest['sources']]}
        self.current=copy.deepcopy(self.baseline)
        self.current['observedAt']='2026-11-30T00:00:00+00:00'

    def check(self,**kwargs):
        return report.evaluate(self.manifest,self.baseline,self.current,**kwargs)

    def receive_climbs(self):
        for row in self.current['sources']:
            climb='climb-'+row['sourceId']
            row.update(receipts=[{'climbId':climb,'payloadSha256':digest(climb)}],
                       ownerIds=[climb],ownerReceivedIds=[climb],ownerContentSha256=digest(['published',climb]))

    def test_zero_pending_and_zero_imports_do_not_prove_complete_source_coverage(self):
        result=self.check()
        self.assertFalse(any(row['operationallyComplete'] for row in result['sources']))
        self.assertEqual(result['status'],'fail')
        self.assertIn('independent_complete_source_comparison_missing',result['unproven'])
        self.assertFalse(result['qualificationClockStarted'])
        self.assertEqual(self.check(comparison=self.comparison(self.current))['status'],'fail')

    def test_processing_completion_and_paid_calls_cannot_count_as_imports(self):
        self.current['sources'][0]['work']={'waiting':20}
        result=self.check()
        self.assertEqual(result['sources'][0]['newImports'],0)
        self.assertIn('completion_deadline_missed',result['failures'])

    def test_baseline_deliveries_and_updated_receipts_are_not_new_imports(self):
        self.baseline['sources'][0]['receipts']=[{'climbId':'existing'}]
        self.current['sources'][0]['receipts']=[{'climbId':'existing'},{'climbId':'new'}]
        self.current['sources'][0]['ownerIds']=['existing','new']
        self.assertEqual(self.check()['sources'][0]['newImports'],1)

    def test_pauses_policy_changes_and_manual_intervention_are_not_excluded_from_the_clock(self):
        self.current.update(paused=True,policySha256='edited')
        result=self.check(actor_events=[{'id':11,'action':'source.repair'}])
        self.assertEqual(result['elapsedHours'],48)
        self.assertEqual(result['status'],'fail')
        self.assertIn('operator_interventions_observed',result['failures'])

    def test_a_pass_requires_frozen_gold_exact_owner_observation_and_the_full_window(self):
        self.receive_climbs()
        self.manifest.update(status='qualified_run',completeSourceGoldSha256='accepted-independent-reference')
        comparison={'referenceSha256':self.manifest['completeSourceGoldSha256'],
            'observationSha256':digest(self.current),'sourceVersions':{str(i):str(i) for i in range(3)},
            'scope':'complete_sources','independent':True,'passed':True}
        self.assertEqual(self.check(comparison=comparison)['status'],'pass')
        self.current['sources'][0]['unresolvedRequirements']=1
        result=self.check(comparison=comparison)
        self.assertEqual(result['status'],'fail')
        self.assertIn('independent_complete_source_comparison_missing',result['unproven'])

    def test_excluded_account_and_overcommitted_allowance_fail_closed(self):
        self.current['accounts']=[{'enabled':True,'provider':'anthropic','accessType':'subscription'}]
        self.current['budgets']={'account':{'spent':74,'reserved':2,'monthlyLimit':75,'accountingReady':True,'unknownCalls':1}}
        result=self.check()
        self.assertIn('excluded_subscription_enabled',result['failures'])
        self.assertIn('api_allowance_exceeded:account',result['failures'])
        self.assertIn('incomplete_billing:account',result['unproven'])

    def test_a_later_healthy_observation_cannot_erase_a_window_failure(self):
        self.current['paused']=True
        failed=self.check()
        self.current['paused']=False
        later=self.check(prior_failures=failed['failures'])
        self.assertEqual(later['status'],'fail')
        self.assertIn('processing_not_automatic',later['failures'])

    def comparison(self, observation):
        self.manifest.update(status='qualified_run',completeSourceGoldSha256='accepted-independent-reference')
        return {'referenceSha256':self.manifest['completeSourceGoldSha256'],
            'observationSha256':digest(observation),'sourceVersions':{str(i):str(i) for i in range(3)},
            'scope':'complete_sources','independent':True,'passed':True}

    def test_first_completion_seen_after_deadline_cannot_pass(self):
        self.receive_climbs()
        self.current['observedAt']='2026-11-30T00:00:01+00:00'
        result=self.check(comparison=self.comparison(self.current))
        self.assertEqual(result['status'],'unproven')
        self.assertIn('completion_by_deadline_not_proven',result['unproven'])
        self.assertIsNone(result['completionObservedAt'])
        # Supplying the late observation as an alleged checkpoint changes nothing.
        self.assertEqual(self.check(comparison=self.comparison(self.current),completed=self.current)['status'],'unproven')

    def test_retained_timely_output_can_be_compared_after_deadline(self):
        self.receive_climbs()
        completed=copy.deepcopy(self.current)
        completed['observedAt']='2026-11-29T23:50:00+00:00'
        self.current['observedAt']='2026-11-30T00:05:00+00:00'
        result=self.check(comparison=self.comparison(completed),completed=completed)
        self.assertEqual(result['status'],'pass')
        self.assertEqual(result['completionObservedAt'],completed['observedAt'])
        self.assertEqual(result['completionObservationSha256'],digest(completed))

    def test_late_payload_correction_cannot_retroactively_qualify_timely_output(self):
        self.receive_climbs()
        completed=copy.deepcopy(self.current)
        completed['observedAt']='2026-11-29T23:50:00+00:00'
        self.current=copy.deepcopy(completed)
        self.current['observedAt']='2026-11-30T00:05:00+00:00'
        self.current['sources'][0]['receipts'][0]['payloadSha256']='corrected-after-deadline'
        result=self.check(comparison=self.comparison(self.current),completed=completed)
        self.assertEqual(result['status'],'fail')
        self.assertIn('completed_output_changed_after_deadline',result['failures'])

    def test_republished_image_changes_output_with_the_same_sealed_delivery(self):
        self.receive_climbs()
        completed=copy.deepcopy(self.current)
        self.current['observedAt']='2026-11-30T00:01:00+00:00'
        self.current['sources'][0]['ownerContentSha256']=digest('republished drawing')
        result=self.check(comparison=self.comparison(completed),completed=completed)
        self.assertIn('completed_output_changed_after_deadline',result['failures'])

    def test_owner_acceptance_precedes_publication(self):
        self.receive_climbs()
        row=self.current['sources'][0]
        row['ownerIds']=[]
        row['ownerCompleteIds']=[]
        first=self.check()['sources'][0]
        self.assertEqual((first['ownerReceivedTotal'],first['ownerConfirmedTotal'],first['operationallyComplete']),(1,0,False))
        row['verifiedSourceOmissionIds']=row['ownerIds']=row['ownerReceivedIds']
        settled=self.check()['sources'][0]
        self.assertEqual((settled['ownerCompleteTotal'],settled['verifiedSourceOmissionTotal'],settled['operationallyComplete']),(0,1,True))

    def test_rounded_display_hours_do_not_finish_the_observation_early(self):
        self.receive_climbs()
        with tempfile.TemporaryDirectory(prefix='unattended-deadline-test-') as directory:
            root=Path(directory)
            manifest=root/'manifest.json';manifest.write_text(json.dumps(self.manifest))
            report.write(root/'baseline.json',self.baseline)
            self.current['observedAt']='2026-11-29T23:59:59.900000+00:00'
            with patch('sys.argv',['unattended_report','--manifest',str(manifest),'--output',str(root)]), \
                    patch.object(report,'connect'),patch.object(report,'snapshot',return_value=self.current), \
                    contextlib.redirect_stdout(io.StringIO()):
                report.main()
                self.assertEqual(json.loads((root/'report.json').read_text())['elapsedHours'],48)
                self.assertFalse((root/'report-48h.json').exists())
                self.assertTrue((root/'completion-observation.json').exists())
                self.current['observedAt']='2026-11-30T00:00:00.100000+00:00'
                report.main()
                self.assertTrue((root/'report-48h.json').exists())


class ReportDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def test_native_snapshot_reads_only_frozen_versions_and_stays_read_only(self):
        from rockingest_engine.db import connect,uid,foreground_unit
        from test_engine import save_settings
        save_settings(self,{'revision':1,'configuration':{'connections':[],'routing':{'tasks':{}}}})
        manifest={'sources':[],'status':'not_started','deadlineHours':48}
        with connect() as db:
            for _ in range(3):
                source,version=uid(),uid()
                db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Frozen fixture')",(source,source))
                db.execute('INSERT INTO versions(id,source_id,number,sha256,capture_closed) VALUES(%s,%s,1,%s,true)',(version,source,'a'*64))
                manifest['sources'].append({'sourceId':source,'versionId':version,'originalSha256':'a'*64})
            foreground_unit(db,version,'understand','pending-fixture',{})
        with connect() as db:
            current=report.snapshot(db,manifest)
            self.assertEqual([s['openUnits'] for s in current['sources']],[0,0,1])
            self.assertFalse(any(s['receipts'] for s in current['sources']))
            self.assertEqual(db.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'],'on')
            self.assertEqual(db.execute('SHOW transaction_isolation').fetchone()['transaction_isolation'],'repeatable read')
