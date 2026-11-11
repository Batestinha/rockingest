import json
from pathlib import Path
import unittest

from rockingest_engine import semantics
from rockingest_engine.db import uid


def page(number):
    return next(p for p in json.loads(Path(__file__).with_name('fixtures').joinpath('baia-context.json').read_text()) if p['number'] == number)


def field(name, value, quote, number=12):
    return dict(field=name, sourceField='', value=value, pageNumber=number, quote=quote, uncertain=False, note='')


def entity(ref, kind, name, label, parent, quote, number=12, facts=()):
    return dict(ref=ref, kind=kind, name=name, label=label, parentRef=parent,
                citation=dict(pageNumber=number, quote=quote), facts=list(facts))


def boulder_s():
    text = page(12)['text']
    logical = text[text.index('5. Logical'):text.index('6. Traseiro')].strip()
    traseiro = text[text.index('6. Traseiro'):].strip()
    return {'entities': [
        entity('s', 'boulder', 'Boulder S', 'S', None, 'Boulder S'),
        entity('five', 'problem', 'Logical Progression', '5', 's', logical, facts=[
            field('grade', '6a+', logical), field('description', logical.split('**', 1)[1].strip(), logical)]),
        entity('six', 'problem', 'Traseiro', '6', 's', traseiro, facts=[
            field('grade', 'V', traseiro), field('description', traseiro.split('*', 1)[1].strip(), traseiro)])]}


