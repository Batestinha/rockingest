"""Generation preference is an experiment order, never fabricated quality."""
import unittest
from unittest.mock import patch
from rockingest_engine import model_roster as roster, model_learning, model_policy as policy
from rockingest_engine.db import digest


def choice(model,provider='openai'):
    return {'provider':provider,'model':model,'accessType':'subscription','reasoningSettings':{},'accountPreferences':[]}


class RosterTests(unittest.TestCase):
    def configuration(self,models):
        return {'connections':[{'provider':'openai','capabilities':{'modelCatalog':{'entries':[{'model':m} for m in models]}}}]}

    def test_current_stable_then_current_preview_then_older_generation(self):
        models=['gpt-6.1-sol','gpt-6.3-sol-preview','gpt-6.2-sol']
        ordered=roster.experiment_order([choice(m) for m in models],self.configuration(models),'reasoning')
        self.assertEqual([c['model'] for c in ordered],['gpt-6.2-sol','gpt-6.3-sol-preview','gpt-6.1-sol'])
        remaining=roster.experiment_order([choice(m) for m in models[:2]],self.configuration(models),'reasoning')
        self.assertEqual(remaining[0]['model'],'gpt-6.3-sol-preview','already tested current model must not make an old model current')

    def test_sensible_profiles_do_not_confuse_recent_fast_with_complex(self):
        models=['gpt-6-luna','gpt-6.2-sol']
        conf=self.configuration(models)
        self.assertEqual([c['model'] for c in roster.experiment_order([choice(m) for m in models],conf,'routine')],['gpt-6-luna'])
        self.assertEqual([c['model'] for c in roster.experiment_order([choice(m) for m in models],conf,'reasoning')],['gpt-6.2-sol'])
        self.assertEqual(roster.task_profile({'unit_kind':'parser_repair'}),'reasoning')
        self.assertEqual(roster.task_profile({'unit_kind':'climb_photo_check'}),'routine')
        self.assertEqual(roster.task_profile({}),'reasoning')

    def test_provider_turns_and_unknown_metadata(self):
        choices=[choice('gpt-6.2-sol'),choice('claude-sonnet-5-5','anthropic')]
        ordered=roster.experiment_order(choices,{},'reasoning',provider_turns={'anthropic':5})
        self.assertEqual(ordered[0]['provider'],'openai')
        unknown=roster.metadata('compatible','arbitrary-latest')
        self.assertEqual(unknown['releaseChannel'],'unknown')
        self.assertIsNone(unknown['generation'])

    def test_quality_first_newcomer_can_be_evaluated_without_prior_measurements(self):
        incumbent,new=choice('gpt-6.1-sol'),choice('gpt-6.2-sol')
        configuration={**self.configuration([incumbent['model'],new['model']]),'routing':{'tasks':{'topo_extraction':{
            'primary':incumbent,'fallbacks':[],'adaptive':{'enabled':True}}}}}
        class Result:
            def fetchone(self):return None
            def fetchall(self):return []
            def __iter__(self):return iter(())
        class DB:
            def execute(self,*_):return Result()
        key=next(str(i) for i in range(1000) if int(digest(str(i))[:16],16)%10==0)
        request={'work_id':key,'unit_id':key,'task':'topo_extraction','quality_first':True,
            'attempt':0,'route_offset':0,'needs_vision':True,'unit_kind':'understand'}
        with patch.object(policy,'candidate_pool',return_value=[incumbent,new]),\
             patch.object(model_learning.model_trials,'allowance',return_value=0),\
             patch.object(model_learning.model_history,'group',return_value='case'),\
             patch.object(model_learning.model_trials,'next_canary',return_value=None):
            model_learning.decorate(DB(),configuration,[request])
        self.assertEqual(request['_adaptive_choices'][0]['model'],new['model'])
        self.assertEqual(request['_adaptive']['profile'],'reasoning')
        self.assertEqual(request['_adaptive']['challenger'],policy.key(new))

    def test_repair_quality_credits_changed_targets_without_crediting_inherited_answers(self):
        import copy,json
        from unittest.mock import MagicMock
        from test_interpretation_v2 import sample
        from rockingest_engine import model_history,blobs
        packet,previous=sample();current=copy.deepcopy(previous)
        current['claims'][0]['value']='7A'
        row={'kind':'repair_interpretation','parent_blob':'previous','graph_blob':'current',
            'evidence_blob':'packet','author':'repair-attempt'}
        db=MagicMock();db.execute.return_value.fetchone.return_value=row
        values={'packet':packet,'previous':previous,'current':current};cache={}
        with patch.object(blobs,'read',side_effect=lambda key:json.dumps(values[key]).encode()):
            self.assertEqual(model_history.target_author(db,'revision','claim:'+current['claims'][0]['id'],cache),'repair-attempt')
            self.assertIsNone(model_history.target_author(db,'revision','entity:c',cache))
        db.execute.assert_called_once()
