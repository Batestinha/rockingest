import json
import unittest
from unittest.mock import patch

from rockingest_engine import inference_admission, inference_lanes, knowledge, workflows, place_positions
from rockingest_engine import source_inference_order as order
from rockingest_engine.source_inference_order import blocked
from rockingest_engine.db import connect, uid, add_unit
from test_engine import PersistenceTests as DatabaseFixture
from test_throughput import PersistenceTests as SourceFixture


class SourceInferenceOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): DatabaseFixture.tearDownClass.__func__(cls)
    fixture=SourceFixture.fixture
    def setUp(self):
        SourceFixture.setUp(self)
        # Order tests pin the fairness floor out of reach: calls other modules left in the shared test
        # database would otherwise count toward a guide's turn (test_a_held_guide_still_gets_a_fair_turn).
        patcher = patch.object(order, 'FAIR_TURN_CALLS', 10**9)
        patcher.start(); self.addCleanup(patcher.stop)
        order._order_busy.clear()
        self.addCleanup(order._order_busy.clear)
        window = patch.object(order, 'ORDER_BUSY_SECONDS', 0)
        window.start(); self.addCleanup(window.stop)
    tearDown=SourceFixture.tearDown
    isolated_roots=SourceFixture.isolated_roots
    queue_ages=SourceFixture.queue_ages

    def unit(self,db,version,kind='climb_topo_verify'):
        identifier=add_unit(db,version,kind,uid(),{})
        return db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()

    def queue(self,db,unit,status='ENQUEUED',priority=None):
        key='unit:'+str(unit['id'])+':0'
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,unit['id']))
        workflows.enqueue(db,'unit',key,[str(unit['id']),0],queue='inference',priority=priority)
        db.execute('UPDATE dbos.workflow_status SET status=%s WHERE workflow_uuid=%s',(status,key))

    def test_newer_auxiliary_calls_wait_for_eligible_source_reviews(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second));self.queue_ages(db,versions,(3,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            later=self.unit(db,versions[1]);self.assertTrue(blocked(db,later))
            earlier=self.unit(db,versions[0]);self.assertFalse(blocked(db,earlier))
            # One source's own prep and interpretation remain eligible together.
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(earlier['id'],))
            db.execute("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s",(first,))
            self.assertFalse(blocked(db,later),'A delayed retry lends its slot')
            db.execute('UPDATE units SET retry_at=NULL WHERE id=%s',(first,))
            original=db.execute('SELECT * FROM units WHERE id=%s',(first,)).fetchone()
            self.queue(db,original,'PENDING');self.assertFalse(blocked(db,later),'An active call lends the unused slot')
            db.execute("UPDATE dbos.workflow_status SET status='ENQUEUED' WHERE workflow_uuid=(SELECT workflow_id FROM units WHERE id=%s)",(first,))
            self.assertTrue(blocked(db,later),'Work queued by the old release still keeps source order')
            placement=self.unit(db,versions[1],'map_calibration')
            self.assertFalse(blocked(db,placement),'Live map placement shares the slot an older queued call leaves')
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(placement['id'],))
            db.execute('UPDATE sources SET retired_at=now() WHERE id=(SELECT source_id FROM versions WHERE id=%s)',(versions[0],))
            self.assertFalse(blocked(db,later))
            db.rollback()

    def test_one_dispatch_pass_asks_a_guides_source_order_once(self):
        # 2026-11-20: the extract lane and the media slot each asked it for the same guide in one pass, ~2-3 s apiece.
        from rockingest_engine.climb_work import scheduling_scope
        fixtures=[self.fixture()[1] for _ in range(4)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(4,3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            for version in versions:
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=(SELECT source_id FROM versions WHERE id=%s)",(version,))
            verify=self.unit(db,versions[2]);assess=self.unit(db,versions[2],'climb_assess')
            counted=[]
            class Counting:
                def __init__(self,db):self.db=db
                def execute(self,query,*args,**kwargs):
                    if 'SELECT count(*) n' in str(query):counted.append(query)
                    return self.db.execute(query,*args,**kwargs)
            alone=blocked(Counting(db),verify)
            with scheduling_scope():
                self.assertEqual(blocked(Counting(db),verify),alone)
                self.assertEqual(blocked(Counting(db),assess),alone,'one guide, one answer in a pass')
            self.assertEqual(blocked(Counting(db),verify),alone)
            self.assertEqual(len(counted),3,'asked once in the pass, and each time outside one')
            db.rollback()

    def test_busy_count_is_reused_within_the_short_window_and_refreshed_after(self):
        fixtures = [self.fixture()[1] for _ in range(2)]
        with connect() as db:
            versions = self.isolated_roots(db, fixtures); self.queue_ages(db, versions, (2, 1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1', (knowledge.RECIPE,))
            for version in versions:
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=(SELECT source_id FROM versions WHERE id=%s)", (version,))
            later = self.unit(db, versions[1])
            counted = []
            class Counting:
                def __init__(self, db): self.db = db
                def execute(self, query, *args, **kwargs):
                    if 'SELECT count(*) n' in str(query): counted.append(1)
                    return self.db.execute(query, *args, **kwargs)
            clock = {'t': 1000.0}
            order._order_busy.clear()
            with patch.object(order, 'ORDER_BUSY_SECONDS', 5), patch.object(order.time, 'monotonic', lambda: clock['t']):
                blocked(Counting(db), later)
                blocked(Counting(db), later)
                self.assertEqual(len(counted), 1, 'the count is reused inside the window')
                clock['t'] += 4.9
                blocked(Counting(db), later)
                self.assertEqual(len(counted), 1)
                clock['t'] += 0.2
                blocked(Counting(db), later)
                self.assertEqual(len(counted), 2, 'the count is computed again after the window')
            db.rollback()

    def test_migrated_guides_go_first_in_migration_order_and_legacy_last(self):
        fixtures=[self.fixture()[1] for _ in range(4)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(4,3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            # The oldest source stays legacy; the three younger ones moved youngest first.
            for version,minutes in ((versions[3],30),(versions[2],20),(versions[1],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            units=[self.unit(db,version) for version in versions]
            self.assertFalse(blocked(db,units[3]),'The first migrated guide goes first')
            self.assertFalse(blocked(db,units[2]),'The next guide takes the capacity the first leaves')
            self.assertTrue(blocked(db,units[1]),'A third guide waits while two earlier guides have work')
            self.assertTrue(blocked(db,units[0]),'A legacy guide waits behind every migrated one')
            # Planned work the scheduler would never admit does not hold a guide's turn.
            db.execute("UPDATE units SET receipt='{}' WHERE version_id=%s AND kind<>'climb_topo_verify'",(versions[3],))
            self.assertFalse(blocked(db,units[1]),'A guide with only unadmissible work lends its turn')
            self.queue(db,units[3],'PENDING')
            self.assertTrue(blocked(db,units[1]),'A call in flight still holds its guide\'s turn')
            db.rollback()

    def test_a_later_guides_outline_reading_is_never_held_behind_earlier_guides(self):
        fixtures=[self.fixture()[1] for _ in range(3)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            for version,minutes in ((versions[0],30),(versions[1],20),(versions[2],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            for version in versions[:2]:
                self.unit(db,version)
            self.assertTrue(blocked(db,self.unit(db,versions[2])),'its climb work waits while two earlier guides have work')
            self.assertFalse(blocked(db,self.unit(db,versions[2],'climb_outline_read')),'the guide-opening read is not held')
            self.assertFalse(blocked(db,self.unit(db,versions[2],'climb_outline_verify')))
            db.rollback()

    def test_a_held_guide_still_gets_a_fair_turn(self):
        fixtures=[self.fixture()[1] for _ in range(3)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            for version,minutes in ((versions[0],30),(versions[1],20),(versions[2],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            for version in versions[:2]:
                self.unit(db,version)
            later=self.unit(db,versions[2])
            self.assertTrue(blocked(db,later),'held while two earlier guides have work')
            with patch.object(order,'FAIR_TURN_CALLS',0):
                self.assertFalse(blocked(db,later),'once enough calls have started elsewhere, it gets its turn')
            db.rollback()

    def test_a_held_guides_map_work_also_gets_a_fair_turn(self):
        # Six guides' sector-access readings (map_calibration) never ran behind earlier guides' waiting work,
        # while their climb work had a fair turn (2026-11-20, ~180 climbs held on them).
        fixtures=[self.fixture()[1] for _ in range(3)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            for version,minutes in ((versions[0],30),(versions[1],20),(versions[2],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            for version in versions[:2]:
                self.unit(db,version)
            reading=self.unit(db,versions[2],'map_calibration')
            self.assertTrue(blocked(db,reading),'held while earlier guides have waiting work and nothing in flight')
            with patch.object(order,'FAIR_TURN_CALLS',0):
                self.assertFalse(blocked(db,reading),'its fair turn comes like its climb work does')
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE id=%s",(source(versions[2]),))
            with patch.object(order,'FAIR_TURN_CALLS',0):
                self.assertTrue(blocked(db,reading),'a legacy guide keeps strict order')
            db.rollback()

    def test_a_sectors_access_reading_is_never_held_behind_earlier_guides(self):
        # The fair turn let each guide one reading per FAIR_TURN_CALLS calls; 23 of 25 were refused (2026-11-20).
        fixtures=[self.fixture()[1] for _ in range(3)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            for version,minutes in ((versions[0],30),(versions[1],20),(versions[2],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            for version in versions[:2]:
                self.unit(db,version)
            other=self.unit(db,versions[2],'map_calibration')
            self.assertTrue(blocked(db,other),'other map work keeps its place behind earlier guides')
            for stage in order.WAKING_STAGES:
                reading=dict(self.unit(db,versions[2],'map_calibration'),input={'stage':stage})
                self.assertFalse(blocked(db,reading),stage)
            db.rollback()

    def test_a_migrated_guides_attachment_takes_the_slot_its_family_leaves(self):
        fixtures=[self.fixture()[1] for _ in range(3)]
        with connect() as db:
            versions=self.isolated_roots(db,fixtures);self.queue_ages(db,versions,(3,2,1))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            source=lambda v:db.execute('SELECT source_id FROM versions WHERE id=%s',(v,)).fetchone()['source_id']
            for version,minutes in ((versions[0],30),(versions[1],10)):
                db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(source(version),))
                db.execute("""INSERT INTO audit(action,resource_id,details,created_at)
                    VALUES('rocksuite.climb_workflow_changed',%s,'{}',now()-%s*interval '1 minute')""",(source(version),minutes))
            # The youngest source is still on the old default but attached to the first guide.
            db.execute('UPDATE sources SET parent_id=%s WHERE id=%s',(source(versions[0]),source(versions[2])))
            attachment=self.unit(db,versions[2]);later=self.unit(db,versions[1])
            self.assertFalse(blocked(db,attachment),'an attachment ranks with its guide and takes the second slot')
            self.assertTrue(blocked(db,later),'the next guide waits behind the guide and its attachment')
            db.rollback()

    def test_linked_source_inherits_its_older_family_position(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture();_,third,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second,third));self.queue_ages(db,versions,(4,1,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            db.execute('UPDATE sources SET parent_id=(SELECT source_id FROM versions WHERE id=%s) WHERE id=(SELECT source_id FROM versions WHERE id=%s)',(versions[0],versions[1]))
            db.execute("UPDATE units SET receipt='{}' WHERE version_id=%s",(versions[0],))
            later=self.unit(db,versions[2]);self.assertTrue(blocked(db,later))
            db.execute('UPDATE versions SET current=false WHERE id=%s',(versions[1],))
            self.assertFalse(blocked(db,later),'Obsolete source work cannot block')
            db.rollback()

    def test_native_slots_include_rootless_preparation(self):
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            self.queue(db,self.unit(db,version))
            with patch.object(inference_lanes,'parser_due',return_value=False):
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1)
                self.queue(db,self.unit(db,version,'climb_access_verify'))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),0)
            db.rollback()

    def test_queued_direct_work_cannot_take_every_slot_from_interpretation(self):
        # 2026-11-19 21:44 to past midnight: 14 queued outline reads and 4 maps held both slots on
        # paper, so interpretation (only ever enqueued into a free slot) never ran.
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            direct=[self.unit(db,version,kind) for kind in ('climb_outline_read','climb_outline_read','map_calibration')]
            for unit in direct:
                self.queue(db,unit,priority=inference_lanes.DIRECT_PRIORITY)
            stored=db.execute("SELECT DISTINCT priority FROM dbos.workflow_status WHERE workflow_uuid LIKE 'unit:%%' AND status='ENQUEUED'"
                              " AND workflow_uuid=ANY(%s)",(['unit:'+str(u['id'])+':0' for u in direct],)).fetchall()
            self.assertEqual([r['priority'] for r in stored],[inference_lanes.DIRECT_PRIORITY])
            with patch.object(inference_lanes,'parser_due',return_value=False):
                self.assertTrue(inference_lanes.direct_waiting(db))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,
                                 'queued direct work holds no slot, but is left the next one')
                db.execute("UPDATE dbos.workflow_status SET status='PENDING' WHERE workflow_uuid=%s",('unit:'+str(direct[0]['id'])+':0',))
                self.assertFalse(inference_lanes.direct_waiting(db))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,'one running direct unit holds one slot')
                self.queue(db,self.unit(db,version,'climb_access_verify'))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),0,'direct work at the default priority still holds its slot')
            db.rollback()

    def test_direct_work_that_wakes_climbs_goes_first_yet_never_starves_interpretation(self):
        # The 21:44 stall shape (2026-11-19): many direct units queued. Waking ones (priority 5) and the rest (10)
        # all wait behind interpretation and hold no slot until DBOS starts them.
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            for kind,priority in (('map_calibration',inference_lanes.WAKING_PRIORITY),)*3+(('climb_outline_read',inference_lanes.DIRECT_PRIORITY),)*6:
                self.queue(db,self.unit(db,version,kind),priority=priority)
            with patch.object(inference_lanes,'parser_due',return_value=False):
                self.assertTrue(inference_lanes.direct_waiting(db))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,'nine queued direct units leave interpretation a slot')
                waking=db.execute("""SELECT w.workflow_uuid FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid
                    WHERE u.version_id=%s AND w.priority=%s LIMIT 1""",(version,inference_lanes.WAKING_PRIORITY)).fetchone()['workflow_uuid']
                db.execute("UPDATE dbos.workflow_status SET status='PENDING' WHERE workflow_uuid=%s",(waking,))
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,'a running waking unit holds one slot, not both')
            db.rollback()

    def test_a_handover_keeps_interpretations_slot_unless_direct_work_wakes_climbs(self):
        # 2026-11-20: an interpretation unit now admits its successor before its slot frees (hand_over_interpretation_slot).
        # Beside running direct work the lane share already lets it; beside other work (here parser work), queued direct
        # work that holds no climb no longer takes interpretation's slot at the handover, while direct work that wakes
        # climbs still does, and ordinary passes are unchanged.
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            for _ in range(3):
                self.queue(db,self.unit(db,version,'map_calibration'),priority=inference_lanes.DIRECT_PRIORITY)
            with patch.object(inference_lanes,'parser_due',return_value=False):
                running=self.unit(db,version,'climb_outline_read')
                self.queue(db,running,status='PENDING',priority=inference_lanes.DIRECT_PRIORITY)
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,'beside running direct work: claimed, as before')
                self.assertEqual(inference_lanes.interpretation_slots(db,0,handover=True),1)
                db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s",('unit:'+str(running['id'])+':0',))
                db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(running['id'],))
                self.queue(db,self.unit(db,version,sorted(inference_lanes.PARSER_KINDS)[0]),status='PENDING')
                self.assertEqual(inference_lanes.interpretation_slots(db,0),0,
                                 'an ordinary pass still leaves the free slot to direct work that holds no climb')
                self.assertEqual(inference_lanes.interpretation_slots(db,0,handover=True),1,
                                 'at a handover, interpretation keeps its slot from it')
                self.queue(db,self.unit(db,version,'climb_outline_read'),priority=inference_lanes.waking_priority(150))
                self.assertEqual(inference_lanes.interpretation_slots(db,0,handover=True),0,
                                 'direct work that wakes climbs takes the freed slot even at a handover')
                self.assertEqual(inference_lanes.interpretation_slots(db,1,handover=True),0,'interpretation never holds two')
            db.rollback()

    def test_interpretation_claims_the_next_slot_while_running_direct_work_fills_both(self):
        # Enqueued only into a free slot, interpretation lost each freed slot to queued direct work (2026-11-20 08:30).
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            for kind in ('climb_outline_read','climb_outline_verify'):
                self.queue(db,self.unit(db,version,kind),status='PENDING',priority=inference_lanes.WAKING_PRIORITY)
            self.queue(db,self.unit(db,version,'climb_outline_read'),priority=inference_lanes.WAKING_PRIORITY)
            with patch.object(inference_lanes,'parser_due',return_value=False):
                self.assertEqual(inference_lanes.interpretation_slots(db,0),1,'one unit claims the next freed slot')
                self.assertEqual(inference_lanes.interpretation_slots(db,1),0,'one claim at a time')
                self.queue(db,self.unit(db,version,'map_calibration'))  # DBOS default priority: queued ahead already
                self.assertEqual(inference_lanes.interpretation_slots(db,0),0,'nothing claimed past work queued ahead')
            db.rollback()

    def test_no_ai_work_is_dispatched_while_the_host_is_paused(self):
        # Dispatched then, it was only refused and retried: ~350 dequeues in 30 min (2026-11-20 09:20).
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            db.execute('UPDATE settings SET interpretation_recipe=%s,paused=false WHERE id=1',(knowledge.RECIPE,))
            reading=self.unit(db,version,'map_calibration')
            db.execute("UPDATE units SET input=%s WHERE id=%s",(json.dumps({'stage':'sector_access','blockedClimbs':12}),reading['id']))
            with patch.object(inference_admission,'reason',return_value='host_capacity_paused'):
                place_positions.dispatch_ready_calibrations(db,version,False)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(reading['id'],)).fetchone()['workflow_id'])
            with patch.object(inference_admission,'reason',return_value=None):
                place_positions.dispatch_ready_calibrations(db,version,False)
            queued=db.execute("""SELECT w.priority FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.id=%s""",(reading['id'],)).fetchone()
            self.assertIsNotNone(queued,'dispatched once the pause ends')
            self.assertEqual(queued['priority'],inference_lanes.direct_priority({'input':{'blockedClimbs':12}}),'with its tier')
            db.rollback()

    def test_ready_maps_wait_outside_inference_then_resume_with_original_attempt(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second));self.queue_ages(db,versions,(3,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s,paused=false WHERE id=1',(knowledge.RECIPE,))
            maps=[self.unit(db,versions[1],'map_calibration') for _ in range(2)]
            db.execute("UPDATE units SET attempt=7,error_code='inference_source_order' WHERE id=%s",(maps[0]['id'],))
            before=db.execute('SELECT * FROM units WHERE id=%s',(maps[0]['id'],)).fetchone()
            for _ in range(2):place_positions.dispatch_ready_calibrations(db,versions[1],False)
            waiting=db.execute('SELECT * FROM units WHERE id=%s',(maps[0]['id'],)).fetchone()
            self.assertIsNone(waiting['workflow_id'],'Waiting maps must not occupy native admission slots')
            for field in ('input','attempt','receipt','retry_at','error_code'):
                self.assertEqual(waiting[field],before[field])
            with patch.object(inference_lanes,'parser_due',return_value=False):
                self.assertEqual(inference_lanes.interpretation_slots(db,0),2)
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(first,))
            place_positions.dispatch_ready_calibrations(db,versions[1],False)
            resumed=db.execute('SELECT * FROM units WHERE id=%s',(maps[0]['id'],)).fetchone()
            self.assertEqual(resumed['workflow_id'],f"map-calibration:{maps[0]['id']}:7")
            self.assertEqual(resumed['input'],before['input'])
            self.assertIsNone(resumed['receipt'])
            db.rollback()

    def test_new_map_inventory_uses_source_order_before_queueing(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second));self.queue_ages(db,versions,(3,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s,paused=false WHERE id=1',(knowledge.RECIPE,))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(versions[1],)).fetchone()
            wanted={'key':uid(),'input':{'stage':'source_map_inventory','testEvidence':'synthetic'}}
            with patch('rockingest_engine.source_map_figures.due',return_value=[wanted]):
                place_positions._schedule_map_inventory(db,version,False)
            unit=db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s',(versions[1],wanted['key'])).fetchone()
            self.assertIsNotNone(unit)
            self.assertEqual(unit['input'],wanted['input'])
            self.assertIsNone(unit['workflow_id'])
            self.assertEqual(unit['attempt'],0)
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(first,))
            place_positions.dispatch_ready_calibrations(db,versions[1],False)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit['id'],)).fetchone()['workflow_id'])
            db.rollback()

    def test_map_dispatch_preserves_retained_paid_results(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second));self.queue_ages(db,versions,(3,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s,paused=false WHERE id=1',(knowledge.RECIPE,))
            unit=self.unit(db,versions[1],'map_calibration')
            attempt=uid()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,output_blob)
                VALUES(%s,%s,0,'map_calibration',%s,'fixture','fixture',1,'{}','fixture','succeeded','retained-fixture')''',
                (attempt,unit['id'],uid()))
            place_positions.dispatch_ready_calibrations(db,versions[1],False)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit['id'],)).fetchone()['workflow_id'])
            self.assertEqual(db.execute('SELECT output_blob FROM agent_attempts WHERE id=%s',(attempt,)).fetchone()['output_blob'],'retained-fixture')
            db.rollback()

    def test_map_dispatch_excludes_paused_and_obsolete_sources(self):
        _,work,_,_=self.fixture()
        with connect() as db:
            version=self.isolated_roots(db,(work,))[0]
            unit=self.unit(db,version,'map_calibration')
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            place_positions.dispatch_ready_calibrations(db,version,False)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit['id'],)).fetchone()['workflow_id'])
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE versions SET current=false WHERE id=%s',(version,))
            place_positions.dispatch_ready_calibrations(db,version,False)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit['id'],)).fetchone()['workflow_id'])
            db.rollback()

    def test_running_calls_and_retained_paid_results_finish_without_reordering(self):
        _,first,_,_=self.fixture();_,second,_,_=self.fixture()
        with connect() as db:
            versions=self.isolated_roots(db,(first,second));self.queue_ages(db,versions,(3,2))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(knowledge.RECIPE,))
            later=self.unit(db,versions[1]);self.assertTrue(blocked(db,later))
            attempt=uid()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,0,'topo_verification',%s,'fixture','fixture',1,'{}','fixture','running')''',
                (attempt,later['id'],uid()))
            self.assertFalse(blocked(db,later))
            db.execute("UPDATE agent_attempts SET state='succeeded',output_blob='retained-fixture' WHERE id=%s",(attempt,))
            self.assertFalse(blocked(db,later))
            db.execute("UPDATE agent_attempts SET state='failed',output_blob=NULL WHERE id=%s",(attempt,))
            self.assertTrue(blocked(db,later),'An actual failed call does not hold priority forever')
            db.rollback()

    def test_new_preparation_kinds_respect_pause_before_context_or_provider(self):
        _,work,_,_=self.fixture()
        for kind in ('climb_access_assess','climb_access_verify','climb_topo_verify'):
            with self.subTest(kind=kind):
                self.assertIn(kind,inference_admission.AI_KINDS)
                with connect() as db:
                    version=db.execute('SELECT version_id FROM units WHERE id=%s',(work,)).fetchone()['version_id']
                    unit=self.unit(db,version,kind)
                with (patch('rockingest_engine.source_context.bind_cited_context',side_effect=AssertionError('Paused work reached context')),
                     patch.object(workflows,'perform',side_effect=AssertionError('Paused work reached provider')),
                     patch.object(workflows,'schedule_next')):
                    result=workflows.attempt_unit(str(unit['id']),0)
                self.assertEqual(result['waiting'],'administrative_pause')

    def test_work_the_gate_admitted_at_dispatch_is_not_refused_at_execution(self):
        # Refused at the front after hours in the queue, a unit went to the back again (attempt 1,472, 2026-11-20).
        _,work,_,_=self.fixture()
        with connect() as db:
            version=db.execute('SELECT version_id FROM units WHERE id=%s',(work,)).fetchone()['version_id']
            unit=self.unit(db,version,'map_calibration');self.queue(db,unit,priority=inference_lanes.DIRECT_PRIORITY)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
        reached=RuntimeError('reached context');reached.error_code='reached_context'
        with (patch('rockingest_engine.source_inference_order.blocked',return_value=True) as gate,
              patch('rockingest_engine.source_context.bind_cited_context',side_effect=reached) as context,
              patch.object(workflows,'schedule_next')):
            result=workflows.attempt_unit(str(unit['id']),0)
        self.assertNotEqual(result.get('waiting'),'inference_source_order','admitted at dispatch, it runs')
        context.assert_called_once()
        gate.assert_not_called()

    def test_already_queued_auxiliary_work_returns_to_durable_arbitration(self):
        _,work,_,_=self.fixture()
        with connect() as db:
            version=db.execute('SELECT version_id FROM units WHERE id=%s',(work,)).fetchone()['version_id']
            unit=self.unit(db,version,'map_calibration');self.queue(db,unit)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
        with (patch('rockingest_engine.source_inference_order.blocked',return_value=True),
              patch('rockingest_engine.source_context.bind_cited_context',side_effect=AssertionError('Waiting work reached context')),
              patch.object(workflows,'perform',side_effect=AssertionError('Waiting work reached provider')),
              patch.object(workflows,'schedule_next')):
            result=workflows.attempt_unit(str(unit['id']),0)
        self.assertEqual(result['waiting'],'inference_source_order')
        self.assertGreaterEqual(result['retryAfter'],60)
        with connect() as db:
            waiting=db.execute('SELECT * FROM units WHERE id=%s',(unit['id'],)).fetchone()
            self.assertIsNone(waiting['receipt'])
            self.assertEqual(waiting['workflow_id'],'retry:'+str(unit['id'])+':1')
            self.assertEqual(waiting['input'],unit['input'])
            self.assertIsNone(waiting['last_execution_error'])


if __name__=='__main__': unittest.main()
