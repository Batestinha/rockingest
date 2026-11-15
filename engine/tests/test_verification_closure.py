import copy
import itertools
import random
import unittest

from rockingest_engine.interpretation_publish import verification_closure


class VerificationClosureTests(unittest.TestCase):
    def entity(self, identifier, parent=None, anonymous=False):
        return {'id': identifier, 'kind': 'boulder' if anonymous else 'sector',
                'name': '' if anonymous else identifier, 'label': '', 'parentId': parent,
                'evidence': ['image'], 'definitionEvidence': ['image']}

    def feature(self, identifier, subjects=(), related=(), region=False, kind=None):
        return {'id': identifier, 'anchorId': 'image', 'kind': kind or ('annotation' if region else 'route_line'),
                'subjectIds': list(subjects), 'relatedFeatures': list(related),
                'geometry': {'type': 'box' if region else 'polyline',
                             'points': [{'x': .1, 'y': .1}, {'x': .2, 'y': .2}]}}

    def packet(self):
        return {'anchors': [{'id': 'image', 'kind': 'image'}], 'targets': ['image']}

    def graph(self, entities, features):
        return {'entities': entities, 'features': features, 'claims': [], 'coverage': []}

    def test_dense_reciprocal_links_do_not_enumerate_every_possible_path(self):
        names = ['line-'+str(i) for i in range(32)]
        graph = self.graph([self.entity('rock')], [self.feature(name, ['rock'], [n for n in names if n != name]) for name in names])
        calls = 0

        def accepted(target):
            nonlocal calls
            calls += 1
            if calls > 3000:
                raise AssertionError('Publication repeatedly walks already-checked paths')
            return True

        result = verification_closure(graph, self.packet(), accepted)
        self.assertEqual(result, {'entity:rock', *('feature:'+name for name in names)})
        self.assertLessEqual(calls, 2*(len(names)+1+len(names)*(len(names)-1)))

    def test_rejected_link_withholds_its_entire_dependent_component(self):
        graph = self.graph([self.entity('rock')], [self.feature('a', ['rock'], ['b']),
            self.feature('b', ['rock'], ['a', 'c']), self.feature('c', ['rock'], ['a']),
            self.feature('independent', ['rock'])])
        result = verification_closure(graph, self.packet(), lambda target: target != 'feature:c')
        self.assertEqual(result, {'entity:rock', 'feature:independent'})

    def test_anonymous_subject_needs_one_verified_region_with_its_full_dependencies(self):
        graph = self.graph([self.entity('area'), self.entity('rock', 'area', anonymous=True), self.entity('climb', 'rock')],
            [self.feature('bad-region', ['rock'], ['bad-line'], region=True),
             self.feature('good-region', ['rock'], region=True), self.feature('bad-line', ['climb'])])
        accepted = lambda target: target != 'feature:bad-line'
        result = verification_closure(graph, self.packet(), accepted)
        self.assertEqual(result, {'entity:area', 'entity:rock', 'entity:climb', 'feature:good-region'})
        graph['features'][1]['relatedFeatures'] = ['bad-region']
        self.assertEqual(verification_closure(graph, self.packet(), accepted), {'entity:area'})

    def test_no_region_or_missing_parent_cannot_become_anonymous_identity_authority(self):
        graph = self.graph([self.entity('rock', anonymous=True)], [self.feature('line', ['rock'])])
        self.assertEqual(verification_closure(graph, self.packet(), lambda _: True), set())
        graph['features'].append(self.feature('region', ['rock'], region=True))
        graph['entities'][0]['parentId'] = 'absent'
        self.assertEqual(verification_closure(graph, self.packet(), lambda _: True), set())

    def test_legend_and_symbol_require_their_accepted_source_coverage(self):
        graph = self.graph([self.entity('rock')], [self.feature('legend', ['rock'], kind='legend'),
            self.feature('symbol', ['rock'], ['legend'], kind='symbol'), self.feature('line', ['rock'], ['symbol'])])
        self.assertEqual(verification_closure(graph, self.packet(), lambda t: not t.startswith('coverage:')), {'entity:rock'})
        self.assertEqual(len(verification_closure(graph, self.packet(), lambda _: True)), 4)

    def test_global_rejection_withholds_every_record(self):
        graph = self.graph([self.entity('rock')], [self.feature('line', ['rock'])])
        self.assertEqual(verification_closure(graph, self.packet(), lambda _: False), set())

    def test_shared_photograph_does_not_wait_for_a_neighbouring_climb(self):
        from rockingest_engine.climb_context_work import targets
        rock=self.entity('rock');rock['kind']='boulder'
        first=self.entity('first','rock');first['kind']='problem'
        second=self.entity('second','rock');second['kind']='problem'
        graph=self.graph([rock,first,second],[
            self.feature('photo',['rock','first','second'],['line-first','line-second'],region=True,kind='rock_photo'),
            self.feature('line-first',['first'],['photo']),
            self.feature('line-second',['second'],['photo'])])
        accepted={'entity:rock','entity:first','feature:photo','feature:line-first'}
        self.assertEqual(verification_closure(graph,self.packet(),accepted.__contains__),accepted)
        self.assertEqual(targets(graph,self.packet(),{'targets':['feature:line-first']}),accepted)
        self.assertNotIn('entity:second',verification_closure(graph,self.packet(),accepted.__contains__))
        self.assertNotIn('feature:line-first',verification_closure(graph,self.packet(),
            (accepted-{'feature:photo'}).__contains__))

    def test_anonymous_text_identity_requires_independent_location_and_coverage_checks(self):
        rock=self.entity('rock',anonymous=True);rock.update(evidence=['text'],definitionEvidence=['text'])
        climb=self.entity('climb','rock');climb['kind']='problem'
        graph=self.graph([rock,climb],[])
        graph['claims']=[{'id':'where','subjectId':'rock','field':'location_description','value':'Beside the western stream',
                         'evidence':['text'],'featureId':None,'targetId':None}]
        packet={'anchors':[{'id':'text','kind':'text','text':'An unnamed rock beside the western stream.'}], 'targets':['text']}
        original=copy.deepcopy(graph)
        all_checks={'entity:rock','entity:climb','claim:where','coverage:text'}
        self.assertEqual(verification_closure(graph,packet,all_checks.__contains__),{'entity:rock','entity:climb','claim:where'})
        for missing in ('entity:rock','claim:where','coverage:text'):
            with self.subTest(missing=missing):
                checked=all_checks-{missing}
                self.assertEqual(verification_closure(graph,packet,checked.__contains__),set())
        self.assertEqual(graph,original)
        graph['claims'][0]['targetId']='absent'
        self.assertEqual(verification_closure(graph,packet,all_checks.__contains__),set())

    def test_rejected_whereabouts_does_not_erase_an_independent_verified_image_identity(self):
        graph=self.graph([self.entity('rock',anonymous=True)],[self.feature('region',['rock'],region=True)])
        graph['entities'][0]['evidence'].append('text');graph['entities'][0]['definitionEvidence'].append('text')
        graph['claims']=[{'id':'where','subjectId':'rock','field':'location_description','value':'By the stream',
                         'evidence':['text'],'featureId':None,'targetId':None}]
        packet=self.packet();packet['anchors'].append({'id':'text','kind':'text'});packet['targets'].append('text')
        self.assertEqual(verification_closure(graph,packet,lambda t:t!='claim:where'),{'entity:rock','feature:region'})

    def test_long_parent_chain_propagates_rejection_without_python_recursion(self):
        graph = self.graph([self.entity(str(i), str(i-1) if i else None) for i in range(2000)], [])
        self.assertEqual(verification_closure(graph, self.packet(), lambda t: t != 'entity:0'), set())

    def test_matches_independent_closed_subset_oracle_for_cyclic_and_or_graphs(self):
        generator = random.Random(48021)
        for case in range(120):
            entities = [self.entity('area'), self.entity('rock', 'area', anonymous=True), self.entity('climb', 'rock')]
            names = ['region-a', 'region-b', 'line-a', 'line-b']
            features = [self.feature(name, [generator.choice(['rock', 'climb'])],
                [other for other in names if generator.random() < .3], region=name.startswith('region')) for name in names]
            # Regions in this oracle always define the anonymous physical rock.
            features[0]['subjectIds'] = features[1]['subjectIds'] = ['rock']
            graph = self.graph(entities, features)
            nodes = ['entity:'+e['id'] for e in entities]+['feature:'+f['id'] for f in features]
            accepted = {target for target in nodes if generator.random() < .85}
            allowed = sorted(accepted); expected = set()
            for flags in itertools.product((False, True), repeat=len(allowed)):
                subset = {target for target, included in zip(allowed, flags) if included}
                valid = all('entity:'+e['id'] not in subset or (
                    (not e['parentId'] or 'entity:'+e['parentId'] in subset)
                    and (e['id'] != 'rock' or bool({'feature:region-a', 'feature:region-b'} & subset))) for e in entities)
                valid = valid and all('feature:'+f['id'] not in subset or (
                    all('entity:'+subject in subset for subject in f['subjectIds'])
                    and all('feature:'+other in subset for other in f['relatedFeatures'])) for f in features)
                if valid:
                    expected.update(subset)
            original = copy.deepcopy(graph)
            with self.subTest(case=case):
                self.assertEqual(verification_closure(graph, self.packet(), accepted.__contains__), expected)
                self.assertEqual(graph, original, 'Readiness cannot alter native source interpretations')
