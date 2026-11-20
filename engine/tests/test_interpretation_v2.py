import copy
import json
import queue
import threading
import time
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, interpretation as engine, knowledge as k, interpretation_evidence as evidence
from rockingest_engine.db import canonical,connect,digest,uid,add_unit
from rockingest_engine.interpretation_schedule import choose
from test_engine import PersistenceTests as DatabaseFixture


def sample():
    text='Boulder C. 3. Alicate de Crimpar - 6c+. Sit start from pinch and undercling and exit a bit to the left.'
    packet={'targets':['t1'],'anchors':[{'id':'t1','kind':'text','text':text,'pageId':uid(),'sourceSha256':'a'*64}],
            'identities':[],'recipe':k.RECIPE,'dependencyPolicy':k.DEPENDENCY_POLICY,
            'path':[],'title':'Test source','role':'source_page','language':'en'}
    graph={'entities':[
        {'id':'c','kind':'boulder','name':'Boulder C','label':'C','parentId':None,'existingKey':None,'evidence':['t1']},
        {'id':'3','kind':'problem','name':'Alicate de Crimpar','label':'3','parentId':'c','existingKey':None,'evidence':['t1']}],
        'claims':[{'id':'grade3','subjectId':'3','field':'grade','sourceField':'','value':'6c+','targetId':None,
            'evidence':['t1'],'featureId':None,'uncertain':False,'note':'','alternatives':[]}],
        'features':[],'coverage':[{'anchorId':'t1','classification':'represented','claimIds':['grade3'],'featureIds':[],
            'reason':'Physical boulder, numbered climb and printed grade.'}]}
    return packet,graph


