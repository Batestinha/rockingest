"""A checkpoint is scheduling state, never source-review authority."""
import unittest
from unittest.mock import MagicMock

from rockingest_engine import climb_plan_checkpoint as checkpoint
from test_climb_context_work import fixture


class CheckpointSafety(unittest.TestCase):
    def test_unfinished_or_rejected_context_cannot_resume_the_plan(self):
        packet,graph,context=fixture()
        unit={'input':{'climbContext':context,checkpoint.KEY:{'policy':checkpoint.POLICY,'workId':'old'}}}
        accepted={'entity:3':'accepted','entity:c':'accepted'}
        for checks,issues,plan in [({'entity:3':'accepted'},[],None),
                ({**accepted,'entity:c':'rejected'},[],None),
                (accepted,[{'target':'entity:c'}],None),
                (accepted,[{'target':'graph'}],None),
                (accepted,[],[{'targets':['entity:3']}])]:
            with self.subTest(checks=checks,issues=issues,plan=plan):
                db=MagicMock()
                self.assertFalse(checkpoint.resume(db,{},graph,packet,
                    {'input':{**unit['input'],'repairPlan':plan}},checks,issues))
                db.execute.assert_not_called()

    def test_unversioned_continuation_cannot_schedule_work(self):
        packet,graph,context=fixture();db=MagicMock()
        self.assertFalse(checkpoint.resume(db,{},graph,packet,{'input':{
            'climbContext':context,checkpoint.KEY:{'policy':'unknown','workId':'old'}}},{},[]))
        db.execute.assert_not_called()