class MeaningTests(unittest.TestCase):
    def test_web_image_attributes_need_image_evidence_but_context_and_text_work_do_not(self):
        from rockingest_engine.image_scope import validate
        raw=boulder_s()
        original=json.dumps(raw)
        scope={'evidenceScope':'image','webEvidence':'a'*64}
        with self.assertRaisesRegex(ValueError,'extraction_image_scope.*five facts\\[0\\].*grade'):
            validate(raw,scope)
        self.assertEqual(json.dumps(raw),original,'scope checks never rewrite provider evidence')
        validate(raw,{'evidenceScope':'text','webEvidence':'a'*64})
        validate(raw,{'visualBounds':dict(x=0,y=0,width=1,height=1)})
        for item in raw['entities']:
            item['facts']=[]
        raw['entities'][1]['facts']=[{**field('topo_line','5','5'),
                                     'region':dict(x=.3,y=.4,width=.1,height=.2)}]
        validate(raw,scope)
        self.assertEqual(raw['entities'][1]['parentRef'],'s')
        validate({'entities':[]},scope)

    def test_photo_cannot_duplicate_an_area_by_including_its_column_heading(self):
        target=page(3)
        quote=target['text'][target['text'].index('3. Alicate'):target['text'].index('4. travessia')].strip()
        raw={'entities':[entity('area','area','BAÍA DO MEXILHOEIRO','',None,'AREA BAÍA DO MEXILHOEIRO',1),
            entity('c','boulder','Boulder C','C','area','Boulder C',3),
            entity('alicate','problem','Alicate de Crimpar','3','c',quote,3)]}
        established=semantics.compile_graph(raw,target,uid(),[page(1)])['entities']
        self.assertEqual(semantics.identity_conflicts({'entities':established},established),[])
        raw['entities'][0]['name']='AREA BAÍA DO MEXILHOEIRO'
        wrong=semantics.compile_graph(raw,target,uid(),[page(1)])
        issues=semantics.identity_conflicts(wrong,established)
        self.assertEqual(len(issues),3,'the incorrect root would duplicate the boulder and climb too')
        self.assertIn("name='BAÍA DO MEXILHOEIRO'",issues[0])
        self.assertNotEqual(wrong['entities'][2]['key'],established[2]['key'])

    def test_identity_repair_scope_includes_descendants_but_preserves_sibling_branches(self):
        def subject(key,parent,quote):
            return dict(key=key,parent_key=parent,kind='boulder',name=key,label='',path=[key],
                        citation=dict(pageId='map',pageNumber=2,sourceText=quote))
        # Children precede parents; repair scope cannot depend on list order.
        compiled={'entities':[subject('grandchild','child','Climb'),subject('child','wrong','B'),
            subject('sibling','root','Other boulder'),subject('wrong','root','Boulder B'),
            subject('root',None,'Area')]}
        original=json.dumps(compiled)
        established=[subject('right','root','Boulder B')]
        scope=semantics.identity_repair_scope(compiled,established)
        self.assertEqual(scope['subjectKeys'],['child','grandchild','wrong'])
        self.assertEqual(scope['issues'],semantics.identity_conflicts(compiled,established))
        self.assertEqual(len(scope['issues']),1)
        self.assertEqual(json.dumps(compiled),original)
        # Ambiguous repeated headings do not justify changing either identity.
        established.append(subject('also-right','root','Boulder B'))
        self.assertEqual(semantics.identity_repair_scope(compiled,established),{'issues':[],'subjectKeys':[]})

    def test_repeated_container_heading_requires_the_same_printed_label_across_pages(self):
        def subject(key,label,parent,page,quote):
            return dict(key=key,kind='sector',name='Bloco Superior',label=label,path=[parent,'sector:'+key],
                parent_key=parent,citation=dict(pageId=str(page),pageNumber=page,sourceText=quote))
        candidate=subject('unlabelled','','espinhaco',20,'Sub Sector Bloco Superior')
        known=subject('b','B','espinhaco',4,'B / Bloco Superior')
        scope=semantics.identity_repair_scope({'entities':[candidate]},[candidate,known])
        self.assertEqual(scope['subjectKeys'],['unlabelled'])
        self.assertIn('page 4',scope['issues'][0])
        self.assertEqual(semantics.identity_matches({'entities':[candidate]},[known])[candidate['key']],known)
        for other in (subject('b','B','other-area',4,'B / Bloco Superior'),
                      subject('none','','espinhaco',4,'Bloco Superior')):
            self.assertEqual(semantics.identity_conflicts({'entities':[candidate]},[other]),[])
        ambiguous=[known,subject('c','C','espinhaco',5,'C / Bloco Superior')]
        self.assertEqual(semantics.identity_conflicts({'entities':[candidate]},ambiguous),[])
        labelled=subject('c','C','espinhaco',20,'C / Bloco Superior')
        self.assertEqual(semantics.identity_conflicts({'entities':[labelled]},[known]),[])

    def test_visual_tiles_preserve_climbs_and_parent_identity_across_a_half_pixel_boundary(self):
        source={**page(12),'image_blob':'a'*64}
        raw=boulder_s()
        for item,value,x,width,kind in [(raw['entities'][0],'S',.43,.04,'map_position'),
                                       (raw['entities'][1],'5',.49,.01881,'topo_line'),
                                       (raw['entities'][2],'6',.59,.02,'topo_line')]:
            item['facts']=[{**field(kind,value,value),'region':dict(x=x,y=.4,width=width,height=.02)}]
        original=json.dumps(raw)
        compiled=semantics.compile_graph(raw,source,uid())
        right,removed=semantics.scope_visual_candidate(raw,12,dict(x=.5,y=0,width=.5,height=1))
        left,_=semantics.scope_visual_candidate(raw,12,dict(x=0,y=0,width=.5,height=1))
        self.assertEqual(removed,2)
        self.assertEqual([item['ref'] for item in right['entities']],['s','six'])
        self.assertEqual(right['entities'][0]['facts'],[],'the parent remains as identity context')
        self.assertEqual(json.dumps(raw),original,'raw provider evidence is immutable')
        partitions=[semantics.compile_graph(part,source,uid()) for part in (left,right)]
        lines=[fact for part in partitions for fact in part['facts'] if fact['field']=='topo_line']
        expected=[fact for fact in compiled['facts'] if fact['field']=='topo_line']
        self.assertEqual({fact['fact_sha256'] for fact in lines},{fact['fact_sha256'] for fact in expected})
        self.assertEqual(len(lines),2,'tiling does not lose or duplicate the two climbs')
        self.assertEqual(partitions[1]['entities'][1]['parent_key'],compiled['entities'][0]['key'])

    def test_overview_has_area_references_to_detail_entities_without_overview_climb_facts(self):
        target=page(1)
        detail={'entities':[entity('area','area','BAÍA DO MEXILHOEIRO','',None,'AREA BAÍA DO MEXILHOEIRO',1),
                            entity('j','boulder','Bikini','J','area','Boulder J - Bikini',6),
                            entity('bikini','problem','Bikini','3','j','3. Bikini - 6b ***',6)],
                'references':[dict(ownerRef='area',targetRef='bikini',citation=dict(pageNumber=1,quote='Bikini 6b',region=None),uncertain=False,note='')]}
        result=semantics.compile_graph(detail,target,uid(),[page(6)],overview=True)
        reference=next(f for f in result['facts'] if f['field']=='climb_reference')
        original=semantics.compile_graph({'entities':detail['entities']},page(6),uid(),[target])
        self.assertEqual(reference['value']['subjectKey'],original['entities'][2]['key'])
        self.assertEqual(reference['citation']['locator']['contextCitations'][0]['pageNumber'],6)
        self.assertFalse(any(f['subject_kind']=='problem' and f['page_id']==target['id'] for f in result['facts']))
        invalid={'entities':[entity('climb','problem','Bikini','',None,'Bikini 6b',1)]}
        with self.assertRaisesRegex(ValueError,'overview_requires_climb_references_not_climb_facts'):
            semantics.compile_graph(invalid,page(1),uid(),overview=True)

    def test_alicate_photo_line_three_uses_the_same_boulder_c_climb_identity(self):
        source={**page(3),'image_blob':'a'*64}
        quote=source['text'][source['text'].index('3. Alicate'):source['text'].index('4. travessia')].strip()
        entities=[entity('c','boulder','Boulder C','C',None,'Boulder C',3),
                  entity('alicate','problem','Alicate de Crimpar','3','c',quote,3)]
        text_result=semantics.compile_graph({'entities':entities},source,uid())
        entities[1]['facts']=[{**field('topo_line','3','3',3),'region':dict(x=.40,y=.72,width=.07,height=.18)}]
        result=semantics.compile_graph({'entities':entities},source,uid())
        line=next(f for f in result['facts'] if f['field']=='topo_line')
        self.assertEqual(line['subject_key'],text_result['entities'][1]['key'])
        self.assertEqual(line['citation']['locator']['subject']['parent_key'],text_result['entities'][0]['key'])
        self.assertEqual(line['citation']['locator']['region'],entities[1]['facts'][0]['region'])

    def test_map_feature_without_native_text_binds_image_region_and_existing_boulder(self):
        target = {**page(2), 'image_blob': 'a'*64, 'sha256': 'a'*64}
        raw = {'entities': [entity('j', 'boulder', 'Bikini', 'J', None,
                                  'Boulder J - Bikini', number=6, facts=[
            {**field('map_position', 'J', 'J', number=2),
             'region': dict(x=.50, y=.30, width=.065, height=.04)}])]}
        result = semantics.compile_graph(raw, target, uid(), [page(6)])
        existing = semantics.compile_graph({'entities': [entity('j', 'boulder', 'Bikini', 'J', None,
                                          'Boulder J - Bikini', number=6)]}, page(6), uid())
        feature = next(f for f in result['facts'] if f['field'] == 'map_position')
        self.assertEqual(feature['subject_key'], existing['entities'][0]['key'])
        self.assertEqual(feature['citation']['pageNumber'], 2)
        self.assertEqual(feature['citation']['locator']['imageSha256'], 'a'*64)
        self.assertEqual(feature['citation']['locator']['contextCitations'][0]['pageNumber'], 6)
        raw['entities'][0]['facts'][0]['region']['x'] = .55
        changed = next(f for f in semantics.compile_graph(raw, target, uid(), [page(6)])['facts'] if f['field'] == 'map_position')
        self.assertNotEqual(feature['evidence_sha256'], changed['evidence_sha256'])

    def test_visual_citation_requires_an_image_and_bounded_region(self):
        target = {**page(2), 'image_blob': 'a'*64}
        for region in [dict(x=.9,y=.1,width=.2,height=.1),dict(x=0,y=0,width=1,height=1),dict(x=0,y=0,width=0,height=.1)]:
            with self.subTest(region=region), self.assertRaisesRegex(ValueError, 'extraction_invalid_visual_region'):
                semantics.citation(target, 'A', region)
        with self.assertRaisesRegex(ValueError, 'extraction_visual_evidence_missing'):
            semantics.citation({**target,'image_blob':None}, 'A', dict(x=.4,y=.4,width=.1,height=.1))
        with self.assertRaisesRegex(ValueError, 'extraction_quote_not_in_evidence'):
            semantics.citation(target, 'Roulote Hot Dogs')

    def test_source_table_labels_keep_distinct_meanings_and_multiple_hazards(self):
        source = page(1)
        attributes = []
        for label, value in [('WALKING TIME', '3 minutes from the parking'), ('DRYING TIME', '2 days'), ('Nº OF BOULDERS', '135')]:
            attributes.append({**field('source_attribute', value, label + ' ' + value, 1), 'sourceField': label})
        hazards = ['Beware that the conditions of the surrounding cliffs are instable and some boulder \r\nlandings get submerged on high tide.',
                   'Don’t use iron brushes here.']
        attributes.extend(field('hazard', value, value, 1) for value in hazards)
        raw = {'entities': [entity('area', 'area', 'BAÍA DO MEXILHOEIRO', '', None, 'AREA BAÍA DO MEXILHOEIRO', 1, attributes)]}
        facts = semantics.compile_graph(raw, source, uid())['facts']
        self.assertEqual({f['citation']['locator'].get('sourceField'): f['value'] for f in facts if f['field'].startswith('source_')},
                         {'WALKING TIME': '3 minutes from the parking', 'DRYING TIME': '2 days', 'Nº OF BOULDERS': '135'})
        self.assertEqual(len([f for f in facts if f['field'] == 'hazard']), 2)
        self.assertEqual(len({f['id'] for f in facts}), len(facts))
        raw['entities'][0]['facts'][0]['sourceField'] = 'Made up label'
        with self.assertRaisesRegex(ValueError, 'extraction_field_not_in_quote.*area'):
            semantics.compile_graph(raw, source, uid())

    def test_boulder_s_contains_distinct_numbered_climbs_and_complete_qualification(self):
        result = semantics.compile_graph(boulder_s(), page(12), uid())
        boulder, logical, traseiro = result['entities']
        self.assertEqual([e['kind'] for e in result['entities']], ['boulder', 'problem', 'problem'])
        self.assertEqual([e['parent_key'] for e in (logical, traseiro)], [boulder['key'], boulder['key']])
        self.assertEqual([e['label'] for e in (logical, traseiro)], ['5', '6'])
        description = next(f for f in result['facts'] if f['subject_key'] == logical['key'] and f['field'] == 'description')
        self.assertIn("start can't be done", description['value'])
        self.assertIn('on the base.', description['value'])
        relationship = next(f for f in result['facts'] if f['subject_key'] == logical['key'] and f['field'] == 'parent')
        self.assertEqual(relationship['value']['subjectKey'], boulder['key'])
        self.assertEqual(relationship['citation']['locator']['contextCitations'][-1]['sourceText'], 'Boulder S')
        self.assertEqual(description['citation']['locator']['subject']['parent_key'], boulder['key'])

    def test_continued_boulder_heading_keeps_identity_and_context_evidence(self):
        previous = {'entities': [entity('s', 'boulder', 'Boulder S - Muro dos Fetiches', 'S', None,
                                        'Boulder S - Muro dos Fetiches', number=11)]}
        first = semantics.compile_graph(previous, page(11), uid())['entities'][0]
        current = boulder_s()
        current['entities'][0] = previous['entities'][0]
        result = semantics.compile_graph(current, page(12), uid(), [page(11)])
        self.assertEqual(result['entities'][0]['key'], first['key'])
        relation = next(f for f in result['facts'] if f['field'] == 'parent')
        self.assertEqual(relation['citation']['locator']['contextCitations'][-1]['pageNumber'], 11)

    def test_same_name_different_printed_numbers_are_not_merged(self):
        text = page(20)['text']
        raw = {'entities': [entity('h', 'boulder', 'Boulder H’ - Hipertensão', 'H’', None, 'Boulder H’ - Hipertensão', number=20)]}
        for label, end in [('5', '6. Impulso'), ('6', '7. Into')]:
            quote = text[text.index(label + '. Impulso'):text.index(end)].strip()
            raw['entities'].append(entity(label, 'problem', 'Impulso Cardíaco', label, 'h', quote, number=20,
                                           facts=[field('description', quote.split('**', 1)[1].strip(), quote, number=20)]))
        result = semantics.compile_graph(raw, page(20), uid())
        children = [e for e in result['entities'] if e['kind'] == 'problem']
        self.assertEqual(len({e['key'] for e in children}), 2)
        self.assertEqual(children[0]['parent_key'], children[1]['parent_key'])

    def test_cabo_repeated_number_four_keeps_different_named_problems(self):
        source = next(p for p in json.loads(Path(__file__).with_name('fixtures').joinpath('cabo-context.json').read_text()) if p['number'] == 1)
        raw = {'entities': [entity('abano', 'boulder', 'Boulder do Abano', '', None, 'Boulder do Abano', number=1)]}
        for name, grade in [('Dune', '7A+/7B'), ('Muay Thai', '7C'), ('Cross Fit', '7C')]:
            quote = '4\n' + name + '\n' + grade
            raw['entities'].append(entity(name, 'problem', name, '4', 'abano', quote, number=1,
                                         facts=[field('grade', grade, quote, number=1)]))
        result = semantics.compile_graph(raw, source, uid())
        children = [e for e in result['entities'] if e['kind'] == 'problem']
        self.assertEqual(len({e['key'] for e in children}),3)
        self.assertEqual({e['label'] for e in children},{'4'})
        self.assertEqual(len({e['parent_key'] for e in children}),1)

    def test_unnamed_entry_has_identity_without_inventing_a_name_or_grade(self):
        text = page(3)['text']
        quote = text[text.index('1. xxxx'):text.index('2. xxx')].strip()
        raw = {'entities': [entity('a', 'boulder', 'Boulder A', 'A', None, 'Boulder A', number=3),
                            entity('one', 'problem', '', '1', 'a', quote, number=3)]}
        result = semantics.compile_graph(raw, page(3), uid())
        child = result['entities'][1]
        self.assertEqual(child['name'], 'Problem 1')
        self.assertEqual({f['field'] for f in result['facts'] if f['subject_key'] == child['key']}, {'source_label', 'parent'})
        raw['entities'][1]['name'] = 'xxxx'
        with self.assertRaisesRegex(ValueError, 'extraction_invalid_identity'):
            semantics.compile_graph(raw, page(3), uid())

    def test_dangling_cyclic_or_climb_as_parent_relationships_fail(self):
        for parent in ['missing', 'five', 'six']:
            raw = boulder_s()
            raw['entities'][1]['parentRef'] = parent
            with self.subTest(parent=parent), self.assertRaisesRegex(ValueError, 'extraction_invalid_(parent|containment)'):
                semantics.compile_graph(raw, page(12), uid())

    def test_grade_on_physical_boulder_is_not_reviewable(self):
        raw = boulder_s()
        raw['entities'][1]['kind'] = 'boulder'
        raw['entities'][1]['parentRef'] = None
        with self.assertRaisesRegex(ValueError, 'extraction_grade_on_container'):
            semantics.compile_graph(raw, page(12), uid())

    def test_changing_parent_changes_identity_and_the_bound_evidence(self):
        first = semantics.compile_graph(boulder_s(), page(12), uid())
        raw = boulder_s()
        raw['entities'][1]['parentRef'] = None
        second = semantics.compile_graph(raw, page(12), uid())
        a = next(f for f in first['facts'] if f['subject_name'] == 'Logical Progression' and f['field'] == 'grade')
        b = next(f for f in second['facts'] if f['subject_name'] == 'Logical Progression' and f['field'] == 'grade')
        self.assertNotEqual(a['subject_key'], b['subject_key'])
        self.assertNotEqual(a['evidence_sha256'], b['evidence_sha256'])
        self.assertNotEqual(a['fact_sha256'], b['fact_sha256'])