class KnowledgeTests(unittest.TestCase):
    def test_named_guidebook_sector_and_its_rock_keep_distinct_identities_and_verification(self):
        from rockingest_engine.interpretation_publish import projected_identities,verification_closure
        packet,graph=sample();rock_key=uid()
        packet['anchors'][0]['text']='Synthetic guide: sector Needle is in North area of Coast region. The sector contains the Needle cliff and its route Ascent, 6c+.'
        base=graph['entities'][0]
        graph['entities']=[{**base,'id':ref,'kind':kind,'name':name,'label':'','parentId':parent,
                           'existingKey':rock_key if ref=='rock' else None,'definitionEvidence':['t1']}
                          for ref,kind,name,parent in [('region','region','Coast',None),
                            ('area','area','North','region'),('sector','sector','Needle','area'),
                            ('rock','cliff','Needle','sector'),('climb','route','Ascent','rock')]]
        graph['claims'][0]['subjectId']='climb'
        packet['identities']=[{'key':rock_key,'kind':'cliff','name':'Needle','label':'','parent_key':None,
                               'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1,'anchorId':'t1'}}]
        self.assertEqual(k.validate(graph,packet),[])
        projected=projected_identities({'id':uid(),'version_id':uid()},graph,packet)
        self.assertEqual(projected['rock']['key'],rock_key,'The physical rock keeps its established identity')
        self.assertNotEqual(projected['sector']['key'],rock_key)
        self.assertEqual(projected['rock']['parentKey'],projected['sector']['key'])
        self.assertEqual(projected['climb']['parentKey'],rock_key)
        verified=verification_closure(graph,packet,lambda target:target!='entity:sector')
        self.assertFalse({'entity:sector','entity:rock','entity:climb'}&verified,
                         'An unverified guidebook group cannot confer verified ancestry on its rock or climbs')
        graph['entities'][2]['existingKey']=rock_key
        self.assertIn('duplicate_existing_identity',{f['code'] for f in k.validate(graph,packet)},
                      'The guidebook sector cannot take the physical rock identity')

    def test_unnamed_rocks_and_climbs_accept_defining_textual_whereabouts_without_inventing_names(self):
        for kind in ('boulder','cliff','problem','route'):
            with self.subTest(kind=kind):
                packet,graph=sample();entity=graph['entities'][0]
                packet['anchors'][0]['text']='The unnamed rock and its unnamed climb are at the western face beside the stream.'
                entity.update(kind=kind,name='',label='',definitionEvidence=['t1'])
                graph['entities']=[entity]
                graph['claims'][0].update(id='where',subjectId='c',field='location_description',value='At the western face beside the stream')
                graph['coverage'][0]['claimIds']=['where']
                self.assertEqual(k.validate(graph,packet),[])
                original=copy.deepcopy(graph)
                from rockingest_engine.interpretation_publish import projected_identities
                row={'id':uid(),'version_id':uid()};first=projected_identities(row,graph,packet)['c']['key']
                self.assertEqual(projected_identities(row,graph,packet)['c']['key'],first)
                self.assertNotEqual(projected_identities({**row,'id':uid()},graph,packet)['c']['key'],first)
                graph['entities'].append({**entity,'id':'other'})
                graph['claims'].append({**graph['claims'][0],'id':'other-where','subjectId':'other'})
                other=projected_identities(row,graph,packet)['other']['key']
                self.assertNotEqual(first,other,'Vague shared whereabouts do not merge two source entries')
                self.assertEqual(original['entities'][0]['name'],'')

    def test_unnamed_text_identity_rejects_context_only_unlocated_or_other_subject_claims(self):
        packet,graph=sample();entity=graph['entities'][0]
        packet['anchors'][0]['text']='The unnamed rock is at the western face beside the stream.'
        entity.update(name='',label='',definitionEvidence=['t1']);claim=graph['claims'][0]
        claim.update(subjectId='c',field='location_description',value='At the western face beside the stream')
        def invalid():return any(f['target']=='entity:c' and f['code']=='invalid_identity' for f in k.validate(graph,packet))
        self.assertFalse(invalid())
        for target,field,value in [(claim,'value','unknown'),(claim,'value',None),(claim,'field','description'),
                                   (claim,'subjectId','3'),(entity,'definitionEvidence',[]),(packet,'targets',[])]:
            with self.subTest(field=field,value=value):
                old=target[field];target[field]=value;self.assertTrue(invalid());target[field]=old

    def test_climbs_cannot_bypass_their_physical_rock_in_source_interpretations(self):
        # Either kind of rock holds either kind of climb, as the owner's RockSuite v2 model accepts.
        parents={'problem':('boulder','cliff'),'route':('boulder','cliff'),'pitch':('route',),
                 'boulder':('sector',),'cliff':('sector',)}
        for kind,allowed in parents.items():
            for parent_kind in ('region','area','sector','boulder','cliff','route','pitch','problem'):
                with self.subTest(kind=kind,parent_kind=parent_kind):
                    packet,graph=sample()
                    graph['entities'][0]['kind']=parent_kind
                    graph['entities'][1]['kind']=kind
                    invalid=any(i['code']=='invalid_containment' for i in k.validate(graph,packet))
                    self.assertEqual(invalid,parent_kind not in allowed)
            packet,graph=sample();graph['entities'][1].update(kind=kind,parentId=None)
            self.assertFalse(any(i['code']=='invalid_containment' for i in k.validate(graph,packet)))

    def test_containers_use_the_owner_levels_before_publication(self):
        packet,graph=sample()
        for kind,parent_kind in [('sector','sector'),('sector','region'),('area','area'),('region','region')]:
            with self.subTest(kind=kind,parent_kind=parent_kind):
                graph['entities'][0]['kind']=parent_kind
                graph['entities'][1]['kind']=kind
                issues=k.validate(graph,packet)
                self.assertTrue(any(i['code']=='invalid_containment' for i in issues))
        graph['entities'][0]['kind']='area';graph['entities'][1]['kind']='sector'
        self.assertFalse(any(i['code']=='invalid_containment' for i in k.validate(graph,packet)))

    def test_implicit_and_explicit_own_keys_project_to_the_same_subjects(self):
        from rockingest_engine.interpretation_publish import projected_identities
        packet,graph=sample();row={'id':uid(),'version_id':uid()};original=copy.deepcopy(graph)
        implicit=projected_identities(row,graph,packet)
        graph['entities'][1]['existingKey']=implicit['3']['key']
        self.assertEqual(projected_identities(row,graph,packet),implicit)
        self.assertEqual(original['entities'][1]['existingKey'],None)
        graph['entities'][1]['existingKey']='independently-supported-other-key'
        self.assertNotEqual(projected_identities(row,graph,packet)['3']['key'],implicit['3']['key'])
        self.assertEqual(implicit['3']['parentKey'],implicit['c']['key'])

    def test_subject_projection_preserves_unparented_and_anonymous_source_scopes(self):
        from rockingest_engine.interpretation_publish import projected_identities
        packet,graph=sample();row={'id':uid(),'version_id':uid()}
        graph['entities'][1]['parentId']=None
        first=projected_identities(row,graph,packet)
        other=projected_identities({**row,'id':uid()},graph,packet)
        self.assertNotEqual(first['3']['key'],other['3']['key'])
        graph['entities'][0].update(name='',label='',evidence=['photo'],definitionEvidence=['photo'])
        packet['anchors'].append({'id':'photo','kind':'image','pageId':uid()});packet['targets'].append('photo')
        graph['features'].append({'id':'rock','anchorId':'photo','kind':'annotation','label':'',
            'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.5,'y':.5}]},
            'subjectIds':['c'],'relatedFeatures':[],'meaning':'The physical unnamed rock.'})
        before=copy.deepcopy(graph);anonymous=projected_identities(row,graph,packet)
        self.assertNotEqual(anonymous['c']['key'],projected_identities({**row,'id':uid()},graph,packet)['c']['key'])
        self.assertEqual(graph,before)

    def test_identity_suggestions_retain_the_exact_source_row(self):
        item={'key':'key','kind':'problem','name':'Problem 4','label':'4','parent_key':None,
              'citation':{'pageId':'page','pageNumber':42,'locator':{'anchorId':'row4',
                 'sourceBlock':'block','sourcePart':'span:0:99','sourceSha256':'large-internal-field'}}}
        compact=engine.compact_identity(item)
        self.assertEqual(compact['citation'],{'pageId':'page','pageNumber':42,'anchorId':'row4',
                                              'sourceBlock':'block','sourcePart':'span:0:99'})
        packet,_=sample();packet['identities']=[compact]
        packet['reusedWork']={'facts':[{'citation':item['citation']}]}
        visible=engine.prompt_packet(packet,True)
        self.assertEqual(visible['identities'][0]['citation']['anchorId'],'row4')
        self.assertEqual(visible['reusedWork']['facts'][0]['citation']['anchorId'],'row4')

    def test_identical_labels_can_be_disambiguated_by_source_anchor(self):
        packet,graph=sample();entity=graph['entities'][1]
        entity.update(name='',parentId=None)
        packet['identities']=[{'key':key,'kind':'problem','name':'Problem 3','label':'3',
            'parent_key':None,'citation':{'pageId':'page','pageNumber':42}} for key in ('first','second')]
        self.assertEqual(engine.ambiguous_identity_targets(graph,packet),['entity:3'])
        # A photo can establish the rock while the earlier catalogue did not.
        entity['parentId']='c'
        self.assertEqual(engine.ambiguous_identity_targets(graph,packet),['entity:3'])
        for item in packet['identities']:item['citation']['anchorId']='row-'+item['key']
        self.assertEqual(engine.ambiguous_identity_targets(graph,packet),[])

    def test_precise_identity_citations_renew_relationships_without_repeating_geometry(self):
        self.assertEqual(k.identity_support({'key':'legacy'}),{'key':'legacy'})
        packet,graph=sample();graph['entities'][1]['existingKey']='known'
        packet['identities']=[{'key':'known','kind':'problem','name':'Alicate de Crimpar','label':'3',
                              'parent_key':None,'citation':{'pageId':'page','pageNumber':1}}]
        packet.update(identityContextPolicy=engine.IDENTITY_HANDOFF_POLICY,identityContextSha256=digest(packet['identities']))
        graph['features']=[{'id':'line','anchorId':'photo','kind':'route_line','label':'3',
                            'geometry':{'type':'polyline','points':[{'x':.1,'y':.2},{'x':.2,'y':.3}]},
                            'subjectIds':['3'],'relatedFeatures':[],'meaning':'Printed line 3.'}]
        before=k.dependencies(graph,packet)
        packet['identities'][0]['citation'].update(anchorId='row3',sourceBlock='block3',sourcePart='span:0:100')
        packet['identityContextSha256']=digest(packet['identities'])
        after=k.dependencies(graph,packet)
        self.assertNotEqual(before['entity:3'],after['entity:3'])
        self.assertEqual(before['coverage:t1'],after['coverage:t1'])
        self.assertEqual(before['feature:line'],after['feature:line'])
        self.assertEqual(before['claim:grade3'],after['claim:grade3'])

    def test_unnamed_boulder_needs_its_own_region_on_a_defining_target_image(self):
        packet,graph=sample();rock=graph['entities'][0]
        packet['anchors'].append({'id':'photo','kind':'image','pageId':uid()});packet['targets'].append('photo')
        rock.update(name='',label='',evidence=['photo'],definitionEvidence=['photo'])
        def invalid():return any(f['target']=='entity:c' and f['code']=='invalid_identity' for f in k.validate(graph,packet))
        self.assertTrue(invalid())
        region={'id':'rock','kind':'annotation','anchorId':'photo','label':'',
                'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.7,'y':.8}]},
                'subjectIds':['c'],'relatedFeatures':[],'meaning':'The unnamed physical rock shown in the photograph.'}
        graph['features'].append(region)
        self.assertFalse(invalid())
        rock['definitionEvidence']=[];self.assertTrue(invalid())
        rock['definitionEvidence']=['photo'];region['subjectIds']=['3'];self.assertTrue(invalid())
        region['subjectIds']=['c'];region['kind']='route_line';self.assertTrue(invalid())
        region['kind']='annotation';packet['targets'].remove('photo');self.assertTrue(invalid())

    def test_unnamed_cliff_keeps_its_own_source_image_identity(self):
        from rockingest_engine.interpretation_publish import projected_identities
        packet,graph=sample();rock=graph['entities'][0]
        packet['anchors'].append({'id':'photo','kind':'image','pageId':uid()});packet['targets'].append('photo')
        rock.update(kind='cliff',name='',label='',evidence=['photo'],definitionEvidence=['photo'])
        graph['entities'][1]['kind']='route'
        region={'id':'wall','kind':'rock_photo','anchorId':'photo','label':'',
                'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.7,'y':.8}]},
                'subjectIds':['c'],'relatedFeatures':[],'meaning':'The unnamed physical cliff holding this route.'}
        graph['features'].append(region)
        def invalid():return any(f['target']=='entity:c' and f['code']=='invalid_identity' for f in k.validate(graph,packet))
        for kind in ('rock_photo','annotation','map_marker'):
            with self.subTest(kind=kind):
                region['kind']=kind;self.assertFalse(invalid())
        row={'id':uid(),'version_id':uid()}
        first=projected_identities(row,graph,packet)
        self.assertEqual(projected_identities(row,graph,packet),first)
        self.assertEqual(first['3']['parentKey'],first['c']['key'])
        self.assertNotEqual(projected_identities({**row,'id':uid()},graph,packet)['c']['key'],first['c']['key'])
        for target,field,value in [(rock,'definitionEvidence',[]),(region,'subjectIds',['3']),
                                   (region,'kind','route_line'),(packet,'targets',['t1'])]:
            with self.subTest(field=field,value=value):
                old=target[field];target[field]=value;self.assertTrue(invalid());target[field]=old

    def test_legacy_identity_context_fingerprints_remain_compatible(self):
        packet,graph=sample()
        packet.update(identityContextPolicy='current-source-identities-v1',identityContextSha256='old')
        before=k.dependencies(graph,packet)
        packet['identityContextSha256']='new'
        after=k.dependencies(graph,packet)
        self.assertNotEqual(before['entity:3'],after['entity:3'])
        self.assertNotEqual(before['coverage:t1'],after['coverage:t1'])
        self.assertEqual(before['claim:grade3'],after['claim:grade3'])

    def test_attribute_target_is_an_entity_reference_never_an_evidence_anchor(self):
        packet,graph=sample();claim=graph['claims'][0]
        for field in ('grade','description','source_attribute'):
            claim.update(field=field,sourceField='Printed attribute',targetId='t1')
            self.assertIn(('claim:grade3','targetId','unknown_reference'),
                          {(f['target'],f['property'],f['code']) for f in k.validate(graph,packet)})
            claim['targetId']=None
            self.assertEqual(k.validate(graph,packet),[])
            claim['targetId']='c'
            self.assertEqual(k.validate(graph,packet),[])
        claim.update(field='climb_reference',targetId=None)
        self.assertIn('unknown_reference',{f['code'] for f in k.validate(graph,packet)})

    def test_root_climb_identity_is_scoped_to_its_source_record(self):
        from rockingest_engine.interpretation_publish import entity_key
        item={**sample()[1]['entities'][1],'name':'','parentId':None}
        first=entity_key('version','first',item,['problem:3:'])
        self.assertNotEqual(first,entity_key('version','second',item,['problem:3:']))
        item['existingKey']=first
        self.assertEqual(first,entity_key('version','second',item,['problem:3:']))

    def test_pdf_text_claims_require_their_own_entry_annotation(self):
        packet,graph=sample();packet['sourceKey']='pdf:7'
        page=packet['anchors'][0]['pageId']
        packet['targets'].append('image')
        packet['anchors'].append(dict(id='image',kind='image',pageId=page,imageSha256='b'*64))
        def failures():
            return [i for i in k.validate(k.bind_coverage(graph,packet),packet)
                    if i['target']=='claim:grade3' and i['code']=='unlocated_printed_attribute']
        self.assertTrue(failures())
        annotation=dict(id='entry',kind='annotation',anchorId='image',label='Printed entry',
            geometry=dict(type='box',points=[dict(x=.5,y=.1),dict(x=.9,y=.2)]),
            subjectIds=['3'],relatedFeatures=[],meaning='The numbered climb entry and its printed attributes.')
        graph['features']=[annotation];graph['claims'][0]['featureId']='entry'
        self.assertFalse(failures())
        annotation['kind']='route_line'
        self.assertTrue(failures())
        annotation['kind']='annotation';annotation['subjectIds']=['c']
        self.assertTrue(failures())
        annotation['subjectIds']=['3'];packet['anchors'][1]['pageId']=uid()
        # A different page image is not a substitute for this text page.
        packet['anchors'].append(dict(id='same-page',kind='image',pageId=page,imageSha256='c'*64))
        packet['targets'].append('same-page')
        self.assertTrue(failures())
        packet['sourceKey']='web:paragraph'
        self.assertFalse(failures(),'A paragraph text anchor does not require a PDF entry box')

    def test_topo_reference_is_not_a_line_or_precise_attribute_evidence(self):
        packet,graph=sample()
        packet['anchors'].append({'id':'image','kind':'image','pageId':uid()})
        packet['targets'].append('image')
        reference={'id':'overview','anchorId':'image','kind':'topo_reference','label':'Wall diagram',
            'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]},
            'subjectIds':['c'],'relatedFeatures':[],'meaning':'Dense wall overview; detailed pitch lines are not mapped.'}
        graph['features'].append(reference)
        graph['coverage'].append({'anchorId':'image','classification':'represented','claimIds':[],
            'featureIds':['overview'],'reason':'Retained dense diagram reference; no individual pitch tracing.'})
        self.assertEqual(k.validate(graph,packet),[])
        graph['claims'][0].update(featureId='overview',evidence=['image'])
        self.assertIn('unlocated_visual_attribute',{f['code'] for f in k.validate(graph,packet)})
        reference['geometry']['type']='polyline'
        self.assertIn('invalid_topo_reference',{f['code'] for f in k.validate(graph,packet)})

    def test_unnamed_pitch_requires_a_parent_route_and_its_own_source_line(self):
        packet,graph=sample()
        graph['entities'][1]['kind']='route'
        packet['anchors'].append({'id':'image','kind':'image','pageId':uid()})
        packet['targets'].append('image')
        pitch={'id':'pitch','kind':'pitch','name':'','label':'','parentId':'3',
               'existingKey':None,'evidence':['image'],'definitionEvidence':['image']}
        graph['entities'].append(pitch)
        line={'id':'line','anchorId':'image','kind':'route_line','label':'',
              'geometry':{'type':'polyline','points':[{'x':.1,'y':.1},{'x':.2,'y':.2}]},
              'subjectIds':['pitch'],'relatedFeatures':[],'meaning':'A drawn pitch between stations.'}
        graph['features'].append(line)
        def identity_errors():
            return [f for f in k.validate(k.bind_coverage(graph,packet),packet)
                    if f['target']=='entity:pitch' and f['code']=='invalid_identity']
        self.assertEqual(identity_errors(),[])
        for change in ({'parentId':'c'},{'definitionEvidence':[]}):
            original=copy.deepcopy(pitch);pitch.update(change)
            self.assertTrue(identity_errors())
            pitch.clear();pitch.update(original)
        line['subjectIds']=['3']
        self.assertTrue(identity_errors())

    def test_unnamed_unnumbered_problem_has_feature_identity_without_a_fabricated_name(self):
        packet,graph=sample()
        packet['anchors'].append({'id':'image','kind':'image','pageId':uid()})
        packet['targets'].append('image')
        problem=graph['entities'][1]
        problem.update(name='',label='',evidence=['image'],definitionEvidence=['image'])
        graph['features'].append({'id':'unnamed-line','anchorId':'image','kind':'route_line','label':'',
            'geometry':{'type':'polyline','points':[{'x':.1,'y':.8},{'x':.2,'y':.2}]},
            'subjectIds':['3'],'relatedFeatures':[],'meaning':'A distinct problem shown in the source sketch'})
        def identity_errors():
            return [f for f in k.validate(k.bind_coverage(graph,packet),packet)
                if f['target']=='entity:3' and f['code']=='invalid_identity']
        self.assertEqual(identity_errors(),[])
        graph['features'][0]['subjectIds']=['c']
        self.assertTrue(identity_errors())

    def test_identity_highlight_is_not_a_second_fact_and_partial_names_do_not_match(self):
        from rockingest_engine.interpretation_publish import evidence_annotation
        _,graph=sample()
        item={'id':'heading','kind':'annotation','label':'AREA — Boulder C','subjectIds':['c']}
        self.assertTrue(evidence_annotation(item,graph))
        self.assertFalse(evidence_annotation({**item,'label':'ACCESS'},graph))
        self.assertFalse(evidence_annotation({**item,'label':'Boulder C >'},graph))
        self.assertFalse(evidence_annotation({**item,'label':'Danger above Boulder C'},graph))

    def test_patch_keeps_valid_siblings_and_invalidates_only_dependencies(self):
        packet,graph=sample();before=k.dependencies(graph,packet)
        change={**graph['claims'][0],'value':'6b+'}
        delta={'baseRevision':'r1',**{'upsert'+key.title():[] for key in k.COLLECTIONS},
            **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        delta['upsertClaims']=[change]
        revised=k.apply_patch(graph,delta,'r1');after=k.dependencies(revised,packet)
        self.assertEqual(graph['claims'][0]['value'],'6c+')
        self.assertEqual(before['entity:c'],after['entity:c'])
        self.assertNotEqual(before['claim:grade3'],after['claim:grade3'])
        self.assertEqual(before['coverage:t1'],after['coverage:t1'])
        self.assertTrue(any(i['code']=='value_not_in_evidence' for i in k.validate(revised,packet)))
        with self.assertRaisesRegex(ValueError,'stale_revision'): k.apply_patch(graph,delta,'r2')

    def test_parent_change_invalidates_dependent_climb_and_grade(self):
        packet,graph=sample();before=k.dependencies(graph,packet)
        graph['entities'][0]['name']='Boulder wrong'
        after=k.dependencies(graph,packet)
        self.assertNotEqual(before['entity:3'],after['entity:3'])
        self.assertNotEqual(before['claim:grade3'],after['claim:grade3'])

    def test_linked_topo_checks_read_direct_support_without_recursive_rechecks(self):
        packet,graph=sample();packet['dependencyPolicy']=k.DEPENDENCY_POLICY
        packet['targets'].append('i1');packet['anchors'].append({
            'id':'i1','kind':'image','pageId':packet['anchors'][0]['pageId'],
            'sourceSha256':'b'*64,'imageSha256':'b'*64})
        for identifier,related in [('a',['b']),('b',['a','c']),('c',['b'])]:
            graph['features'].append({'id':identifier,'anchorId':'i1','kind':'route_line','label':identifier,
                'geometry':{'type':'polyline','points':[{'x':.1,'y':.2},{'x':.3,'y':.4}]},
                'subjectIds':['3'],'relatedFeatures':related,'meaning':'A marked route segment.'})
        graph['claims'][0].update(featureId='a',evidence=['i1'])
        graph['coverage'].append({'anchorId':'i1','classification':'represented','claimIds':['grade3'],
            'featureIds':['a','b','c'],'reason':'The connected route markings.'})
        before=k.dependencies(graph,packet)
        graph['features'][2]['geometry']['points'][0]['x']=.15
        after=k.dependencies(graph,packet)
        self.assertEqual(before['claim:grade3'],after['claim:grade3'])
        self.assertEqual(before['feature:a'],after['feature:a'])
        self.assertNotEqual(before['feature:b'],after['feature:b'])
        self.assertNotEqual(before['feature:c'],after['feature:c'])
        self.assertEqual(before['coverage:i1'],after['coverage:i1'])
        graph['features'][0]['geometry']['points'][0]['x']=.2
        self.assertNotEqual(after['claim:grade3'],k.dependencies(graph,packet)['claim:grade3'])
        # Retained packets explicitly preserve the original fingerprint policy.
        legacy={**packet};legacy.pop('dependencyPolicy')
        self.assertNotEqual(k.dependencies(graph,legacy)['feature:a'],k.dependencies(graph,packet)['feature:a'])

    def test_stable_findings_ignore_wording_but_not_target_or_defect(self):
        issue=k.finding('claim:3','value','unsupported_value','First wording')
        self.assertEqual(k.finding_id('unit',issue),k.finding_id('unit',{**issue,'reason':'Another wording'}))
        self.assertNotEqual(k.finding_id('unit',issue),k.finding_id('unit',{**issue,'target':'claim:4'}))
        self.assertFalse(k.progress({'a':'accepted'},{'a':'accepted'},['issue'],['issue'])['advanced'])
        self.assertFalse(k.progress({'a':'accepted'},{'a':'rejected'},['issue'],[])['advanced'])

    def test_identity_reuse_does_not_freeze_a_wrong_kind_or_parent(self):
        packet,graph=sample()
        graph['entities'][0]['existingKey']='known-rock'
        graph['entities'][1]['existingKey']='known-climb'
        packet['identities']=[{'key':'known-rock','kind':'sector','parent_key':'wrong-area'},
                              {'key':'known-climb','kind':'boulder','parent_key':None}]
        self.assertEqual(k.validate(graph,packet),[])
        graph['entities'][1]['existingKey']='known-rock'
        self.assertIn('duplicate_existing_identity',{f['code'] for f in k.validate(graph,packet)})

    def test_coverage_cannot_borrow_an_unrelated_claim(self):
        packet,graph=sample();packet['anchors'].append({**packet['anchors'][0],'id':'t2'})
        packet['targets'].append('t2')
        graph['coverage'].append({**graph['coverage'][0],'anchorId':'t2'})
        self.assertIn('unrelated_coverage_reference',[i['code'] for i in k.validate(graph,packet)])

    def test_partial_json_keeps_complete_records_without_fabricating_tail(self):
        _,graph=sample()
        partial='{"entities":'+json.dumps(graph['entities'])+',"claims":['+json.dumps(graph['claims'][0])+', {"id":"unfinished'
        restored=k.salvage(k.salvage_json(partial))
        self.assertEqual(restored['entities'],graph['entities']);self.assertEqual(restored['claims'],graph['claims'])
        self.assertEqual(restored['coverage'],[])

    def test_overview_references_need_a_target_but_not_an_invented_scalar_value(self):
        packet,graph=sample()
        graph['claims'][0].update(field='climb_reference',targetId='3',value=None)
        self.assertNotIn('missing_value',[f['code'] for f in k.validate(graph,packet)])

    def test_native_scope_distinguishes_an_overview_reference_from_a_definition(self):
        packet,graph=sample()
        self.assertEqual(k.validate(graph,packet),[])  # Retained graph stays readable.
        packet['definitionPolicy']=k.DEFINITION_POLICY
        self.assertIn('missing_definition_scope',{f['code'] for f in k.validate(graph,packet)})
        for entity in graph['entities']:entity['definitionEvidence']=list(entity['evidence'])
        self.assertEqual(k.validate(graph,packet),[])
        before=k.dependencies(graph,packet)
        graph['entities'][1]['definitionEvidence']=[]
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(graph,packet)})
        self.assertNotEqual(before['claim:grade3'],k.dependencies(graph,packet)['claim:grade3'])
        # Citing the detailed climb as read-only context cannot promote the
        # overview's grade into a separate climb fact on the overview page.
        packet['anchors'].append({**packet['anchors'][0],'id':'detail'})
        graph['entities'][1]['evidence'].append('detail')
        graph['entities'][1]['definitionEvidence']=['detail']
        graph['claims'][0]['evidence'].append('detail')
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(graph,packet)})
        graph['claims'][0].update(subjectId='c',field='climb_reference',targetId='3',value='Alicate de Crimpar — 6c+')
        self.assertEqual(k.validate(graph,packet),[])
        graph['entities'][1]['definitionEvidence']=['unknown-anchor']
        self.assertIn('unbound_definition',{f['code'] for f in k.validate(graph,packet)})

    def test_narrative_paraphrases_require_semantic_review_not_verbatim_substrings(self):
        packet,graph=sample()
        graph['claims'][0].update(field='description',value='Sit-start using pinch and undercling holds; exit slightly left.')
        self.assertNotIn('value_not_in_evidence',{f['code'] for f in k.validate(graph,packet)})
        graph['claims'][0].update(field='grade',value='7a')
        self.assertIn('value_not_in_evidence',{f['code'] for f in k.validate(graph,packet)})

    def test_context_definition_does_not_reclassify_a_numbered_topo_as_an_overview(self):
        packet,graph=sample();packet['definitionPolicy']=k.DEFINITION_POLICY
        image={'id':'photo','kind':'image','pageId':uid(),'imageSha256':'b'*64}
        packet['anchors'].append(image);packet['targets']=['photo']
        for entity in graph['entities']:
            entity.update(evidence=['t1','photo'],definitionEvidence=['t1'])
        graph['claims'][0].update(evidence=['photo'],featureId='entry')
        graph['features']=[{'id':'entry','anchorId':'photo','kind':'annotation','label':'3 — 6c+',
            'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.3,'y':.2}]},
            'subjectIds':['3'],'relatedFeatures':[],'meaning':'Printed numbered climb and grade.'}]
        graph['coverage']=[{'anchorId':'photo','classification':'represented','claimIds':['grade3'],
            'featureIds':['entry'],'reason':'The numbered topo identifies this climb and its printed grade.'}]
        issue=next(f for f in k.validate(graph,packet) if f['code']=='attribute_from_reference')
        self.assertIn('declared defining target',issue['reason'])
        self.assertNotIn('This evidence only references',issue['reason'])
        self.assertIn('numbered topo line',issue['resolution'])
        # A native declaration of the image's actual role fixes the binding;
        # the application must not turn this supported grade into a reference.
        graph['entities'][1]['definitionEvidence'].append('photo')
        self.assertEqual(k.validate(graph,packet),[])
        self.assertEqual(graph['claims'][0]['field'],'grade')
        # A context-only definition remains insufficient, as for an overview.
        graph['entities'][1]['definitionEvidence']=['t1']
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(graph,packet)})

    def test_precise_claim_citations_can_differ_from_the_subject_heading(self):
        packet,graph=sample();packet['definitionPolicy']=k.DEFINITION_POLICY
        packet['anchors'].append({**packet['anchors'][0],'id':'body','text':'6c+'})
        packet['targets'].append('body')
        for entity in graph['entities']:entity['definitionEvidence']=list(entity['evidence'])
        graph['claims'][0]['evidence']=['body']
        graph['coverage'][0]['claimIds']=[]
        graph['coverage'].append({'anchorId':'body','classification':'represented','claimIds':['grade3'],'featureIds':[],
            'reason':'The printed grade below its climb heading.'})
        self.assertEqual(k.validate(graph,packet),[])
        prior={**packet,'definitionPolicy':'subject-definition-evidence-v1'}
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(graph,prior)})
        # A read-only contextual description still cannot promote an overview.
        graph['entities'][1]['definitionEvidence']=[]
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(graph,packet)})
        # Cabo's anchor-safety article describes its area even when the area's
        # formal identification is supplied by another paragraph or page.
        graph['entities'][0]['kind']='area';graph['entities'][0]['definitionEvidence']=[]
        graph['entities'][1]['parentId']=None
        graph['claims'][0].update(subjectId='c',field='hazard',value='The source warns about anchor failures.')
        self.assertEqual(k.validate(graph,packet),[])
        graph['claims'][0]['evidence']=[]
        self.assertIn('context_only_attribute',{f['code'] for f in k.validate(graph,packet)})

    def test_declared_definitions_bind_identity_evidence_without_inventing_scope(self):
        packet,graph=sample();packet['definitionPolicy']=k.DEFINITION_POLICY
        packet['anchors'].append({**packet['anchors'][0],'id':'detail'})
        for entity in graph['entities']:entity['definitionEvidence']=['detail']
        compiled=k.bind_coverage(graph,packet)
        self.assertEqual(compiled['entities'][0]['evidence'],['t1','detail'])
        self.assertEqual(compiled['entities'][0]['definitionEvidence'],['detail'])
        self.assertEqual(graph['entities'][0]['evidence'],['t1'])
        self.assertEqual(k.bind_coverage(graph,{**packet,'definitionPolicy':'subject-definition-evidence-v1'}),graph)
        self.assertIn('attribute_from_reference',{f['code'] for f in k.validate(compiled,packet)})
        graph['entities'][1]['definitionEvidence']=['invented']
        self.assertIn('unknown_evidence',{f['code'] for f in k.validate(k.bind_coverage(graph,packet),packet)})

    def test_coverage_tracks_the_supported_record_set_not_values(self):
        packet,graph=sample();graph['coverage'][0]['claimIds']=[]
        before=k.dependencies(graph,packet)
        graph['claims'][0]['value']='6b+'
        # A corrected value is that claim's own check, not the anchor's completeness.
        self.assertEqual(before['coverage:t1'],k.dependencies(graph,packet)['coverage:t1'])
        graph['claims'].append({**graph['claims'][0],'id':'quality3','field':'quality','value':'**'})
        self.assertNotEqual(before['coverage:t1'],k.dependencies(graph,packet)['coverage:t1'])
        graph['claims'].pop();graph['coverage'][0]['classification']='non_factual'
        self.assertNotEqual(before['coverage:t1'],k.dependencies(graph,packet)['coverage:t1'])

    def test_partial_review_retains_only_complete_schema_valid_checks(self):
        text='{"checks":[{"target":"entity:c","status":"accepted","reason":"Source checked"},{"target":"unfinished'
        result=k.salvage_review(k.salvage_json(text,k.REVIEW_SCHEMA['properties']))
        self.assertEqual(len(result['checks']),1);self.assertEqual(result['findings'],[])

    def test_coverage_edges_are_derived_without_reinterpreting_claims(self):
        packet,graph=sample();graph['coverage'][0]['claimIds']=[]
        compiled=k.bind_coverage(graph)
        self.assertEqual(compiled['coverage'][0]['claimIds'],['grade3'])
        self.assertEqual(compiled['claims'],graph['claims'])
        self.assertEqual(graph['coverage'][0]['claimIds'],[])

    def test_prompt_preserves_all_source_text_but_omits_internal_locator_payloads(self):
        packet,_=sample();packet['anchors'][0]['domPath']='body > irrelevant bookkeeping'
        packet['definitionPolicy']=k.DEFINITION_POLICY
        packet['anchors'][0]['rowHtml']='<tr><td>Exact table cell</td></tr>'
        prompt=engine.prompt_packet(packet,False)
        self.assertEqual(prompt['targets'],packet['targets'])
        self.assertEqual(prompt['anchors'][0]['text'],packet['anchors'][0]['text'])
        self.assertEqual(prompt['anchors'][0]['rowHtml'],packet['anchors'][0]['rowHtml'])
        self.assertEqual(prompt['definitionPolicy'],k.DEFINITION_POLICY)
        self.assertEqual(prompt['dependencyPolicy'],k.DEPENDENCY_POLICY)
        self.assertNotIn('domPath',prompt['anchors'][0])

    def test_complete_rows_and_source_spans_survive_partitioning(self):
        block={'id':'block','sourceSha256':'a'*64,'html':'<table><tr><th>Name</th><th>Grade</th></tr><tr><td>Alicate</td><td>6c+</td></tr></table>','text':''}
        anchors=evidence.block_anchors(block,'page')
        self.assertEqual([a['text'] for a in anchors],['Name Grade','Alicate 6c+'])
        text='A long sentence.\n'*2000
        self.assertEqual(''.join(piece for _,_,piece in evidence.text_spans(text)),text)
        self.assertEqual(sum(len(c) for c in evidence.chunks(anchors,5)),len(anchors))

    def test_scheduler_charges_time_to_original_root_and_reserves_fresh_coverage(self):
        def candidate(source,root,lane,ordinal):
            return {'version_id':source,'kind':'understand' if lane=='advance' else 'repair_interpretation',
                    'input':{'rootId':root,'lane':lane},'ordinal':ordinal}
        a=candidate('a','a1','recovery',1);b=candidate('a','a2','advance',2);c=candidate('b','b1','advance',3)
        self.assertEqual(choose([a,b,c],{('a','a1','recovery'):120,('a','a2','advance'):60}),c)
        self.assertEqual(choose([a],{('a','a1','recovery'):120}),a)

    def test_waiting_review_cannot_be_overtaken_by_new_cheaper_repairs(self):
        waiting={'version_id':'source','kind':'review_interpretation','ordinal':1,
                 'input':{'rootId':'old','lane':'recovery'},'root_activated_seconds':1}
        fresh={'version_id':'source','kind':'repair_interpretation','ordinal':2,
               'input':{'rootId':'new','lane':'recovery'},'root_activated_seconds':20}
        costs={('source','old','recovery'):468,('source','new','recovery'):30}
        served={('source','old'):10,('source','new'):20}
        self.assertEqual(choose([fresh,waiting],costs,served),waiting)
        # A replaced immutable input keeps the original root's queue position.
        waiting['ordinal']=100
        self.assertEqual(choose([fresh,waiting],costs,served),waiting)
        # After its turn, its continuation goes behind the other waiting root.
        served[('source','old')]=30
        self.assertEqual(choose([waiting,fresh],costs,served),fresh)

    def test_new_roots_do_not_jump_a_waiting_turn_or_override_lane_allocation(self):
        waiting={'version_id':'source','kind':'review_interpretation','ordinal':1,
                 'input':{'rootId':'old','lane':'recovery'},'root_activated_seconds':1}
        fresh={'version_id':'source','kind':'understand','ordinal':2,
               'input':{'rootId':'new','lane':'advance'},'root_activated_seconds':20}
        costs={('source','old','recovery'):468,('source','old','advance'):600}
        served={('source','old'):10}
        self.assertEqual(choose([fresh,waiting],costs,served),waiting)
        costs[('source','old','recovery')]=700
        self.assertEqual(choose([waiting,fresh],costs,served),fresh)
        fresh['input']['lane']='recovery'
        self.assertEqual(choose([fresh,waiting],costs,served),waiting)

    def test_recovery_roots_each_receive_a_turn_despite_continued_new_arrivals(self):
        def item(root,ordinal):
            return {'version_id':'source','kind':'repair_interpretation','ordinal':ordinal,
                    'input':{'rootId':root,'lane':'recovery'},'root_activated_seconds':ordinal}
        pending=[item('expensive',1),item('short',2)]
        costs={('source','expensive','recovery'):10000,('source','short','recovery'):1}
        served={('source','expensive'):1,('source','short'):2};turns=[]
        for now in range(3,9):
            pending.append(item('arrival-'+str(now),now))
            selected=choose(pending,costs,served);root=selected['input']['rootId'];turns.append(root)
            served[('source',root)]=now+.5
            costs[('source',root,'recovery')]=costs.get(('source',root,'recovery'),0)+1
        self.assertEqual(turns[:3],['expensive','short','arrival-3'])
        self.assertIn('expensive',turns[3:])


class InterpretationPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): DatabaseFixture.tearDownClass.__func__(cls)

    def setUp(self):
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',true) ON CONFLICT(id) DO UPDATE SET paused=true,interpretation_recipe=NULL")

    def tearDown(self):
        with connect() as db: db.execute('UPDATE settings SET paused=false,interpretation_recipe=NULL WHERE id=1')

    def fixture(self,with_topo=False,definition_policy=False,dependency_policy=False,unnamed_rock=False):
        packet,graph=sample();version,source,unit=uid(),uid(),uid();page=packet['anchors'][0]['pageId']
        if unnamed_rock:
            packet['anchors'][0]['text']='A rock beside the western stream. 3. Alicate de Crimpar - 6c+.'
            graph['entities'][0].update(name='',label='',definitionEvidence=['t1'])
            graph['claims'].append({**graph['claims'][0],'id':'rock-where','subjectId':'c',
                                   'field':'location_description','value':'Beside the western stream'})
            graph['coverage'][0]['claimIds'].append('rock-where')
        sha=blobs.put(packet['anchors'][0]['text'].encode());packet['anchors'][0]['sourceSha256']=sha
        if with_topo:
            image_sha=blobs.put(b'isolated visual fixture')
            packet['targets'].append('i1');packet['anchors'].append({'id':'i1','kind':'image',
                'pageId':page,'imageSha256':image_sha,'sourceSha256':image_sha})
            graph['features']=[{'id':name,'anchorId':'i1','kind':'route_line','label':name,
                'geometry':{'type':'polyline','points':[{'x':.1,'y':.2},{'x':.3,'y':.4}]},
                'subjectIds':['3'],'relatedFeatures':[related],'meaning':'A linked visible route section.'}
                for name,related in [('a','b'),('b','a')]]
            graph['claims'][0].update(featureId='a',evidence=['i1'])
            graph['coverage'].append({'anchorId':'i1','classification':'represented','claimIds':['grade3'],
                'featureIds':['a','b'],'reason':'Linked visible route sections and printed grade.'})
        packet.update(sourceKey='fixture',ordinal=1)
        if definition_policy:
            packet['definitionPolicy']=k.DEFINITION_POLICY
            for item in graph['entities']:item['definitionEvidence']=list(item['evidence'])
        if dependency_policy:
            packet['dependencyPolicy']=k.DEPENDENCY_POLICY
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Fixture')",(source,source))
            db.execute("INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed) VALUES(%s,%s,1,%s,%s,'text/plain',true)",(version,source,sha,sha))
            capture=add_unit(db,version,'page','1',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                VALUES(%s,%s,%s,1,'Fixture',%s,%s,%s)''',(page,version,capture,packet['anchors'][0]['text'],sha,sha))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,%s,'active')",(version,k.RECIPE))
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'fixture',%s,%s,1)''',(unit,version,blobs.put(canonical(packet)),Jsonb([page])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(unit,)).fetchone()
            work=engine.work(db,row,'understand',packet)
        return unit,work,packet,graph

    def execute(self,work,output):
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'attemptId':uid()}}):
            result=engine.perform(unit,{'configuration':{}})
        with connect() as db:
            engine.commit(db,unit,version,result)
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb(result),work))
        return result

    def next_work(self,identifier):
        with connect() as db:
            return db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL ORDER BY ordinal LIMIT 1",(identifier,)).fetchone()

    def test_a_replayed_review_round_is_not_progress(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph);review=self.next_work(identifier);accepted=self.accepted(review)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(review['version_id'],)).fetchone()
        # The identical request was answered before: its checks re-accepted after a
        # refresh reset them are the same state again, not a newly verified one.
        replay={'attemptId':uid(),'reusedFromAttemptId':uid()}
        with patch('rockingest_engine.provider.invoke',return_value={'output':accepted,'provider':replay}):
            result=engine.perform(review,{'configuration':{}})
        with connect() as db:
            engine.commit(db,review,version,result)
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertTrue(result['progress']['advanced'],'the checks did move to accepted')
            self.assertEqual(row['stagnant_rounds'],1)
            db.rollback()

    def test_native_review_receives_the_exact_keys_published_without_identity_edits(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        self.execute(work,graph);review=self.next_work(identifier);accepted=self.accepted(review)
        with connect() as db:
            retained=engine.graph_for(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone())
        with patch('rockingest_engine.provider.invoke',return_value={'output':accepted,'provider':{'attemptId':uid()}}) as provider:
            result=engine.perform(review,{'configuration':{}})
        visible=provider.call_args.kwargs['structured_input']
        self.assertEqual(visible['subjectProjections']['authority'],'technical_identifiers_only')
        self.assertEqual(visible['candidate'],retained)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(review['version_id'],)).fetchone()
            engine.commit(db,review,version,result)
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb(result),review['id']))
            actual=db.execute("SELECT DISTINCT p.target,f.subject_key FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND p.target LIKE 'entity:%%' AND f.ready AND NOT f.superseded",(identifier,)).fetchall()
            self.assertEqual(len(actual),2)
            for fact in actual:
                self.assertEqual(fact['subject_key'],visible['subjectProjections']['entities'][fact['target'].removeprefix('entity:')]['key'])
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',(review['version_id'],)).fetchone()['n'],0)

    def test_missing_identity_passage_reopens_only_relationship_checks_without_authoring_a_match(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph);review=self.next_work(identifier)
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            support={'id':'exact-support','kind':'text','text':'Original source includes a material qualification.',
                'pageId':packet['anchors'][0]['pageId'],'sourceSha256':digest('support')}
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,'text',%s)''',
                (support['id'],identifier,support['pageId'],digest(support),Jsonb(support)))
            candidate={'key':uid(),'kind':'problem','name':'Alicate de Crimpar','label':'3','parent_key':None,
                'citation':{'pageId':support['pageId'],'anchorId':support['id']}}
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall()
            decisions=db.execute('SELECT count(*) n FROM decisions').fetchone()['n']
            with patch.object(engine,'identities',return_value=[candidate]):
                engine.refresh_identity_support(db,row['version_id'])
                self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
                engine.save_findings(db,row,row['revision_id'],[k.finding('entity:3','record','identity',
                    'A suggested identity could not be checked without its original source passage.',['t1'])],'semantic')
                db.execute("UPDATE interpretation_findings SET state='not_applicable' WHERE interpretation_id=%s",(identifier,))
                engine.refresh_identity_support(db,row['version_id'])
                engine.refresh_identity_support(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(current['state'],'verifying')
            self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(engine.graph_for(db,current),engine.graph_for(db,row))
            pending=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchall()
            self.assertEqual(len(pending),1)
            # Identity-only support leaves the accepted target coverage intact.
            self.assertEqual(pending[0]['input']['targets'],['entity:3'])
            supplied=json.loads(blobs.read(pending[0]['input']['evidenceBlob']))
            self.assertIn(support,supplied['anchors'])
            self.assertEqual(supplied['targets'],packet['targets'])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall())
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions').fetchone()['n'],decisions)

    def test_exact_identity_support_is_bound_to_the_same_source_version(self):
        from rockingest_engine.source_retrieval import from_identity_source,from_identity_images
        first,_,packet,graph=self.fixture();other,_,foreign_packet,_=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            a={'id':'foreign-support','kind':'text','text':'A different source version.',
               'pageId':foreign_packet['anchors'][0]['pageId'],'sourceSha256':digest('foreign')}
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,'text',%s)''',(a['id'],other,a['pageId'],digest(a),Jsonb(a)))
            packet['identities']=[{'key':uid(),'kind':'problem','name':'Alicate de Crimpar','label':'3',
                'parent_key':None,'citation':{'anchorId':a['id']}}]
            self.assertEqual(from_identity_source(db,row['version_id'],packet,graph),packet)
            a.update(id='foreign-image',kind='image',imageSha256=digest('foreign-picture'))
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,'image',%s)''',(a['id'],other,a['pageId'],digest(a),Jsonb(a)))
            packet['identities'][0]['citation']['anchorId']=a['id']
            self.assertEqual(from_identity_images(db,row['version_id'],packet,graph,['entity:3']),packet)

    def test_exact_original_identity_image_is_retrieved_as_context_not_as_a_new_target(self):
        from rockingest_engine.source_retrieval import from_identity_images
        identifier,_,packet,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            image={'id':'original-identity-photo','kind':'image','pageId':packet['anchors'][0]['pageId'],
                'imageSha256':digest('display-image'),'originalImageSha256':digest('original-image'),
                'sourceSha256':digest('original-image'),'width':100,'height':200}
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,'image',%s)''',(image['id'],identifier,image['pageId'],digest(image),Jsonb(image)))
            key=uid();graph['entities'][1]['existingKey']=key
            packet['identities']=[{'key':key,'kind':'problem','name':'Alicate de Crimpar','label':'3',
                'parent_key':None,'citation':{'anchorId':image['id']}}]
            enriched=from_identity_images(db,row['version_id'],packet,graph,['entity:3'])
            self.assertIn(image,enriched['anchors'])
            self.assertEqual(enriched['targets'],packet['targets'])
            self.assertEqual(enriched['identityImageAttachments'],[image['id']])
            self.assertEqual(engine.attached_images(enriched),[image])
            self.assertEqual(engine.prompt_packet(enriched,False)['imageAttachments'],[
                {'anchorId':image['id'],'attachment':1}])

    def test_large_identity_image_scope_uses_native_diagnosis_and_then_scoped_repairs(self):
        identifier,_,packet,_=self.fixture()
        packet['identityImageContext']={'deferred':['fifth-image'],'maximumOriginals':4,'groups':[]}
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            with patch.object(engine,'handoff_context',return_value=packet):
                work=engine.work(db,row,'repair_interpretation',packet,findings=[],instructions='Preserve the source qualifier.')
                unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
                self.assertEqual(unit['kind'],'diagnose_interpretation')
                self.assertIn('Preserve the source qualifier.',unit['input']['instructions'])
                self.assertIn('four distinct original',unit['input']['instructions'])
                scoped=engine.work(db,row,'repair_interpretation',packet,findings=[],scope=['entity:3'])
                self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(scoped,)).fetchone()['kind'],'repair_interpretation')
                engine.queue_repair(db,row,packet,engine.graph_for(db,row))
                self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'diagnosing')

    def test_new_global_symbol_context_requests_native_coverage_review_without_rewriting_the_graph(self):
        from rockingest_engine import feature_context
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['features'].append({'id':'unexplained','anchorId':'i1','kind':'symbol','label':'flare',
            'geometry':{'type':'point','points':[{'x':.6,'y':.7}]},'subjectIds':['3'],
            'relatedFeatures':[],'meaning':'An amber flare; technical meaning is unknown.'})
        self.execute(work,graph);review=self.next_work(identifier)
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            original=json.loads(blobs.read(row['evidence_blob']))
            original.pop('featureContextPolicy',None);original.pop('featureSourceContext',None)
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                       (blobs.put(canonical(original)),identifier))
            paragraph={'id':'original-symbol-legend','kind':'text',
                'text':'An amber flare marks the assembly point.','headings':[],
                'pageId':packet['anchors'][0]['pageId'],'sourceSha256':digest('symbol-legend')}
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,'text',%s)''',
                (paragraph['id'],identifier,paragraph['pageId'],digest(paragraph),Jsonb(paragraph)))
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall()
            feature_context.refresh(db,row['version_id']);feature_context.refresh(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(current['state'],'verifying')
            self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(engine.graph_for(db,current),engine.graph_for(db,row))
            pending=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchall()
            self.assertEqual(len(pending),1)
            self.assertEqual(pending[0]['kind'],'review_interpretation')
            self.assertEqual(pending[0]['input']['targets'],['coverage:i1'])
            supplied=json.loads(blobs.read(pending[0]['input']['evidenceBlob']))
            self.assertIn(paragraph,supplied['anchors'])
            self.assertEqual(supplied['targets'],packet['targets'])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall())

    def test_queued_image_receives_catalogue_identities_published_after_admission(self):
        identifier,work,packet,graph=self.fixture()
        with connect() as db:
            first=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            image=uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'later-image',%s,%s,2)''',
                (image,first['version_id'],first['evidence_blob'],Jsonb(first['page_ids'])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(image,)).fetchone()
            pending=engine.work(db,row,'understand',packet)
            original=db.execute('SELECT * FROM units WHERE id=%s',(pending,)).fetchone()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            saved_checks=db.execute('SELECT * FROM interpretation_checks ORDER BY target,dependency_sha256').fetchall()
            engine.refresh_pending_handoffs(db,first['version_id'])
            old=db.execute('SELECT * FROM units WHERE id=%s',(pending,)).fetchone()
            self.assertEqual(old['input'],original['input'])
            self.assertFalse(old['receipt']['acceptedCoverage'])
            replacement=db.execute('SELECT * FROM units WHERE id=%s',(old['receipt']['replacedByIdentityHandoff'],)).fetchone()
            enriched=json.loads(blobs.read(replacement['input']['evidenceBlob']))
            self.assertIn('Alicate de Crimpar',{e['name'] for e in enriched['identities']})
            self.assertEqual(enriched['anchors'],packet['anchors'])
            self.assertIsNone(db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s',(image,)).fetchone()['revision_id'])
            engine.refresh_pending_handoffs(db,first['version_id'])
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(image,)).fetchone()['n'],1)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks ORDER BY target,dependency_sha256').fetchall(),saved_checks)
            # Returning to an earlier snapshot must not revive a work item
            # whose receipt already records that it was replaced.
            with patch.object(engine,'identities',return_value=[]):
                engine.refresh_pending_handoffs(db,first['version_id'])
            live=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(image,)).fetchall()
            self.assertEqual(len(live),1)
            self.assertNotIn(live[0]['id'],(original['id'],replacement['id']))

    def test_new_identity_checks_cannot_be_skipped_by_old_accepted_receipts(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            pinned=json.loads(blobs.read(row['evidence_blob']))
            before,_=engine.check_status(db,row,graph,pinned)
            # Another source unit became available between native stages.
            candidate={'key':uid(),'kind':'problem','name':'Alicate de Crimpar','label':'3',
                       'parent_key':None,'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1}}
            with patch.object(engine,'identities',return_value=[candidate]):
                next_id=engine.work(db,row,'review_interpretation',pinned,targets=[],cycle='new-catalogue')
            db.execute("UPDATE interpretation_units SET state='verifying' WHERE id=%s",(identifier,))
            queued=db.execute('SELECT * FROM units WHERE id=%s',(next_id,)).fetchone()
            enriched=json.loads(blobs.read(queued['input']['evidenceBlob']))
            after,status=engine.check_status(db,row,graph,enriched)
            self.assertIn('entity:3',queued['input']['targets'])
            self.assertNotIn('entity:3',status)
            self.assertEqual(before['feature:a'],after['feature:a'])
            self.assertEqual(status['feature:a'],'accepted')
            self.assertEqual(before['claim:grade3'],after['claim:grade3'])
            # Its grade/geometry checks are unchanged, but their subject's
            # identity is no longer accepted. Withdraw the whole dependent
            # review projection in the same transaction as the new context.
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",
                                        (row['version_id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',
                                        (identifier,)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND subject_kind='boulder' AND field='name' AND ready AND NOT superseded",
                                       (row['version_id'],)).fetchone())
        with patch.object(engine,'identities',return_value=[candidate]):
            self.execute(next_id,{'checks':[],'findings':[],'dispositions':[]})
            with connect() as db:
                self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
            reviewed_identity=False
            for _ in range(5):
                remaining=self.next_work(identifier)
                if not remaining:break
                reviewed_identity |= 'entity:3' in remaining['input']['targets']
                self.execute(str(remaining['id']),self.accepted(remaining))
            self.assertTrue(reviewed_identity)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_own_publication_does_not_invalidate_its_identity_context(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            pinned=json.loads(blobs.read(row['evidence_blob']))
            self.assertEqual(engine.handoff_context(db,row,pinned),pinned)

    def test_corrected_draft_withdraws_changed_values_before_its_independent_review(self):
        identifier,work,packet,graph=self.fixture()
        graph['claims'][0].update(field='description',value='Sit start from pinch and undercling and exit a bit to the left.')
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            old=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='description' AND ready",(row['version_id'],)).fetchone()
            unaffected=db.execute("SELECT * FROM facts WHERE version_id=%s AND subject_kind='boulder' AND field='name' AND ready",(row['version_id'],)).fetchone()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall()
            fixed=engine.work(db,row,'understand',json.loads(blobs.read(row['evidence_blob'])),cycle='corrected-value')
        graph['claims'][0]['value']='Start sitting with pinch and undercling holds, then exit slightly left.'
        self.assertEqual(self.execute(fixed,graph)['validation'],[])
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='description' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            retained=db.execute('SELECT * FROM facts WHERE id=%s',(old['id'],)).fetchone()
            self.assertEqual({k:v for k,v in retained.items() if k not in ('ready','superseded')},
                             {k:v for k,v in old.items() if k not in ('ready','superseded')})
            self.assertEqual(unaffected,db.execute('SELECT * FROM facts WHERE id=%s',(unaffected['id'],)).fetchone())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall())
            self.assertFalse(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s',(old['id'],)).fetchone())
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            current=db.execute("SELECT value FROM facts WHERE version_id=%s AND field='description' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual([f['value'] for f in current],[graph['claims'][0]['value']])

    def test_maintenance_repairs_old_readiness_after_context_changes_without_rewriting_checks(self):
        from rockingest_engine import interpretation_publish as publication
        identifier,work,packet,graph=self.fixture(with_topo=True)
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            candidate={'key':uid(),'kind':'problem','name':'Alicate de Crimpar','label':'3',
                       'parent_key':None,'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1}}
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall()
            with patch.object(engine,'identities',return_value=[candidate]),patch.object(publication,'reconcile'):
                engine.work(db,row,'review_interpretation',packet,targets=[],cycle='old-readiness-bug')
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertTrue(publication.pending(db,row['version_id']))
            publication.refresh(db,row['version_id'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(identifier,)).fetchone())
            self.assertFalse(publication.pending(db,row['version_id']))
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall())
            count=db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.projection_updated'",(identifier,)).fetchone()['n']
            publication.refresh(db,row['version_id'])
            self.assertEqual(count,db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.projection_updated'",(identifier,)).fetchone()['n'])

    def test_ambiguous_completed_identity_is_rechecked_without_rewriting_paid_work(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['entities'][1].update(name='',parentId=None)
        identities=[{'key':uid(),'kind':'problem','name':'Problem 3','label':'3',
                     'parent_key':None,'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1}}
                    for _ in range(2)]
        with patch.object(engine,'identities',return_value=identities), \
             patch.object(engine,'IDENTITY_CITATION_POLICY','identity-source-citations-v1'):
            self.execute(work,graph)
            review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            prior_checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall()
            for index,item in enumerate(identities):item['citation']['anchorId']='row-'+str(index)
            with patch.object(engine,'identities',return_value=identities):
                engine.refresh_identity_citations(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(current['state'],'verifying');self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall(),prior_checks)
            queued=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchall()
            self.assertEqual(len(queued),1);self.assertIn('entity:3',queued[0]['input']['targets'])
            self.assertEqual(queued[0]['kind'],'review_interpretation')
            ready=db.execute('SELECT subject_kind FROM facts WHERE version_id=%s AND ready AND NOT superseded',
                             (row['version_id'],)).fetchall()
            self.assertTrue(ready)
            self.assertEqual({f['subject_kind'] for f in ready},{'boulder'},
                             'An identity challenge holds the climb and its dependents, preserving the independently checked rock.')
            engine.refresh_identity_citations(db,row['version_id'])
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchone()['n'],1)

    def test_native_request_keeps_distinct_identity_source_anchors(self):
        identifier,work,packet,graph=self.fixture()
        identities=[{'key':key,'kind':'problem','name':'Problem 3','label':'3','parent_key':None,
                     'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1,'anchorId':anchor}}
                    for key,anchor in [('one','t1'),('two','another-source-row')]]
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            with patch.object(engine,'identities',return_value=identities):
                queued=engine.work(db,row,'understand',packet,cycle='outgoing-source-anchors')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
        class CapturedRequest(Exception):pass
        with patch('rockingest_engine.provider.invoke',side_effect=CapturedRequest) as invoke:
            with self.assertRaises(CapturedRequest):engine.perform(unit,{'configuration':{}})
        sent=invoke.call_args.kwargs['structured_input']
        self.assertEqual({i['key']:i['citation']['anchorId'] for i in sent['source']['identities']},
                         {'one':'t1','two':'another-source-row'})
        self.assertEqual(json.loads(invoke.call_args.args[1].split('\nINPUT:\n',1)[1]),sent)

    def test_new_prompt_policy_does_not_reopen_fresh_completed_work(self):
        identifier,work,packet,graph=self.fixture()
        graph['entities'][1].update(name='',parentId=None)
        identities=[{'key':uid(),'kind':'problem','name':'Problem 3','label':'3',
                     'parent_key':None,'citation':{'pageId':packet['anchors'][0]['pageId'],'pageNumber':1}}
                    for _ in range(2)]
        with patch.object(engine,'identities',return_value=identities):
            self.execute(work,graph)
            review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            engine.refresh_identity_citations(db,before['version_id'])
            self.assertEqual(db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone(),before)
        self.assertIsNone(self.next_work(identifier))

    def test_completed_unambiguous_work_does_not_restart_for_identity_citations(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            engine.refresh_identity_citations(db,before['version_id'])
            self.assertEqual(db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone(),before)
        self.assertIsNone(self.next_work(identifier))

    def test_paid_queued_attempt_retains_its_exact_context_on_refresh(self):
        identifier,work,packet,graph=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            original=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'topo_extraction',%s,'fixture','fixture',1,'{}','fixture','failed')''',
                (uid(),work,uid()))
            with patch.object(engine,'handoff_context',side_effect=AssertionError('Paid input must stay pinned')):
                engine.refresh_pending_handoffs(db,row['version_id'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone(),original)

    def test_unnamed_photographed_boulders_publish_distinct_stable_source_identities(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['entities']=[{'id':name,'kind':'boulder','name':'','label':'','parentId':None,
                           'existingKey':None,'evidence':['i1'],'definitionEvidence':['i1']}
                          for name in ('left','right')]
        graph['claims']=[]
        graph['features']=[{'id':name,'anchorId':'i1','kind':'map_marker','label':'',
            'geometry':{'type':'box','points':[{'x':x,'y':.1},{'x':x+.2,'y':.6}]},
            'subjectIds':[name],'relatedFeatures':[],'meaning':'A separate unnamed physical rock.'}
            for name,x in [('left',.1),('right',.6)]]
        for coverage in graph['coverage']:
            coverage['claimIds']=[];coverage['featureIds']=['left','right'] if coverage['anchorId']=='i1' else []
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            rocks=db.execute("SELECT key,name,source_label FROM entities WHERE version_id=%s AND kind='boulder'",(row['version_id'],)).fetchall()
            self.assertEqual(len({r['key'] for r in rocks}),2)
            self.assertTrue(all(r['name']=='Unnamed boulder' and not r['source_label'] for r in rocks))
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND field='name'",(row['version_id'],)).fetchone()['n'],0)

    def test_unnamed_cliffs_publish_stable_owners_without_invented_names(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['entities'] += [{'id':name,'kind':'cliff','name':'','label':'','parentId':None,
                           'existingKey':None,'evidence':['i1'],'definitionEvidence':['i1']}
                          for name in ('left','right')]
        graph['claims'][0].update(evidence=['t1'],featureId=None)
        graph['features']=[{'id':name,'anchorId':'i1','kind':'rock_photo','label':'',
            'geometry':{'type':'box','points':[{'x':x,'y':.1},{'x':x+.2,'y':.6}]},
            'subjectIds':[name],'relatedFeatures':[],'meaning':'A separate unnamed physical cliff.'}
            for name,x in [('left',.1),('right',.6)]]
        for coverage in graph['coverage']:
            coverage['claimIds']=['grade3'] if coverage['anchorId']=='t1' else []
            coverage['featureIds']=['left','right'] if coverage['anchorId']=='i1' else []
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            rocks=db.execute("SELECT key,name,source_label FROM entities WHERE version_id=%s AND kind='cliff'",(row['version_id'],)).fetchall()
            self.assertEqual(len({r['key'] for r in rocks}),2)
            self.assertTrue(all(r['name']=='Unnamed cliff' and not r['source_label'] for r in rocks))
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND subject_kind='cliff' AND field='name'",(row['version_id'],)).fetchone()['n'],0)

    def test_textual_whereabouts_publish_an_unnamed_rock_only_after_native_review(self):
        identifier,work,packet,graph=self.fixture(definition_policy=True,unnamed_rock=True)
        self.assertEqual(self.execute(work,graph)['validation'],[])
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM interpretation_publications WHERE interpretation_id=%s",(identifier,)).fetchone())
        review=self.next_work(identifier)
        self.assertIn('claim:rock-where',review['input']['targets'])
        self.assertIn('coverage:t1',review['input']['targets'])
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            rocks=db.execute("SELECT key,name,source_label FROM entities WHERE version_id=%s AND kind='boulder'",(row['version_id'],)).fetchall()
            self.assertEqual(len(rocks),1)
            self.assertEqual(rocks[0]['name'],'Unnamed boulder')
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND subject_kind='boulder' AND field='name'",(row['version_id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND subject_kind='boulder' AND field='location_description' AND ready",(row['version_id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',(row['version_id'],)).fetchone())

    def unparented_fixture(self, legacy=False):
        from rockingest_engine import interpretation_publish as publication
        from rockingest_engine.db import stable_id
        identifier,work,packet,graph=self.fixture(with_topo=True)
        packet['anchors'][0]['text']+=' Another section: 3. Unnamed - 6a.'
        graph['entities']=[{**graph['entities'][1],'id':ref,'name':'','parentId':None}
                           for ref in ('left','right')]
        graph['claims']=[{**graph['claims'][0],'id':'grade-'+ref,'subjectId':ref,
                          'value':grade,'evidence':['t1'],'featureId':None}
                         for ref,grade in (('left','6c+'),('right','6a'))]
        for feature,ref in zip(graph['features'],('left','right')):
            feature.update(subjectIds=[ref],relatedFeatures=[])
        graph['coverage'][0]['claimIds']=['grade-left','grade-right']
        graph['coverage'][1]['claimIds']=[]
        with connect() as db:
            sha=blobs.put(packet['anchors'][0]['text'].encode())
            packet['anchors'][0]['sourceSha256']=sha
            db.execute('UPDATE pages SET text=%s,blob=%s,sha256=%s WHERE id=%s',
                       (packet['anchors'][0]['text'],sha,sha,packet['anchors'][0]['pageId']))
            blob=blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blob,identifier))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',%s) WHERE id=%s",(Jsonb(blob),work))
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier)
        def old_key(version,unit,item,path):
            return item['existingKey'] or stable_id(version,'entity',*(p for p in path if not p.startswith('source-record:')))
        if legacy:
            with patch.object(publication,'entity_key',side_effect=old_key):
                self.execute(str(review['id']),self.accepted(review))
            with connect() as db:
                db.execute("DELETE FROM audit WHERE resource_id=%s AND action='interpretation.projection_updated'",(identifier,))
        else:
            self.execute(str(review['id']),self.accepted(review))
        return identifier,packet,graph

    def test_unparented_numbers_do_not_merge_climbs_or_their_lines(self):
        identifier,packet,graph=self.unparented_fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual({f['value'] for f in facts},{'6a','6c+'})
            self.assertEqual(len({f['subject_key'] for f in facts}),2)
            features=db.execute('SELECT relationships FROM topo_features WHERE interpretation_id=%s AND ready',(identifier,)).fetchall()
            self.assertEqual({f['relationships']['subjectKeys'][0] for f in features},{f['subject_key'] for f in facts})
            self.assertEqual(row['state'],'complete')

    def test_pitches_keep_the_unknown_parent_scope_when_the_root_is_reused(self):
        identifier,packet,graph=self.unparented_fixture()
        for item in graph['entities']: item['kind']='route'
        graph['entities'] += [{**item,'id':item['id']+'-pitch','kind':'pitch','label':'3',
                              'parentId':item['id']} for item in graph['entities'][:]]
        for feature in graph['features']: feature['subjectIds'][0]+='-pitch'
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            work=engine.work(db,row,'understand',packet)
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            roots=db.execute("SELECT key,identity_path FROM entities WHERE version_id=%s AND kind='route'",(row['version_id'],)).fetchall()
            pitches=db.execute("SELECT key,parent_key FROM entities WHERE version_id=%s AND kind='pitch'",(row['version_id'],)).fetchall()
            self.assertEqual(len({p['key'] for p in pitches}),2)
            self.assertEqual({p['parent_key'] for p in pitches},{p['key'] for p in roots})
            for item in graph['entities'][:2]:
                item['existingKey']=db.execute("SELECT f.subject_key FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target=%s AND f.ready AND NOT f.superseded LIMIT 1",(identifier,'entity:'+item['id'])).fetchone()['subject_key']
            packet['identities']=engine.identities(db,row['version_id'],packet)
            second=uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'second-fixture',%s,%s,2)''',
                (second,row['version_id'],blobs.put(canonical(packet)),Jsonb(row['page_ids'])))
            work=engine.work(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone(),'understand',packet)
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(second);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            reused=db.execute("SELECT key,parent_key FROM entities WHERE version_id=%s AND kind='pitch'",(row['version_id'],)).fetchall()
            self.assertEqual({(p['key'],p['parent_key']) for p in pitches},{(p['key'],p['parent_key']) for p in reused})

    def test_append_only_identity_schema_upgrade_preserves_stored_features(self):
        from rockingest_engine.db import migrate, SCHEMA_VERSION
        identifier,_,_=self.unparented_fixture()
        with connect() as db:
            before=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall()
            # Other tests share this database and may already hold repeated projections,
            # which only the current schema allows. Park them while the old schema's
            # constraint is reinstated, and put them back afterwards.
            db.execute('''CREATE TABLE IF NOT EXISTS parked_topo_features AS SELECT * FROM topo_features WITH NO DATA''')
            db.execute('''INSERT INTO parked_topo_features SELECT * FROM topo_features t WHERE t.interpretation_id<>%s
                AND EXISTS(SELECT 1 FROM topo_features o WHERE o.id<>t.id AND o.interpretation_id=t.interpretation_id
                    AND o.revision_id=t.revision_id AND o.feature_key=t.feature_key)''',(identifier,))
            db.execute('DELETE FROM topo_features WHERE id IN (SELECT id FROM parked_topo_features)')
            db.execute('ALTER TABLE topo_features ADD CONSTRAINT topo_features_interpretation_id_revision_id_feature_key_key UNIQUE(interpretation_id,revision_id,feature_key)')
            db.execute('DELETE FROM engine_schema WHERE version>=12')
        try:
            migrate()
        finally:
            with connect() as db:
                db.execute('INSERT INTO topo_features SELECT * FROM parked_topo_features ON CONFLICT (id) DO NOTHING')
                db.execute('DROP TABLE parked_topo_features')
        with connect() as db:
            self.assertEqual(before,db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall())
            self.assertEqual(db.execute('SELECT max(version) v FROM engine_schema').fetchone()['v'],SCHEMA_VERSION)
            self.assertIsNone(db.execute("SELECT 1 FROM pg_constraint WHERE conname='topo_features_interpretation_id_revision_id_feature_key_key'").fetchone())

    def test_identity_projection_upgrade_reuses_checks_and_retires_collisions(self):
        from rockingest_engine.interpretation_publish import refresh
        identifier,packet,graph=self.unparented_fixture(legacy=True)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall()
            old=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready',(row['version_id'],)).fetchall()
            old_keys={f['subject_key'] for f in old}
            self.assertEqual(len(old_keys),1,'Reproduce the old cross-subject collision')
            geometry=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall()
            refresh(db,row['version_id'])
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded',(row['version_id'],)).fetchall()
            self.assertEqual(len({f['subject_key'] for f in facts}),2)
            self.assertFalse(old_keys&{f['subject_key'] for f in facts})
            self.assertFalse(old_keys&{e['key'] for e in engine.identities(db,row['version_id'],packet)})
            self.assertTrue(all(db.execute('SELECT superseded FROM facts WHERE id=%s',(f['id'],)).fetchone()['superseded'] for f in old))
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall())
            self.assertEqual(row,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone())
            for feature in geometry:
                saved=db.execute('SELECT * FROM topo_features WHERE id=%s',(feature['id'],)).fetchone()
                self.assertEqual(saved['geometry'],feature['geometry'])
                self.assertEqual(saved['relationships'],feature['relationships'])
                self.assertTrue(saved['superseded'])
            features=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(identifier,)).fetchall()
            self.assertEqual(len(features),2)
            self.assertEqual({f['relationships']['subjectKeys'][0] for f in features},{f['subject_key'] for f in facts})
            refresh(db,row['version_id'])
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded',(row['version_id'],)).fetchall())

    def test_projection_upgrade_preserves_an_exact_human_decision(self):
        from rockingest_engine.interpretation_publish import refresh
        identifier,_,_=self.unparented_fixture(legacy=True)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            fact=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready LIMIT 1",(row['version_id'],)).fetchone()
            decision=uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (decision,uid(),fact['id'],uid(),fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            before=db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone()
            refresh(db,row['version_id'])
            self.assertEqual(fact,db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone())
            self.assertEqual(before,db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone())

    def test_explicit_identity_survives_a_later_parent_assignment(self):
        identifier,packet,graph=self.unparented_fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            left=db.execute("SELECT f.subject_key FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target='entity:left' LIMIT 1",(identifier,)).fetchone()['subject_key']
            packet['identities']=engine.identities(db,row['version_id'],packet)
            parent=copy.deepcopy(sample()[1]['entities'][0]);graph['entities'].append(parent)
            graph['entities'][0].update(parentId='c',existingKey=left,name='Alicate de Crimpar')
            work=engine.work(db,row,'understand',packet)
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            updated=db.execute('SELECT * FROM entities WHERE key=%s',(left,)).fetchone()
            self.assertEqual(updated['name'],'Alicate de Crimpar')
            self.assertIsNotNone(updated['parent_key'])
            self.assertEqual(db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND value='\"6c+\"'::jsonb AND ready AND NOT superseded",(row['version_id'],)).fetchone()['subject_key'],left)

    def test_earlier_catalogue_without_parent_cannot_erase_verified_image_hierarchy(self):
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            before={e['source_label']:e for e in db.execute('SELECT * FROM entities WHERE version_id=%s',(row['version_id'],)).fetchall()}
            image_facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            packet['identities']=engine.identities(db,row['version_id'],packet)
            catalogue=uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'earlier-catalogue',%s,%s,0)''',
                (catalogue,row['version_id'],blobs.put(canonical(packet)),Jsonb(row['page_ids'])))
            other=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(catalogue,)).fetchone()
            pending=engine.work(db,other,'understand',packet)
        catalogue_graph=copy.deepcopy(graph)
        catalogue_graph['entities']=[{**graph['entities'][1],'parentId':None,'existingKey':before['3']['key']}]
        self.execute(pending,catalogue_graph)
        review=self.next_work(catalogue);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            saved=db.execute('SELECT * FROM entities WHERE key=%s',(before['3']['key'],)).fetchone()
            self.assertEqual(saved['parent_key'],before['C']['key'])
            self.assertEqual(saved['identity_path'],before['3']['identity_path'])
            self.assertEqual(image_facts,db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id',
                                                  ([str(f['id']) for f in image_facts],)).fetchall())
            # Reproduce the previous release's damaged index, then let the
            # normal forward projection refresh recover paid native checks.
            db.execute('UPDATE entities SET parent_key=NULL,identity_path=%s WHERE key=%s',
                       (Jsonb(['source-record:'+saved['key'],saved['identity_path'][-1]]),saved['key']))
            from rockingest_engine.interpretation_publish import refresh
            with patch('rockingest_engine.interpretation_publish.publish',side_effect=AssertionError('Do not replay facts for an index repair')):
                refresh(db,row['version_id'])
                refresh(db,row['version_id'])
            recovered=db.execute('SELECT * FROM entities WHERE key=%s',(saved['key'],)).fetchone()
            self.assertEqual(recovered['parent_key'],before['C']['key'])
            self.assertEqual(recovered['identity_path'],before['3']['identity_path'])

    def test_removed_relationship_loses_projection_support_without_erasing_other_readings(self):
        from rockingest_engine.interpretation_publish import refresh_parent_projections
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            child=db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='problem'",(row['version_id'],)).fetchone()
            relation=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='subject_relation'",(row['version_id'],)).fetchone()
            self.assertIsNotNone(child['parent_key'])
            db.execute('UPDATE facts SET ready=false WHERE id=%s',(relation['id'],))
            refresh_parent_projections(db,row['version_id'],[child['key']])
            missing=db.execute('SELECT * FROM entities WHERE key=%s',(child['key'],)).fetchone()
            self.assertIsNone(missing['parent_key'])
            self.assertEqual(missing['identity_path'][0],'source-record:'+child['key'])
            db.execute('UPDATE facts SET ready=true WHERE id=%s',(relation['id'],))
            refresh_parent_projections(db,row['version_id'],[child['key']])
            restored=db.execute('SELECT * FROM entities WHERE key=%s',(child['key'],)).fetchone()
            self.assertEqual(restored['parent_key'],child['parent_key'])
            self.assertEqual(restored['identity_path'],child['identity_path'])

    def test_parent_projection_keeps_legacy_wire_form_and_excludes_non_parent_relations(self):
        from rockingest_engine.interpretation_publish import refresh_parent_projections
        identifier,work,packet,graph=self.fixture()
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            child=db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='problem'",(row['version_id'],)).fetchone()
            relation=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='subject_relation'",(row['version_id'],)).fetchone()
            db.execute("UPDATE facts SET field='parent',value=%s WHERE id=%s",(Jsonb({'subjectKey':child['parent_key']}),relation['id']))
            refresh_parent_projections(db,row['version_id'],[child['key']])
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s',(child['key'],)).fetchone()['parent_key'],child['parent_key'])
            db.execute("UPDATE facts SET field='subject_relation',value=%s WHERE id=%s",(Jsonb({**relation['value'],'relation':'variant_of'}),relation['id']))
            refresh_parent_projections(db,row['version_id'],[child['key']])
            self.assertIsNone(db.execute('SELECT parent_key FROM entities WHERE key=%s',(child['key'],)).fetchone()['parent_key'])

    def test_text_interpretation_receives_exact_input_for_native_validation(self):
        _,work,packet,graph=self.fixture(definition_policy=True)
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={
                'output':graph,'provider':{'attemptId':uid()}}) as invoke:
            result=engine.perform(unit,{'configuration':{}})
        task=invoke.call_args.kwargs['structured_input']
        self.assertEqual(invoke.call_args.kwargs['image_blobs'],[])
        self.assertEqual(task['source']['definitionPolicy'],k.DEFINITION_POLICY)
        self.assertEqual(task['source']['anchors'][0]['text'],packet['anchors'][0]['text'])
        self.assertEqual(task['responseKind'],'understand')
        self.assertEqual(result['validation'],[])

    def test_unnamed_pitches_keep_distinct_stable_keys_and_require_checked_geometry(self):
        from rockingest_engine.interpretation_publish import publish
        identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        # A route belongs to a cliff; each pitch retains its owning route.
        graph['entities'][0]['kind']='cliff';graph['entities'][1]['kind']='route'
        for ref,feature in zip(('lower','upper'),graph['features']):
            graph['entities'].append({'id':ref,'kind':'pitch','name':'','label':'',
                'parentId':'3','existingKey':None,'evidence':['i1'],'definitionEvidence':['i1']})
            feature.update(subjectIds=[ref],relatedFeatures=[])
        graph['claims'][0]['subjectId']='lower'
        graph['claims'].append({**graph['claims'][0],'id':'upper-grade','subjectId':'upper',
                                'featureId':'b','value':'6b+'})
        self.assertEqual(k.validate(k.bind_coverage(graph,packet),packet),[])
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            grades=db.execute("SELECT subject_key,value FROM facts WHERE version_id=%s AND subject_kind='pitch' AND field='grade' AND ready",(row['version_id'],)).fetchall()
            self.assertEqual(len(grades),2)
            keys={r['value']:r['subject_key'] for r in grades}
            self.assertEqual(len(set(keys.values())),2)
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND subject_kind='pitch' AND field='name'",(row['version_id'],)).fetchone()['n'],0)
            current=engine.graph_for(db,row);deps,checks=engine.check_status(db,row,current,packet)
            publish(db,row,current,packet,{**checks,'feature:a':'rejected'},deps,review['id'],set())
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE subject_key=%s AND ready AND NOT superseded',(keys['6c+'],)).fetchone()['n'],0)
            publish(db,row,current,packet,checks,deps,review['id'],set())
            repair=engine.work(db,row,'repair_interpretation',packet)
        changed={**graph['features'][0],'geometry':{'type':'polyline','points':[{'x':.11,'y':.2},{'x':.31,'y':.4}]}}
        delta={'baseRevision':str(row['revision_id']),
               **{'upsert'+key.title():[] for key in k.COLLECTIONS},
               **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        delta['upsertFeatures']=[changed]
        self.execute(repair,delta)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            after=db.execute("SELECT subject_key,value FROM facts WHERE version_id=%s AND subject_kind='pitch' AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual({r['value']:r['subject_key'] for r in after},keys)

    def accepted(self,work,dispositions=()):
        return {'checks':[{'target':t,'status':'accepted','reason':'Checked directly against original source.'} for t in work['input']['targets']],
                'findings':[],'dispositions':list(dispositions)}

    def test_independent_review_required_then_publishes_exact_nested_facts(self):
        identifier,work,packet,graph=self.fixture()
        result=self.execute(work,graph);self.assertEqual(result['validation'],[])
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=(SELECT version_id FROM interpretation_units WHERE id=%s)',(identifier,)).fetchone()['n'],0)
        review=self.next_work(identifier);self.assertEqual(review['kind'],'review_interpretation')
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            grade=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade'",(row['version_id'],)).fetchone()
            self.assertEqual(grade['value'],'6c+')
            entity=db.execute('SELECT * FROM entities WHERE key=%s',(grade['subject_key'],)).fetchone()
            self.assertIsNotNone(entity['parent_key'])
            self.assertTrue(grade['ready'])
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s',(grade['id'],)).fetchone()['n'],0)

    def test_invalid_attribute_target_enters_native_repair_instead_of_false_completion(self):
        identifier,work,packet,graph=self.fixture()
        graph['claims'][0]['targetId']='t1'
        result=self.execute(work,graph)
        self.assertIn('unknown_reference',{f['code'] for f in result['validation']})
        review=self.next_work(identifier)
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'repairing')
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchone()['n'],0)
        repair=self.next_work(identifier)
        self.assertEqual(repair['kind'],'repair_interpretation')
        self.assertIn('unknown_reference',{f['code'] for f in repair['input']['findings']})
        patch_data={'baseRevision':str(row['revision_id']),
                    **{'upsert'+key.title():[] for key in k.COLLECTIONS},
                    **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        patch_data['upsertClaims']=[{**graph['claims'][0],'targetId':None}]
        self.execute(str(repair['id']),patch_data)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
            self.assertEqual(db.execute("SELECT value FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchone()['value'],'6c+')

    def test_contract_upgrade_reopens_false_completion_without_replacing_native_work(self):
        identifier,work,packet,graph=self.fixture()
        graph['claims'][0]['targetId']='t1'
        validate=k.validate
        with patch.object(k,'validate',side_effect=lambda graph,packet:[f for f in validate(graph,packet) if f['code']!='unknown_reference']):
            self.execute(work,graph)
            review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete','Reproduce the former false completion')
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchone()['n'],0)
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall()
            engine.refresh_contract(db,row['version_id'])
            updated=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(updated['state'],'repairing');self.assertIsNone(updated['completed_at'])
            self.assertEqual(updated['revision_id'],row['revision_id'])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(identifier,)).fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall())
            queued=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL ORDER BY id",(identifier,)).fetchall()
            self.assertEqual(len(queued),1);self.assertEqual(queued[0]['kind'],'repair_interpretation')
            self.assertIn('unknown_reference',{f['code'] for f in queued[0]['input']['findings']})
            engine.refresh_contract(db,row['version_id'])
            self.assertEqual(queued,db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL ORDER BY id",(identifier,)).fetchall())

    def test_workspace_uses_published_annotation_not_latest_candidate_or_page_wide_grade(self):
        from rockingest_engine import views, locations
        identifier,work,packet,graph=self.fixture(with_topo=True)
        entry=dict(id='entry',kind='annotation',anchorId='i1',label='Alicate de Crimpar entry',
            geometry=dict(type='box',points=[dict(x=.5,y=.1),dict(x=.9,y=.2)]),
            subjectIds=['3'],relatedFeatures=[],meaning='The printed climb entry including its grade.')
        graph['features'].append(entry)
        graph['claims'][0].update(featureId='entry',evidence=['t1'])
        graph=k.bind_coverage(graph,packet)
        image_sha=packet['anchors'][1]['imageSha256']
        layer={'text':'6c+\n6c+','spans':[dict(start=n*4,end=n*4+3,rotation=0,textHeight=12,
            box=dict(x=.6,y=y,width=.03,height=.02)) for n,y in enumerate((.15,.75))]}
        with connect() as db:
            db.execute('UPDATE pages SET image_blob=%s,width=1000,height=1000,geometry=%s WHERE id=%s',
                (image_sha,Jsonb(locations.geometry([layer],image_sha)),packet['anchors'][0]['pageId']))
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            grade=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchone()
            source=db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id']
            before=copy.deepcopy(grade)
            def displayed():
                workspace=views.workspace(db,source,version_id=row['version_id'])
                return next(f for s in workspace['subjects'] for f in s['facts'] if f['key']==str(grade['id']))
            first=displayed()
            boxes=first['sourceLocations'][0]['boxes']
            self.assertEqual(len(boxes),1)
            self.assertLess(boxes[0]['y']+boxes[0]['height'],.21)
            # The workspace sends only the locator keys the review UI reads (47e7c9a);
            # approval hashes come from the stored fact, which must stay unchanged.
            self.assertEqual(first['citation'],views.review_citation_display(before['citation']))
            self.assertEqual(first['factSha256'],before['fact_sha256'])
            subject=next(s for s in views.workspace(db,source)['subjects'] if s['key']==grade['subject_key'])
            identity_locations={f['key']:f['sourceLocations'] for f in subject['facts']
                if f['field'] in ('name','source_label','parent','subject_relation')}
            self.assertEqual(len(identity_locations),3)
            # The grade is outlined by its own printed words inside the published entry
            # (1b925cb). Identity facts, whose words are not printed there, keep that
            # entry's region, labelled approximate (0ff1d12): not the page, not the candidate.
            for value in identity_locations.values():
                self.assertEqual(len(value),1)
                self.assertEqual(value[0]['pageId'],first['sourceLocations'][0]['pageId'])
                self.assertTrue(value[0].get('approximate'))
                (box,)=value[0]['boxes']
                self.assertLessEqual(box['x'],boxes[0]['x']);self.assertLessEqual(box['y'],boxes[0]['y'])
                self.assertGreaterEqual(box['x']+box['width'],boxes[0]['x']+boxes[0]['width'])
                self.assertGreaterEqual(box['y']+box['height'],boxes[0]['y']+boxes[0]['height'])
                self.assertLess(box['y']+box['height'],.21)
            # A newer, unverified candidate must not move this exact fact's
            # highlighting, even when it reuses the annotation identifier.
            moved=copy.deepcopy(graph)
            moved['features'][-1]['geometry']['points']=[dict(x=.5,y=.7),dict(x=.9,y=.8)]
            next_work=add_unit(db,row['version_id'],'understand','unverified-location-test',{})
            revision=uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,%s,'[]')''',(revision,identifier,row['revision_id'],next_work,blobs.put(canonical(moved))))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s',(revision,identifier))
            self.assertEqual(displayed()['sourceLocations'],first['sourceLocations'])
            subject=next(s for s in views.workspace(db,source)['subjects'] if s['key']==grade['subject_key'])
            self.assertEqual({f['key']:f['sourceLocations'] for f in subject['facts']
                if f['key'] in identity_locations},identity_locations)
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(grade['id'],)).fetchone(),before)

    def test_entity_locations_wait_for_verified_entry_without_rewriting_identity_facts(self):
        from rockingest_engine.interpretation_locations import publication_contexts,focus_citation
        identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True,dependency_policy=True)
        entry=dict(id='entry',kind='annotation',anchorId='i1',label='Printed entry',
            geometry=dict(type='box',points=[dict(x=.5,y=.7),dict(x=.9,y=.8)]),
            subjectIds=['3'],relatedFeatures=[],meaning='The printed climb entry.')
        graph['features'].append(entry)
        graph['claims'][0].update(featureId='entry',evidence=['t1'])
        self.execute(work,k.bind_coverage(graph,packet))
        review=self.next_work(identifier);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target'] in ('feature:entry','claim:grade3','coverage:i1','coverage:t1'):
                check['status']='rejected'
        assessment['findings']=[{'target':'feature:entry','property':'geometry','code':'wrong_entry',
            'evidence':['i1'],'reason':'The box is on another entry.','resolution':'Bind the printed entry above.'}]
        self.execute(str(review['id']),assessment)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            def facts():
                return db.execute('SELECT * FROM facts WHERE version_id=%s AND NOT superseded',
                    (row['version_id'],)).fetchall()
            original={str(f['id']):copy.deepcopy(f) for f in facts() if f['subject_kind']=='problem'
                and f['citation']['locator']['target'].startswith('entity:')}
            self.assertEqual({f['field'] for f in original.values()},{'name','source_label','subject_relation'})
            contexts=publication_contexts(db,facts())
            self.assertTrue(all(contexts[key]['feature'] is None for key in original))
        repair=self.next_work(identifier)
        fixed={**entry,'geometry':dict(type='box',points=[dict(x=.5,y=.1),dict(x=.9,y=.2)])}
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+key.title():[] for key in k.COLLECTIONS},
            **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        delta['upsertFeatures']=[fixed]
        self.execute(str(repair['id']),delta)
        with connect() as db:
            contexts=publication_contexts(db,facts())
            self.assertTrue(all(contexts[key]['feature'] is None for key in original))
        review=self.next_work(identifier)
        dispositions=[{'id':f['id'],'status':'resolved','reason':'Entry correctly bound.'}
                      for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        with connect() as db:
            contexts=publication_contexts(db,facts())
            for key,fact in original.items():
                self.assertEqual(contexts[key]['feature']['geometry'],fixed['geometry'])
                focused=focus_citation(fact['citation'],contexts[key])
                self.assertEqual(focused['locator']['region'],k.geometry_bounds(fixed['geometry']))
                self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(key,)).fetchone(),fact)

    def test_claim_recheck_waits_for_source_before_locking_its_interpretation_or_run(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        started=queue.Queue();outcome=queue.Queue()
        def recheck():
            try:
                with connect() as db:
                    db.execute("SET LOCAL statement_timeout='10s'")
                    started.put(db.info.backend_pid)
                    result=engine.request_claim_recheck(db,identifier,['claim:grade3'],
                        'Recheck while source maintenance is running.','qa-concurrent-recheck',technical=True)
                outcome.put(result)
            except Exception as error:outcome.put(error)
        worker=threading.Thread(target=recheck)
        try:
            with connect() as maintenance:
                version=maintenance.execute('SELECT version_id FROM interpretation_units WHERE id=%s',
                                            (identifier,)).fetchone()['version_id']
                maintenance.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(version,))
                worker.start();pid=started.get(timeout=2)
                deadline=time.monotonic()+5
                while time.monotonic()<deadline:
                    blocked=maintenance.execute('SELECT pg_blocking_pids(%s) pids',(pid,)).fetchone()['pids']
                    if maintenance.info.backend_pid in blocked:break
                    time.sleep(.02)
                else:self.fail('Recheck did not wait for the active source transaction')
                # The source holder can still finish its child work. With the
                # old lock order both rows were held by the waiting recheck.
                maintenance.execute('SELECT id FROM interpretation_units WHERE id=%s FOR UPDATE NOWAIT',(identifier,))
                maintenance.execute('SELECT version_id FROM interpretation_runs WHERE version_id=%s FOR UPDATE NOWAIT',(version,))
        finally:
            if worker.ident is not None:worker.join(timeout=15)
        self.assertFalse(worker.is_alive())
        result=outcome.get(timeout=1)
        if isinstance(result,Exception):raise result
        self.assertEqual(str(self.next_work(identifier)['id']),result)

    def test_claim_recheck_is_idempotent_and_cannot_reuse_missing_review_checks(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            before=db.execute('SELECT id,field,value,fact_sha256,ready FROM facts WHERE version_id=%s ORDER BY id',
                              (row['version_id'],)).fetchall()
            original_revision=row['revision_id']
            recheck=engine.request_claim_recheck(db,identifier,['claim:grade3'],'Reassess the disputed attribute.','qa-request')
            self.assertEqual(engine.request_claim_recheck(db,identifier,['claim:grade3'],
                'Reassess the disputed attribute.','qa-request'),recheck)
            self.assertEqual(db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s',
                (identifier,)).fetchone()['revision_id'],original_revision)
            after=db.execute('SELECT id,field,value,fact_sha256,ready FROM facts WHERE version_id=%s ORDER BY id',
                             (row['version_id'],)).fetchall()
            for previous,current in zip(before,after):
                self.assertEqual({k:v for k,v in previous.items() if k!='ready'},
                                 {k:v for k,v in current.items() if k!='ready'})
                self.assertEqual(current['ready'],current['field']!='grade')
            self.assertFalse(db.execute('SELECT 1 FROM decisions WHERE fact_id=ANY(%s::uuid[])',
                ([str(f['id']) for f in before],)).fetchone())
        review=self.next_work(identifier)
        self.assertEqual(set(review['input']['targets']),{'claim:grade3','coverage:i1'})
        # An incomplete native reply must not inherit the old accepted receipt.
        self.execute(recheck,{'checks':[],'findings':[],'dispositions':[]})
        with connect() as db:
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                (identifier,)).fetchone()['state'],'complete')
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready",
                (row['version_id'],)).fetchone())
        # Empty responses may reduce the batch size. Every missing target must
        # still be checked before completion, even across several native calls.
        remaining_targets=set(review['input']['targets'])
        while remaining_targets:
            remaining=self.next_work(identifier)
            checked=set(remaining['input']['targets'])
            self.assertTrue(checked and checked<=remaining_targets)
            self.execute(str(remaining['id']),self.accepted(remaining))
            remaining_targets-=checked
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                (identifier,)).fetchone()['state'],'complete')
            restored=db.execute('SELECT id,field,value,fact_sha256,ready FROM facts WHERE version_id=%s ORDER BY id',
                                (row['version_id'],)).fetchall()
            self.assertEqual(restored,before)

    def test_overview_links_preserve_summary_without_publishing_climb_facts(self):
        # Regression: a native review accepted Baía's thirteen summary grades.
        # Even that acceptance cannot promote attributes of reference-only subjects.
        identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        graph['entities'][0]['evidence'].append('i1')
        graph['entities'][0]['definitionEvidence'].append('i1')
        graph['entities'][1]['definitionEvidence']=[]
        for feature in graph['features']:feature['kind']='annotation'
        graph['claims'].append({**graph['claims'][0],'id':'classic3','subjectId':'c',
            'field':'climb_reference','targetId':'3','value':'Alicate de Crimpar — 6c+'})
        result=self.execute(work,graph)
        self.assertIn('attribute_from_reference',{f['code'] for f in result['validation']})
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded',(root['version_id'],)).fetchall()
            self.assertFalse(any(f['subject_kind']=='problem' for f in facts))
            self.assertFalse(any(f['field']=='grade' for f in facts))
            reference=next(f for f in facts if f['field']=='climb_reference')
            self.assertEqual(reference['value']['summary'],'Alicate de Crimpar — 6c+')
            target=db.execute('SELECT * FROM entities WHERE key=%s',(reference['value']['subjectKey'],)).fetchone()
            self.assertEqual(target['name'],'Alicate de Crimpar')
            self.assertNotEqual(root['state'],'complete')
            self.assertEqual(self.next_work(identifier)['kind'],'repair_interpretation')

    def test_annotation_highlights_remain_evidence_without_duplicate_fact_rows(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['features'][0]['kind']='annotation'
        graph['features'].append({**graph['features'][0],'id':'warning','label':'Explicit warning',
            'meaning':'Independent source information not represented by another claim.','relatedFeatures':[]})
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded',(row['version_id'],)).fetchall()
            grade=next(f for f in facts if f['field']=='grade')
            self.assertEqual(grade['citation']['locator']['featureGeometry'],graph['features'][0]['geometry'])
            self.assertEqual([f['value']['label'] for f in facts if f['field']=='topo_feature'],['Explicit warning'])
            self.assertEqual(len([f for f in facts if f['field']=='topo_line']),1)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM topo_features WHERE interpretation_id=%s AND ready',(identifier,)).fetchone()['n'],3)

    def test_dense_reference_is_reviewable_but_does_not_count_as_mapped_geometry(self):
        from rockingest_engine.interpretation_views import progress
        identifier,work,packet,graph=self.fixture(with_topo=True)
        graph['features']=[{**graph['features'][0],'kind':'topo_reference','subjectIds':['c'],
            'relatedFeatures':[],'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]},
            'meaning':'Dense diagram preserved as a reference; individual pitch lines are not mapped.'}]
        graph['claims'][0].update(featureId=None,evidence=['t1'])
        self.execute(work,k.bind_coverage(graph,packet))
        with connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM topo_features WHERE interpretation_id=%s AND ready',(identifier,)).fetchone())
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s AND ready AND NOT superseded',(root['version_id'],)).fetchall()
            reference=next(f for f in facts if f['field']=='topo_reference')
            self.assertEqual(reference['value']['kind'],'topo_reference')
            self.assertEqual(reference['citation']['locator']['featureGeometry'],graph['features'][0]['geometry'])
            self.assertFalse(any(f['field']=='topo_line' for f in facts))
            status=progress(db,root['version_id'])
            self.assertEqual(status['referenceImages'],1)
            self.assertEqual(status['readyFeatures'],0)
            self.assertFalse(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s',(reference['id'],)).fetchone())

    def test_map_positions_are_reviewable_when_climb_definitions_are_on_other_pages(self):
        # Baía map: 85 independently checked problem markers were retained as
        # geometry but not projected as facts because the map references climbs.
        identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        graph['claims']=[]
        graph['entities'][1]['definitionEvidence']=[]
        for item in graph['features']:
            item['kind']='map_marker'
        for item in graph['coverage']:item['claimIds']=[]
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND subject_kind='problem' AND ready AND NOT superseded",(root['version_id'],)).fetchall()
            self.assertEqual([f['field'] for f in facts],['map_position','map_position'])
            self.assertEqual({f['value']['label'] for f in facts},{'a','b'})
            self.assertTrue(all(f['value']['subjectKeys']==[f['subject_key']] for f in facts))
            for fact in facts:
                self.assertEqual(fact['citation']['locator']['featureGeometry'],fact['value']['geometry'])
            self.assertEqual(root['state'],'complete')

    def test_bad_claim_retains_good_checks_and_delta_review_does_not_repeat_them(self):
        identifier,work,packet,graph=self.fixture();graph['claims'][0]['value']='wrong'
        self.execute(work,graph);review=self.next_work(identifier)
        assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target'] in ('claim:grade3','coverage:t1'): check['status']='rejected'
        assessment['findings']=[{'target':'claim:grade3','property':'value','code':'unsupported_value','evidence':['t1'],
                                'reason':'Source says 6c+.','resolution':'Restore the printed grade.'}]
        self.execute(str(review['id']),assessment)
        repair=self.next_work(identifier);self.assertEqual(repair['kind'],'repair_interpretation')
        patch_output={'baseRevision':repair['input']['revisionId'],**{'upsert'+key.title():[] for key in k.COLLECTIONS},
                      **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        patch_output['upsertClaims']=[{**graph['claims'][0],'value':'6c+'}]
        self.execute(str(repair['id']),patch_output)
        delta=self.next_work(identifier)
        self.assertNotIn('entity:c',delta['input']['targets']);self.assertNotIn('entity:3',delta['input']['targets'])
        dispositions=[{'id':f['id'],'status':'resolved','reason':'Printed grade restored; coverage now supported.'} for f in delta['input']['findings']]
        self.execute(str(delta['id']),self.accepted(delta,dispositions))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_complete_native_patch_checkpoint_survives_timeout_and_requires_review(self):
        identifier,work,packet,graph=self.fixture()
        graph['claims'][0]['value']='6b+'
        self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        repair=self.next_work(identifier)
        self.assertEqual(repair['kind'],'repair_interpretation')
        delta={'baseRevision':repair['input']['revisionId'],
               **{'upsert'+key.title():[] for key in k.COLLECTIONS},
               **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        delta['upsertClaims']=[{**graph['claims'][0],'value':'6c+'}]
        failure=RuntimeError('agent_timeout');failure.raw_output=json.dumps(delta);failure.attempt_id=uid()
        with patch('rockingest_engine.provider.invoke',side_effect=failure):
            result=engine.perform(repair,{'configuration':{}})
        self.assertFalse(result.get('formatFailure'))
        self.assertFalse(result['provider']['parseSuccess'])
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(repair['version_id'],)).fetchone()
            engine.commit(db,repair,version,result)
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb(result),repair['id']))
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'verifying')
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version['id'],)).fetchone())
        review=self.next_work(identifier);self.assertEqual(review['kind'],'review_interpretation')
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            fact=db.execute("SELECT value FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version['id'],)).fetchone()
            self.assertEqual(fact['value'],'6c+')

    def test_verified_relationship_correction_updates_index_without_changing_approval(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            known={e['source_label']:e['key'] for e in db.execute('SELECT key,source_label FROM entities WHERE version_id=%s',(row['version_id'],))}
            grade=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade'",(row['version_id'],)).fetchone()
            decision=uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (decision,uid(),grade['id'],uid(),grade['fact_sha256'],grade['evidence_sha256'],Jsonb(grade['value'])))
            approved=db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone()
            # Reproduce a fallible legacy index. Exact fact/decision records stay intact.
            db.execute("UPDATE entities SET kind='sector' WHERE key=%s",(known['C'],))
            db.execute('UPDATE entities SET parent_key=NULL WHERE key=%s',(known['3'],))
            packet['identities']=engine.identities(db,row['version_id'],packet)
            for item in graph['entities']:item['existingKey']=known[item['label']]
            correction=engine.work(db,row,'understand',packet)
        self.assertEqual(self.execute(correction,graph)['validation'],[])
        with connect() as db:
            # The previously accepted source graph already proves this rock is
            # a boulder. Readiness reconciliation also heals its fallible
            # derived index without inventing a new semantic check.
            self.assertEqual(db.execute('SELECT kind FROM entities WHERE key=%s',(known['C'],)).fetchone()['kind'],'boulder')
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone(),approved)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT kind FROM entities WHERE key=%s',(known['C'],)).fetchone()['kind'],'boulder')
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s',(known['3'],)).fetchone()['parent_key'],known['C'])
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(grade['id'],)).fetchone(),grade)
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone(),approved)
            corrections=db.execute("SELECT details FROM audit WHERE action='interpretation.identity_corrected' AND resource_id=%s",
                                   (identifier,)).fetchall()
            # The reading corrects the rock's own kind. Its hierarchy is not the reading's:
            # verified relationship facts restore the climb's parent, audited as a projection.
            self.assertIn(known['C'],{r['details']['key'] for r in corrections})
            self.assertNotIn(known['3'],{r['details']['key'] for r in corrections})
            self.assertTrue(all('parent_key' not in r['details']['after'] for r in corrections))
            projected=db.execute("SELECT details FROM audit WHERE action='interpretation.parents_projected' AND resource_id=%s",
                                 (row['version_id'],)).fetchall()
            self.assertIn(known['3'],{key for r in projected for key in r['details']['keys']})
            from rockingest_engine import views
            source=db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id']
            subjects={s['key']:s for s in views.workspace(db,source)['subjects']}
            self.assertEqual(subjects[known['C']]['kind'],'boulder')
            self.assertEqual(subjects[known['3']]['parentKey'],known['C'])

    def test_paid_response_references_are_retrieved_only_from_its_source_version(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            version=db.execute('SELECT version_id FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['version_id']
            known={e['source_label']:e['key'] for e in db.execute('SELECT key,source_label FROM entities WHERE version_id=%s',(version,)).fetchall()}
            for item in graph['entities']:item['existingKey']=known[item['label']]
            supplied=engine.resolve_existing_references(db,version,packet,graph)
            self.assertEqual({e['key'] for e in supplied['identities']},set(known.values()))
            self.assertEqual(k.validate(graph,supplied),[])
            other=engine.resolve_existing_references(db,uid(),packet,graph)
            self.assertEqual(other['identities'],[])
            self.assertIn('unknown_existing_identity',{f['code'] for f in k.validate(graph,other)})

    def test_rejected_dependency_withholds_prior_facts_until_independently_cleared(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            original=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade'",(row['version_id'],)).fetchone()
            check=engine.work(db,row,'review_interpretation',packet,targets=['entity:c'],cycle='new-parent-concern')
        assessment={'checks':[{'target':'entity:c','status':'rejected','reason':'The parent needs another source check.'}],
            'findings':[{'target':'entity:c','property':'kind','code':'identity','evidence':['t1'],
                'reason':'Recheck the physical parent.','resolution':'Inspect the source heading.'}],'dispositions':[]}
        self.execute(check,assessment)
        with connect() as db:
            held=db.execute('SELECT * FROM facts WHERE id=%s',(original['id'],)).fetchone()
            self.assertFalse(held['ready'],'A grade with a rejected physical parent cannot remain review-ready.')
            self.assertTrue(held['superseded'])
            self.assertEqual((held['value'],held['fact_sha256'],held['citation']),
                             (original['value'],original['fact_sha256'],original['citation']))
        repair=self.next_work(identifier)
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+key.title():[] for key in k.COLLECTIONS},
            **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        self.execute(str(repair['id']),delta)
        review=self.next_work(identifier)
        dispositions=[{'id':f['id'],'status':'not_applicable','reason':'The original source confirms the parent.'}
                      for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        with connect() as db:
            restored=db.execute('SELECT * FROM facts WHERE id=%s',(original['id'],)).fetchone()
            self.assertTrue(restored['ready'],'Clearing a finding must restore the exact unchanged candidate.')
            self.assertFalse(restored['superseded'])
            self.assertEqual(restored['fact_sha256'],original['fact_sha256'])
            self.assertEqual(db.execute("SELECT count(*) n FROM facts WHERE version_id=%s AND field='grade'",(row['version_id'],)).fetchone()['n'],1)

    def test_linked_feature_rejection_withholds_and_restores_exact_geometry_and_grade(self):
        identifier,work,packet,graph=self.fixture(with_topo=True);self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            grade=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade'",(row['version_id'],)).fetchone()
            features=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall()
            check=engine.work(db,row,'review_interpretation',packet,targets=['feature:b'],cycle='linked-feature-concern')
        self.execute(check,{'checks':[{'target':'feature:b','status':'rejected','reason':'Check the connected line.'}],
            'findings':[{'target':'feature:b','property':'geometry','code':'geometry','evidence':['i1'],
                'reason':'The connection needs rechecking.','resolution':'Inspect the original connection.'}],'dispositions':[]})
        with connect() as db:
            self.assertFalse(db.execute('SELECT ready FROM facts WHERE id=%s',(grade['id'],)).fetchone()['ready'])
            self.assertEqual(db.execute('SELECT count(*) n FROM topo_features WHERE interpretation_id=%s AND ready',(identifier,)).fetchone()['n'],0)
        repair=self.next_work(identifier)
        self.execute(str(repair['id']),{'baseRevision':repair['input']['revisionId'],
            **{'upsert'+key.title():[] for key in k.COLLECTIONS},
            **{'remove'+key.title():[] for key in k.COLLECTIONS}})
        review=self.next_work(identifier)
        self.execute(str(review['id']),self.accepted(review,[
            {'id':f['id'],'status':'not_applicable','reason':'The original source confirms the connection.'}
            for f in review['input']['findings']]))
        with connect() as db:
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(grade['id'],)).fetchone(),grade)
            self.assertEqual(db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall(),features)

    def spend_budget(self,db,identifier,packet,work_id):
        from rockingest_engine import interpretation_budget as budget
        for attempt in range(budget.limit(packet)):
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state) VALUES(%s,%s,%s,'fact_correction',%s,
                'anthropic','fixture',1,'{}','a',%s)''',(uid(),work_id,100+attempt,uid(),'failed'))

    def settlement(self,mode):
        from rockingest_engine import interpretation_budget as budget
        with connect() as db:
            budget.switch_settlement_mode(db,mode,'fixture',str(uid()))

    def test_exhausted_budget_holds_until_unverified_values_are_marked(self):
        # The user, 2026-11-20: "hold until marked". Nothing unaccepted is published; the root says it is held.
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        self.execute(str(review['id']),{'checks':[{'target':t,'status':'rejected' if t=='entity:c' else 'accepted',
            'reason':'Checked against the original source.'} for t in review['input']['targets']],
            'findings':[{'target':'entity:c','property':'parentId','code':'identity','evidence':['t1'],
                'reason':'The printed parent sector is not legible in this crop.','resolution':'Inspect the source heading.'}],'dispositions':[]})
        repair=self.next_work(identifier)
        with connect() as db:
            self.spend_budget(db,identifier,packet,repair['id'])
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('no call after the budget')):
            self.execute(str(repair['id']),{})
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual((row['state'],row['settled_reason'],row['settled_revision_id']),
                             ('complete','held:interpretation_budget_exhausted',None))
            self.assertFalse(db.execute("SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id "
                "WHERE p.interpretation_id=%s AND p.target='entity:c' AND f.ready AND NOT f.superseded",(identifier,)).fetchone())
        self.assertIsNone(self.next_work(identifier),'A held root queues no further model work.')

    def test_exhausted_budget_settles_for_human_review_without_another_call(self):
        self.settlement('settle');self.addCleanup(self.settlement,'hold')
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        reason='The printed parent sector is not legible in this crop.'
        self.execute(str(review['id']),{'checks':[{'target':t,'status':'rejected' if t=='entity:c' else 'accepted',
            'reason':'Checked against the original source.'} for t in review['input']['targets']],
            'findings':[{'target':'entity:c','property':'parentId','code':'identity','evidence':['t1'],
                'reason':reason,'resolution':'Inspect the source heading.'}],'dispositions':[]})
        repair=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,error_code) VALUES(%s,%s,99,'fact_correction',%s,
                'anthropic','fixture',1,'{}','a','failed','subscription_rate_limited')''',(uid(),repair['id'],uid()))
            from rockingest_engine import interpretation_budget as budget
            before=budget.used(db,row)
            self.spend_budget(db,identifier,packet,repair['id'])
            self.assertEqual(budget.used(db,row)-before,budget.limit(packet),'Rate-limited attempts are not spent.')
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('no call after the budget')):
            result=self.execute(str(repair['id']),{})
        self.assertEqual(result['budgetSettled']['calls'],result['budgetSettled']['budget'])
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual((row['state'],row['settled_revision_id']),('complete',row['revision_id']))
            self.assertIsNone(self.next_work(identifier),'A settled root queues no further model work.')
            disputed=db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND p.target='entity:c' AND f.ready AND NOT f.superseded''',(identifier,)).fetchall()
            self.assertTrue(disputed)
            self.assertTrue(all(f['uncertain'] and reason in f['verification_note'] for f in disputed))
            accepted=db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND p.target<>'entity:c' AND p.target NOT LIKE 'claim:%%' AND f.ready''',(identifier,)).fetchall()
            self.assertTrue(accepted and not any(f['uncertain'] for f in accepted))
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',
                (row['version_id'],)).fetchone()['n'],0,'Settlement never approves.')
            # Later automatic reconciliation keeps the settled facts visible.
            from rockingest_engine.interpretation_publish import reconcile
            reconcile(db,row,force=True)
            self.assertTrue(all(db.execute('SELECT ready FROM facts WHERE id=%s',(f['id'],)).fetchone()['ready'] for f in disputed))
            # A human recheck is new work with a fresh budget.
            engine.request_claim_recheck(db,identifier,['claim:grade3'],'Please check the grade again.',str(uid()))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertIsNone(row['settled_revision_id'])
            from rockingest_engine import interpretation_budget as budget
            self.assertIsNone(budget.exhausted(db,row,packet))

    def test_two_stagnant_rounds_change_strategy_without_manual_job(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            row={**row,'strategy':0,'stagnant_rounds':2}
            engine.queue_repair(db,row,packet,graph,cycle='context-change')
            actual=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(actual['strategy'],1)
            engine.queue_repair(db,{**actual,'stagnant_rounds':2},packet,graph,cycle='diagnosis')
            diagnostic=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND kind='diagnose_interpretation'",(identifier,)).fetchone()
            self.assertIsNotNone(diagnostic)

    def test_repeated_empty_timeouts_request_native_diagnosis_without_accepting_coverage(self):
        identifier,work,packet,_=self.fixture()
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertFalse(engine.recover_technical_failure(db,unit,'agent_timeout'))
            self.assertTrue(engine.recover_technical_failure(db,{**unit,'attempt':1,'error_code':'agent_timeout'},'agent_timeout'))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'diagnosing')
            self.assertEqual(engine.graph_for(db,row),k.empty_graph())
            self.assertFalse(engine.completion(db,row['version_id']))
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s',(row['version_id'],)).fetchone()['n'],0)
        self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')

    def test_repeated_provider_errors_replan_instead_of_retrying_forever(self):
        identifier,work,packet,_=self.fixture()
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertFalse(engine.recover_technical_failure(db,unit,'agent_provider_error'))
            self.assertFalse(engine.recover_technical_failure(db,{**unit,'attempt':1,'error_code':'agent_subscription_unavailable'},'agent_provider_error'))
            self.assertTrue(engine.recover_technical_failure(db,{**unit,'attempt':2,'error_code':'agent_provider_error'},'agent_provider_error'))
        self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')

    def test_provider_cutoff_on_a_long_call_replans_without_repeating_it(self):
        identifier,work,packet,_=self.fixture()
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertTrue(engine.recover_technical_failure(db,unit,'agent_provider_cutoff'))
        self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')

    def test_empty_native_artifact_requests_diagnosis_without_semantic_review_or_extraction_credit(self):
        from rockingest_engine.interpretation_views import page_status
        identifier,work,packet,graph=self.fixture()
        result=self.execute(work,{})
        self.assertTrue(result['unusableDraft'])
        self.assertEqual(blobs.read(result['rawResponseBlob']),b'{}')
        diagnostic=self.next_work(identifier)
        self.assertEqual(diagnostic['kind'],'diagnose_interpretation')
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(engine.graph_for(db,row),k.empty_graph())
            self.assertFalse(page_status(db,row['version_id'])[0]['extracted'])
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND kind='review_interpretation'",(identifier,)).fetchone())
            self.assertEqual(len(engine.findings(db,identifier)),1)
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s',(row['version_id'],)).fetchone()['n'],0)
        diagnosis={'reason':'The retained artifact contains no graph records.',
            'instructions':'Read the original source and produce its supported records.',
            'steps':[{'targets':['coverage:t1'],'evidence':['t1'],
                      'instructions':'Extract the physical boulder, climb, relationship and printed grade.'}]}
        self.execute(str(diagnostic['id']),diagnosis)
        repair=self.next_work(identifier)
        self.assertEqual(repair['kind'],'repair_interpretation')
        delta={'baseRevision':repair['input']['revisionId'],
               **{'upsert'+key.title():graph[key] for key in k.COLLECTIONS},
               **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        self.execute(str(repair['id']),delta)
        review=self.next_work(identifier)
        self.assertEqual(review['kind'],'review_interpretation')
        dispositions=[{'id':f['id'],'status':'resolved','reason':'Source extraction is now present and independently checked.'} for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        with connect() as db:
            self.assertTrue(page_status(db,row['version_id'])[0]['extracted'])
            self.assertTrue(page_status(db,row['version_id'])[0]['checked'])
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',
                                        (row['version_id'],)).fetchone()['n'],0)

    def test_non_factual_native_coverage_is_a_real_draft_and_still_requires_review(self):
        identifier,work,packet,_=self.fixture()
        graph=k.empty_graph();graph['coverage']=[{'anchorId':'t1','classification':'non_factual',
            'claimIds':[],'featureIds':[],'reason':'Synthetic editorial-only fixture classification.'}]
        result=self.execute(work,graph)
        self.assertNotIn('unusableDraft',result)
        self.assertEqual(self.next_work(identifier)['kind'],'review_interpretation')

    def test_partial_empty_native_checkpoint_is_not_interpreted_as_source_coverage(self):
        identifier,work,_,_=self.fixture()
        with connect() as db:unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        failure=RuntimeError('agent_incomplete_output');failure.raw_output='{}\n';failure.attempt_id=uid()
        with patch('rockingest_engine.provider.invoke',side_effect=failure):
            result=engine.perform(unit,{'configuration':{}})
        self.assertTrue(result['unusableDraft'])
        self.assertEqual(blobs.read(result['rawResponseBlob']),b'{}\n')
        self.assertNotIn('graph',result)

    def test_empty_native_review_enters_bounded_recovery_without_becoming_a_check(self):
        identifier,work,_,graph=self.fixture();self.execute(work,graph)
        for _ in range(2):
            review=self.next_work(identifier)
            result=self.execute(str(review['id']),{'checks':[],'findings':[],'dispositions':[]})
            self.assertTrue(result['formatFailure'])
        self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',(identifier,)).fetchone()['n'],0)

    def test_review_capacity_failure_reduces_checks_and_keeps_the_candidate(self):
        identifier,work,_,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            self.assertTrue(engine.recover_technical_failure(db,{**review,'attempt':1,'error_code':'agent_timeout'},'agent_timeout'))
        smaller=self.next_work(identifier)
        self.assertEqual(smaller['kind'],'review_interpretation')
        self.assertEqual(smaller['input']['revisionId'],review['input']['revisionId'])
        self.assertLess(len(smaller['input']['targets']),len(review['input']['targets']))
        self.execute(str(smaller['id']),self.accepted(smaller))
        remaining=self.next_work(identifier)
        self.assertEqual(set(remaining['input']['targets']),set(review['input']['targets'])-set(smaller['input']['targets']))

    def test_scoped_plan_cannot_complete_before_remaining_steps_execute(self):
        identifier,work,_,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            data={**review['input'],'repairPlan':[{'targets':['claim:grade3'],'evidence':['t1'],'instructions':'Verify the remaining qualifier.'}]}
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(data),review['id']))
        self.execute(str(review['id']),self.accepted(review))
        next_step=self.next_work(identifier)
        self.assertEqual(next_step['kind'],'repair_interpretation')
        self.assertEqual(next_step['input']['instructions'],'Verify the remaining qualifier.')

    def test_partial_verification_rechecks_remainder_without_rewriting_candidate(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);assessment=self.accepted(review)
        retained=assessment['checks'][:2];assessment['checks']=retained
        self.execute(str(review['id']),assessment)
        remainder=self.next_work(identifier)
        self.assertEqual(remainder['kind'],'review_interpretation')
        self.assertFalse(set(c['target'] for c in retained)&set(remainder['input']['targets']))
        self.assertEqual(review['input']['revisionId'],remainder['input']['revisionId'])
        with connect() as db:self.assertEqual(engine.findings(db,identifier),[])

    def test_repeated_format_failure_moves_to_native_diagnosis(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        for _ in range(2):
            unit=self.next_work(identifier)
            with connect() as db:
                version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
                result={'formatFailure':True,'rawResponseBlob':blobs.put(b'incomplete response'),
                    'responseSchema':k.REVIEW_SCHEMA,'responseKind':'review_interpretation'}
                engine.commit(db,unit,version,result)
                db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb(result),unit['id']))
        self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')

    def test_conflicting_verified_readings_require_reconciliation_before_completion(self):
        from rockingest_engine import interpretation_reconcile
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        second=uid();page=uid();other=copy.deepcopy(packet)
        other['anchors'][0].update(id='t2',pageId=page,text='Boulder C. 3. Alicate de Crimpar - 6b+.')
        sha=blobs.put(other['anchors'][0]['text'].encode());other['anchors'][0]['sourceSha256']=sha
        other['targets']=['t2'];other['sourceKey']='second-edition'
        alternate=copy.deepcopy(graph)
        for entity in alternate['entities']:entity['evidence']=['t2']
        alternate['claims'][0].update(evidence=['t2'],value='6b+')
        alternate['coverage'][0]['anchorId']='t2'
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            capture=add_unit(db,row['version_id'],'page','second-edition',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                       (page,row['version_id'],capture,'Second edition',other['anchors'][0]['text'],sha,sha))
            db.execute('INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,2)',
                (second,row['version_id'],'second-edition',blobs.put(canonical(other)),Jsonb([page])))
            second_row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            second_work=engine.work(db,second_row,'understand',other)
        self.execute(second_work,alternate)
        review=self.next_work(second);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertTrue(interpretation_reconcile.prepare(db,row['version_id']))
            self.assertFalse(engine.completion(db,row['version_id']))
            reconciliation=db.execute('SELECT * FROM interpretation_reconciliations WHERE version_id=%s',(row['version_id'],)).fetchone()
            self.assertEqual(len(reconciliation['input_fact_ids']),2)
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))
            resolution=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(reconciliation['interpretation_id'],)).fetchone()
            bundled=json.loads(blobs.read(resolution['evidence_blob']))
            self.assertEqual({r['value'] for r in bundled['reconciliation']['readings']},{'6c+','6b+'})
            self.assertEqual(set(bundled['targets']),{'t1','t2'})
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE id=ANY(%s::uuid[]) AND ready',
                (reconciliation['input_fact_ids'],)).fetchone()['n'],0)
            engine.activate(db,resolution)
        combined=copy.deepcopy(graph)
        for entity in combined['entities']:
            entity['evidence']=['t1','t2'];entity['definitionEvidence']=['t1','t2']
        combined['claims'][0].update(value=None,evidence=['t1','t2'],uncertain=True,
            note='The two source editions give different grades.',alternatives=[
                {'value':'6c+','evidence':['t1']},{'value':'6b+','evidence':['t2']}])
        combined['coverage']=[{**graph['coverage'][0],'anchorId':anchor} for anchor in ('t1','t2')]
        pending=self.next_work(str(resolution['id']));self.execute(str(pending['id']),combined)
        review=self.next_work(str(resolution['id']));self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))
            self.assertTrue(engine.completion(db,row['version_id']))
            facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual(len(facts),1)
            self.assertTrue(facts[0]['uncertain'])
            self.assertIsNone(facts[0]['value']['value'])
            self.assertEqual({a['value'] for a in facts[0]['value']['alternatives']},{'6c+','6b+'})

    def test_manifest_activation_retains_originals_and_page_progress_is_not_job_count(self):
        from rockingest_engine import views
        from rockingest_engine.db import schedule_next
        identifier,work,packet,graph=self.fixture()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=(SELECT version_id FROM interpretation_units WHERE id=%s)',(identifier,)).fetchone()
            original=version['original_blob']
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(k.RECIPE,))
            schedule_next(db,version['id'])
            status=views.page_status_rows(db,version['id'])
            self.assertEqual(len(status),1);self.assertEqual(status[0]['pending'],1)
            self.assertFalse(status[0]['checked'])
            source=db.execute('SELECT * FROM sources WHERE id=%s',(version['source_id'],)).fetchone()
            progress=views.source_row(db,source,version,processing_details=True,interpretation=True)['progress']
            self.assertEqual(progress['interpretation']['units']['total'],1)
            self.assertEqual(progress['extraction']['completed'],0)
        self.execute(work,graph);review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            schedule_next(db,version['id'])
            workspace=views.workspace(db,source['id'],interpretation=True)
            self.assertEqual(workspace['interpretation']['progress']['units']['complete'],1)
            self.assertTrue(views.page_status_rows(db,version['id'])[0]['checked'])
            self.assertEqual(db.execute('SELECT original_blob FROM versions WHERE id=%s',(version['id'],)).fetchone()['original_blob'],original)
            db.execute('UPDATE settings SET interpretation_recipe=NULL WHERE id=1')

    def test_completed_subset_cannot_claim_a_whole_source_complete(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertTrue(engine.completion(db,row['version_id']))
            capture=add_unit(db,row['version_id'],'page','not-yet-interpreted',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            page=db.execute('SELECT * FROM pages WHERE id=%s',(packet['anchors'][0]['pageId'],)).fetchone()
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                (uid(),row['version_id'],capture,'Unowned page',page['text'],page['blob'],page['sha256']))
            self.assertFalse(engine.completion(db,row['version_id']))

    def test_supplemental_maps_do_not_reopen_a_finished_source(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertTrue(engine.completion(db,row['version_id']))
            for kind,stage in [('map_calibration',''),('map_calibration','access_reading'),('topo_repair','')]:
                add_unit(db,row['version_id'],kind,uid(),{'stage':stage,'pageId':packet['anchors'][0]['pageId']})
            self.assertTrue(engine.completion(db,row['version_id']))
            add_unit(db,row['version_id'],'verify',uid(),{})
            self.assertFalse(engine.completion(db,row['version_id']))

    def test_same_source_bytes_cannot_reuse_legacy_interpretation_completion(self):
        from rockingest_engine.versions import previous_identical
        identifier,work,_,_=self.fixture()
        with connect() as db:
            row=db.execute('SELECT * FROM versions WHERE id=(SELECT version_id FROM interpretation_units WHERE id=%s)',(identifier,)).fetchone()
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s',(row['id'],))
            next_version={**row,'id':uid(),'number':row['number']+1}
            self.assertIsNotNone(previous_identical(db,next_version))
            db.execute('UPDATE settings SET interpretation_recipe=%s WHERE id=1',(k.RECIPE,))
            self.assertIsNone(previous_identical(db,next_version))
            db.execute("UPDATE interpretation_runs SET state='complete' WHERE version_id=%s",(row['id'],))
            self.assertEqual(previous_identical(db,next_version)['id'],row['id'])
