"""Public source blockers follow recovery state without rewriting failures."""
import unittest
from datetime import datetime,timezone,timedelta

import test_engine as fixtures
import test_interpretation_v2 as interpretation_fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import views
from rockingest_engine.work_issues import CURRENT_ISSUE_SQL
from rockingest_engine.db import connect,add_unit,uid


class CurrentIssueTests(unittest.TestCase):
    def unit(self,**patch):
        return {'receipt':None,'error_code':'provider_rate_limited','retry_at':None,
                'workflow_id':None,**patch}

    def test_recovered_or_running_quota_work_is_not_a_current_external_blocker(self):
        for workflow in (None,'unit:actual-work:3'):
            self.assertFalse(views.current_unit_issue(self.unit(workflow_id=workflow)))
        self.assertFalse(views.current_unit_issue(self.unit(error_code='subscription_rate_limited')))

    def test_pending_quota_retry_and_unrelated_defects_remain_visible(self):
        self.assertTrue(views.current_unit_issue(self.unit(retry_at=datetime.now(timezone.utc)+timedelta(minutes=5),workflow_id='retry:work:3')))
        self.assertTrue(views.current_unit_issue(self.unit(workflow_id='retry:work:3')))
        for code in ('processing_error','agent_auth_invalid','provider_account_unavailable'):
            self.assertTrue(views.current_unit_issue(self.unit(error_code=code)))

    def test_completed_and_superseded_work_keeps_history_without_a_current_issue(self):
        self.assertFalse(views.current_unit_issue(self.unit(receipt={})))
        self.assertFalse(views.current_unit_issue(self.unit(receipt={'replacedBy':'new'},error_code='processing_error')))

    def test_sql_and_public_card_predicates_agree_for_retry_running_and_completed_states(self):
        cases=[self.unit(),self.unit(workflow_id='unit:work:1'),self.unit(workflow_id='retry:work:1'),
               self.unit(retry_at=datetime.now(timezone.utc)+timedelta(minutes=5)),
               self.unit(error_code='processing_error'),self.unit(receipt={}),self.unit(error_code=None)]
        with connect() as db:
            db.execute('SET LOCAL search_path=pg_temp')
            db.execute('CREATE TEMP TABLE issue_cases(id int,receipt jsonb,error_code text,retry_at timestamptz,workflow_id text) ON COMMIT DROP')
            for index,case in enumerate(cases):
                db.execute('INSERT INTO issue_cases VALUES(%s,%s,%s,%s,%s)',
                    (index,Jsonb(case['receipt']) if case['receipt'] is not None else None,case['error_code'],case['retry_at'],case['workflow_id']))
            actual=db.execute('SELECT u.id FROM issue_cases u WHERE '+CURRENT_ISSUE_SQL+' ORDER BY id').fetchall()
            self.assertEqual([x['id'] for x in actual],[i for i,c in enumerate(cases) if views.current_unit_issue(c)])
            db.rollback()


class SourceIssuePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.PersistenceTests.setUp
    source=fixtures.PersistenceTests.source
    ready_fact=fixtures.PersistenceTests.ready_fact

    def test_source_card_ignores_recovered_quota_but_retains_a_genuine_retry_and_all_history(self):
        source,fact=self.ready_fact()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            # Not yet ready for review: neither complete nor review-ready (views.source_row reads either).
            db.execute('UPDATE versions SET complete_at=NULL,review_ready_at=NULL,capture_closed=true WHERE id=%s',(version['id'],))
            version.update(complete_at=None,review_ready_at=None,capture_closed=True)
            recovered=add_unit(db,version['id'],'repair_interpretation',uid(),{})
            db.execute("UPDATE units SET error_code='provider_rate_limited',retry_at=NULL,workflow_id=NULL WHERE id=%s",(recovered,))
            before=db.execute('SELECT * FROM units WHERE id=%s',(recovered,)).fetchone()
            card=views.source_row(db,source,version)
            self.assertEqual(card['progress']['issues'],[])
            self.assertEqual(card['activity'],'Checking source meaning and relationships')
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(recovered,)).fetchone(),before)
            db.execute("UPDATE units SET retry_at=now()+interval '5 minutes',workflow_id=%s WHERE id=%s",('retry:'+recovered+':1',recovered))
            pending=db.execute('SELECT * FROM units WHERE id=%s',(recovered,)).fetchone()
            card=views.source_row(db,source,version)
            self.assertEqual(card['activity'],'provider rate limited')
            self.assertEqual([x['code'] for x in card['progress']['issues']],['provider_rate_limited'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(recovered,)).fetchone(),pending)
            db.rollback()


class InterpretationPageIssueTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:interpretation_fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:interpretation_fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=interpretation_fixtures.InterpretationPersistenceTests.setUp
    tearDown=interpretation_fixtures.InterpretationPersistenceTests.tearDown
    fixture=interpretation_fixtures.InterpretationPersistenceTests.fixture

    def test_interpretation_page_does_not_remain_waiting_after_quota_recovery(self):
        from rockingest_engine.interpretation_views import page_status
        root,work,packet,graph=self.fixture()
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            db.execute("UPDATE units SET error_code='provider_rate_limited',retry_at=NULL,workflow_id=NULL WHERE id=%s",(work,))
            self.assertEqual(page_status(db,unit['version_id'])[0]['issues'],0)
            db.execute("UPDATE units SET retry_at=now()+interval '5 minutes' WHERE id=%s",(work,))
            self.assertEqual(page_status(db,unit['version_id'])[0]['issues'],1)
            db.rollback()


class TheOverviewReadsNoReceiptContent(unittest.TestCase):
    """19g (A): source_row's units query reads whether each unit has a receipt, never the receipt (the overview's units TOAST,
    1.65 GB/min while the Sources page was watched, 2026-11-22). Its output must be byte-identical to reading the receipts."""
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.PersistenceTests.setUp
    source=fixtures.PersistenceTests.source
    ready_fact=fixtures.PersistenceTests.ready_fact

    class Unpatched:
        """The same session, with source_row's units query reading every receipt as before 19g."""
        def __init__(self,db):self.db=db
        def execute(self,sql,*args,**kwargs):
            sql=sql.replace(views.RECEIPT_PRESENT,'receipt').replace('workflow_id FROM units WHERE version_id=%s',
                                                                     "workflow_id,input->>'recipe' AS recipe FROM units WHERE version_id=%s")
            return self.db.execute(sql,*args,**kwargs)
        def __getattr__(self,name):return getattr(self.db,name)

    def test_the_source_row_is_byte_identical_without_reading_receipts(self):
        import json
        source,fact=self.ready_fact()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            done=add_unit(db,version['id'],'repair_interpretation',uid(),{})
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb({'pages':[1,2],'text':'x'*20000}),done))
            failing=add_unit(db,version['id'],'repair_interpretation',uid(),{})
            db.execute("UPDATE units SET error_code='processing_error',retry_at=now()+interval '5 minutes',workflow_id=%s WHERE id=%s",
                       ('retry:'+failing+':1',failing))
            add_unit(db,version['id'],'seal_source',uid(),{})
            self.assertIn(views.RECEIPT_PRESENT,inspect_source_row())
            for options in ({},dict(review_page_progress=True,processing_details=True,interpretation='v3',reviewed_pages=True,
                                    human_review=True,lifecycle=True,capture_details=True,climb_details=True)):
                new=views.source_row(db,source,version,**options)
                old=views.source_row(self.Unpatched(db),source,version,**options)
                # Identical except a timestamp the row stamps with the clock as it is built (two builds, a few ms apart).
                self.assertEqual(same(json.loads(json.dumps(new,default=str)),json.loads(json.dumps(old,default=str))),[],options)
            self.assertTrue(any(i['code']=='processing_error' for i in new['progress']['issues']))
            db.rollback()


def same(a,b,path='$'):
    """Where two rows differ, other than two ISO timestamps less than 5 s apart (a clock read): [] when identical."""
    from datetime import datetime
    if isinstance(a,dict) and isinstance(b,dict):
        if sorted(a)!=sorted(b):return [path+' keys']
        return [d for k in sorted(a) for d in same(a[k],b[k],path+'.'+k)]
    if isinstance(a,list) and isinstance(b,list):
        if len(a)!=len(b):return [path+' length']
        return [d for i,(x,y) in enumerate(zip(a,b)) for d in same(x,y,'%s[%d]'%(path,i))]
    if a==b:return []
    if isinstance(a,str) and isinstance(b,str):
        try:
            if abs((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds())<5:return []
        except ValueError:
            pass
    return [path]


def inspect_source_row():
    import inspect
    return inspect.getsource(views.source_row)


class TheOverviewWatcherDisarms(unittest.TestCase):
    """19g: a closed or hidden Sources tab stops the overview watcher after 90 s (the web polls every 15 s while visible)."""
    def test_ninety_seconds_after_the_last_view_the_watcher_rests(self):
        import inspect
        self.assertEqual(views.VIEW_IDLE_SECONDS, 90)
        self.assertGreater(views.VIEW_IDLE_SECONDS, 15 * 4, 'a visible tab polling every 15 s keeps it armed')
        self.assertIn('if time.monotonic() - _last_viewed > VIEW_IDLE_SECONDS:\n            continue', inspect.getsource(views._watch_rows))