class RopedSourceMeaning(unittest.TestCase):
    def test_preserves_cliff_route_pitch_original_grade_and_uncertainty(self):
        text = 'West sector. Granite cliff. Trad Line, 5.10d YDS, trad, 100 ft, gear cams. Pitch One, 5.9 YDS. Two pitches.'
        source = dict(id=uid(), version_id=uid(), number=1, sha256='a'*64, text=text)
        raw = {'entities': [
            entity('s', 'sector', 'West sector', '', None, 'West sector', 1),
            entity('c', 'cliff', 'Granite cliff', '', 's', 'Granite cliff', 1),
            entity('r', 'route', 'Trad Line', '', 'c', 'Trad Line, 5.10d YDS, trad, 100 ft, gear cams.', 1, [
                field('grade', '5.10d', text, 1), field('grade_system', 'YDS', text, 1),
                field('discipline', 'trad', text, 1), {**field('length', '100 ft', text, 1), 'uncertain': True, 'note': 'Printed value is unclear'}]),
            entity('p', 'pitch', 'Pitch One', '', 'r', 'Pitch One, 5.9 YDS.', 1, [field('grade', '5.9', text, 1)])]}
        original = json.dumps(raw)
        compiled = semantics.compile_graph(raw, source, uid())
        self.assertEqual([e['kind'] for e in compiled['entities']], ['sector', 'cliff', 'route', 'pitch'])
        length = next(f for f in compiled['facts'] if f['field'] == 'length')
        self.assertEqual(length['value'], '100 ft')
        self.assertTrue(length['uncertain'])
        self.assertEqual(length['verification_note'], 'Printed value is unclear')
        self.assertEqual(next(f for f in compiled['facts'] if f['field'] == 'grade')['value'], '5.10d')
        self.assertEqual(json.dumps(raw), original)

    def test_cliff_overview_references_a_route_without_copying_its_grade(self):
        text = 'Granite cliff. Trad Line 5.10d.'
        source = dict(id=uid(), version_id=uid(), number=1, sha256='a'*64, text=text)
        raw = {'entities': [entity('c', 'cliff', 'Granite cliff', '', None, 'Granite cliff', 1),
                            entity('r', 'route', 'Trad Line', '', 'c', 'Trad Line 5.10d.', 2)],
               'references': [{'ownerRef': 'c', 'targetRef': 'r',
                   'citation': {'pageNumber': 1, 'quote': 'Trad Line 5.10d.', 'region': None}, 'uncertain': False, 'note': ''}]}
        result = semantics.compile_graph(raw, source, uid(), [{**source, 'id': uid(), 'number': 2}], overview=True)
        self.assertEqual([f['value']['name'] for f in result['facts'] if f['field'] == 'climb_reference'], ['Trad Line'])
        self.assertFalse(any(f['field'] == 'grade' for f in result['facts']))
