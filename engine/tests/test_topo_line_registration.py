"""A rejected computational trace can reuse source geometry, never approval."""
import copy
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_topos, climb_topo_review as steps
from rockingest_engine.db import add_unit,connect
from test_climb_topo_review import TopoReviewStepsTests


class LineRegistrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): TopoReviewStepsTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): TopoReviewStepsTests.tearDownClass.__func__(cls)

    def fixture(self):
        f,original,_=TopoReviewStepsTests.fixture(self,staged=True)
        source=[{'subjectId':f['subject'],'label':'10','points':[{'x':.5,'y':.8},{'x':.5,'y':.2}]}]
        detoured=[{**source[0],'points':[source[0]['points'][0],{'x':.55,'y':.5},source[0]['points'][1]]}]
        root=climb_topos.key(original['input']['assetId'],source)
        data={k:copy.deepcopy(v) for k,v in original['input'].items() if k not in ('result','cleanupId','images','topoVerification')}
        data.update(lines=source,cleanupRootKey=root,repairRound=2)
        result={**original['input']['result'],'lines':detoured,'lineTracingRecipe':'printed-ink-pixel-v2'}
        with connect() as db:
            cleanup=add_unit(db,f['version'],'climb_topo_cleanup',root,data)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(result),cleanup))
            data=steps.input_for({**data,'cleanupId':str(cleanup),'result':result,'images':original['input']['images']},root)
            identifier=add_unit(db,f['version'],'climb_topo_verify',root,data)
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
        values=[{'assetId':data['assetId'],'kind':'PHOTO','subjectId':f['subject'],
                 'sourcePages':[1],'photographEstablished':True,'drawings':[{'label':'10','points':source[0]['points']}]}]
        verdict={'outcome':'UNRESOLVED','linesRegistered':False,'rockPhotograph':True,
                 'reason':'Synthetic cleaned photograph is intact; computational line detours around its badge.',
                 'provider':{'attemptId':'synthetic'}}
        return f,unit,values,verdict

    def test_rejected_computational_trace_reuses_pixels_and_requires_a_new_review(self):
        f,unit,values,verdict=self.fixture()
        with connect() as db:
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(verdict),unit['id']))
            before=db.execute('SELECT * FROM units WHERE id=%s',(unit['id'],)).fetchone()
            climb_topos.plan(db,f['version'],values)
            fresh=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input?'sourceLineRegistration'",(f['version'],)).fetchone()
            self.assertIsNotNone(fresh,'A rejected software-generated detour must not reopen source interpretation')
            from rockingest_engine import topo_line_registration as registration
            result=registration.result(db,fresh)
            self.assertEqual(result['lines'],unit['input']['lines'])
            self.assertEqual(result['imageBlob'],unit['input']['result']['imageBlob'])
            self.assertEqual(result['imageSha256'],unit['input']['result']['imageSha256'])
            self.assertEqual(fresh['input']['repairRound'],2,'Restoring reviewed geometry cannot renew inpainting allowance')
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(unit['id'],)).fetchone(),before)
            climb_topos.plan(db,f['version'],values)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND input?'sourceLineRegistration'",(f['version'],)).fetchone()['n'],1)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(result),fresh['id']))
            data=steps.input_for({**fresh['input'],'cleanupId':str(fresh['id']),'result':result,
                'images':[fresh['input']['imageBlob'],result['imageBlob']]},unit['input_key'],fresh['input_key'])
            verified=add_unit(db,f['version'],'climb_topo_verify',fresh['input_key'],data)
            current=db.execute('SELECT * FROM units WHERE id=%s',(verified,)).fetchone()
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
            climb_topos.commit(db,current,{**verdict,'outcome':'CLEANED','linesRegistered':True})
            accepted=climb_topos.prepared(db,f['version'],values)[data['assetId']]
            self.assertEqual(accepted['lines'],unit['input']['lines'])
            self.assertEqual(accepted['preparation']['verificationId'],str(verified))
            self.assertEqual(accepted['preparation']['cleanupId'],str(fresh['id']))
            db.rollback()

    def test_current_rejection_routes_to_registration_before_reopening_source_facts(self):
        f,unit,_,verdict=self.fixture()
        with connect() as db, patch('rockingest_engine.climb_recovery.recheck_photo') as reopen:
            climb_topos.commit(db,unit,verdict)
            reopen.assert_not_called()
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND input?'sourceLineRegistration'",(f['version'],)).fetchone())
            db.rollback()

    def test_source_failure_wrong_photo_and_repeated_recovery_stay_unresolved(self):
        from rockingest_engine import topo_line_registration as registration
        from rockingest_engine import topo_cleanup_recovery as recovery
        _,unit,_,verdict=self.fixture()
        with patch.object(registration,'add_unit') as add:
            unchanged=copy.deepcopy(unit)
            unchanged['input']['result']['lines']=unchanged['input']['lines']
            self.assertIsNone(registration.queue(None,unchanged,verdict))
            self.assertIsNone(registration.queue(None,unit,{**verdict,'rockPhotograph':False}))
            restored=copy.deepcopy(unit)
            restored['input']['lineRegistrationPolicy']=registration.POLICY
            restored['input']['result']['lineTracingRecipe']=registration.POLICY
            self.assertIsNone(registration.queue(None,restored,verdict))
            self.assertIsNone(recovery.queue(None,restored,verdict))
            add.assert_not_called()
        with connect() as db, patch('rockingest_engine.climb_recovery.recheck_photo') as reopen:
            restored['input']['result']=unit['input']['result']
            climb_topos.commit(db,restored,verdict)
            reopen.assert_called_once()
            db.rollback()

    def test_retained_photo_and_source_geometry_cannot_be_substituted(self):
        from rockingest_engine import topo_line_registration as registration
        f,unit,_,verdict=self.fixture()
        with connect() as db:
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(verdict),unit['id']))
            registration.queue(db,unit,verdict)
            fresh=db.execute("SELECT * FROM units WHERE version_id=%s AND input?'sourceLineRegistration'",(f['version'],)).fetchone()
            for field,value in [('lines',[]),('imageBlob','0'*64),('repairRound',0)]:
                with self.subTest(field=field):
                    altered=copy.deepcopy(fresh);altered['input'][field]=value
                    with self.assertRaisesRegex(ValueError,'registration_binding'):
                        registration.result(db,altered)
            altered=copy.deepcopy(unit);altered['input']['result']['imageBlob']='0'*64
            with self.assertRaisesRegex(ValueError,'registration_binding'):
                registration.queue(db,altered,verdict)
            db.rollback()

    def test_later_ink_repair_preserves_geometry_and_does_not_reuse_old_pixels(self):
        import numpy as np
        from rockingest_engine import topo_line_registration as registration
        from rockingest_engine import topo_cleanup_recovery as recovery,topo_repair
        from test_topo_cleanup_recovery import region
        _,unit,_,verdict=self.fixture()
        unit['input'].update(lineRegistrationPolicy=registration.POLICY,
                             sourceLineRegistration={'policy':registration.POLICY},repairRound=1)
        with patch.object(recovery,'add_unit') as add:
            status=recovery.queue(None,unit,{**verdict,'linesRegistered':True,'remainingInk':[region()]})
            self.assertEqual(status,'queued')
            data=add.call_args.args[4]
        self.assertNotIn('sourceLineRegistration',data)
        self.assertEqual(data['lineRegistrationPolicy'],registration.POLICY)
        self.assertEqual(data['repairRound'],2)
        with patch.object(topo_repair,'ink_mask',side_effect=lambda rgb,lines:np.ones(rgb.shape[:2],dtype='uint8')), \
             patch.object(topo_repair,'follow_ink') as follow, \
             patch.object(topo_repair,'_session'), \
             patch.object(topo_repair,'paint_out',side_effect=lambda session,rgb,*args:rgb) as paint, \
             patch.object(topo_repair,'clear_leftovers',side_effect=lambda session,rgb,fixed,*args:fixed), \
             patch.object(topo_repair,'display_photo',side_effect=lambda data:data):
            result=climb_topos.clean(data,None,lambda:None)
        follow.assert_not_called();paint.assert_called_once()
        self.assertEqual(result['lines'],unit['input']['lines'])
        self.assertEqual(result['lineTracingRecipe'],registration.POLICY)
