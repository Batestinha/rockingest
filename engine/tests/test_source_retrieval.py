import copy
import unittest

from rockingest_engine import source_retrieval


def anchor(identifier,text,kind='text'):
    return {'id':identifier,'kind':kind,'text':text,'pageId':identifier,'headings':[]}


class OriginalSourceRetrievalTests(unittest.TestCase):
    def test_native_resolution_retrieves_the_requested_original_image_for_its_target(self):
        packet,graph=self.identity_case();packet['identities']=[]
        missing='ie69d7cbf8992569'
        original={**anchor(missing,'','image'),'imageSha256':'a'*64}
        findings=[{'target':'entity:climb','evidence':['target'],
                   'reason':'The defining original is still absent.',
                   'resolution':'Inspect original '+missing+' before assigning the physical boulder.'},
                  {'target':'entity:other','evidence':[],
                   'reason':'Unrelated original i111111111111111','resolution':''}]
        before=copy.deepcopy((packet,graph,findings))
        refs=source_retrieval.image_references(packet,graph,['entity:climb'],findings)
        self.assertIn(missing,refs,'A native request for an absent original must reach image lookup')
        self.assertNotIn('i111111111111111',refs)
        result=source_retrieval.identity_images(packet,[original],graph,['entity:climb'],findings)
        self.assertIn(original,result['anchors'])
        self.assertEqual(result['identityImageAttachments'],[missing])
        self.assertEqual(result['targets'],packet['targets'])
        self.assertEqual((packet,graph,findings),before)

    def test_requested_images_keep_the_original_budget_and_exact_identifier_boundary(self):
        packet,graph=self.identity_case();packet['identities']=[]
        ids=['i'+str(n)*15 for n in range(6)]
        pool=[{**anchor(ref,'','image'),'imageSha256':str(n)*64} for n,ref in enumerate(ids)]
        findings=[{'target':'entity:climb','evidence':[],
                   'reason':'Missing originals '+', '.join(ids),
                   'resolution':'Invalid IDs xi777777777777777 and i8888888888888888 are not lookups.'}]
        refs=source_retrieval.requested_references(findings)
        self.assertEqual(refs,set(ids))
        result=source_retrieval.identity_images(packet,pool,graph,['entity:climb'],findings)
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertEqual(result['identityImageContext']['requiredDeferred'],ids[4:])
        self.assertEqual(result['targets'],packet['targets'])

    def test_native_finding_can_request_an_absent_original_in_its_resolution(self):
        refs=source_retrieval.requested_references([{
            'evidence':['t111111111111111'],
            'reason':'The original t222222222222222 is absent.',
            'resolution':'Read t333333333333333 before changing the record. '
                'Not a valid ID: t3333333333333334, xt444444444444444.'}],
            ['t555555555555555','image-context'])
        self.assertEqual(refs,{'t111111111111111','t222222222222222',
            't333333333333333','t555555555555555','image-context'})

    def test_explicit_original_precedes_lexical_matches_without_promoting_context(self):
        packet={'targets':['target'],'anchors':[anchor('target','Alpha wall')],'identities':[]}
        graph={'entities':[],'claims':[],'coverage':[],'features':[]}
        original=anchor('t222222222222222','Closed unless accompanied by the landowner.')
        distractions=[anchor('noise'+str(i),'Alpha wall '*10) for i in range(10)]
        before=copy.deepcopy(packet)
        result=source_retrieval.enrich(packet,[*distractions,original],graph=graph,
            maximum=200,requested=[original['id']])
        self.assertIn(original,result['anchors'])
        self.assertEqual(result['targets'],['target'])
        self.assertEqual(packet,before)
        self.assertEqual(graph,{'entities':[],'claims':[],'coverage':[],'features':[]})
        self.assertNotIn('identitySupportAnchors',result)
        self.assertEqual(source_retrieval.enrich(result,[original],graph=graph,
            maximum=200,requested=[original['id']]),result)

    def test_explicit_request_preserves_full_cited_passages_and_the_context_budget(self):
        cited=anchor('cited','The complete cited restriction. '*12)
        original=anchor('t222222222222222','Only when the tide permits a safe return.')
        packet={'targets':['target'],'anchors':[anchor('target','A wall'),cited]}
        graph={'entities':[{'name':'Wall','label':'','evidence':['cited']}],
            'claims':[],'coverage':[],'features':[]}
        result=source_retrieval.enrich(packet,[original],graph=graph,maximum=100,
            requested=[original['id']])
        self.assertIn(cited,result['anchors'])
        self.assertNotIn(original,result['anchors'])
        self.assertEqual(result['targets'],['target'])

    def test_symbol_descriptions_retrieve_the_original_global_legend_and_keep_it_on_repeated_handoffs(self):
        packet={'targets':['photo'],'anchors':[anchor('photo','Cabo wall photograph','image')],
                'identities':[]}
        graph={'entities':[],'claims':[],'coverage':[],
            'features':[{'id':'star','kind':'symbol','label':'*',
                         'meaning':'A red asterisk; its technical meaning is unknown.'}]}
        legend=anchor('legend','A red asterisk marks a fixed anchor point along these routes.')
        unrelated=[anchor('other'+str(i),'Unrelated access information.') for i in range(25)]
        before=copy.deepcopy(packet)
        old=source_retrieval.enrich(packet,[legend,*unrelated],graph=graph)
        self.assertNotIn(legend,old['anchors'],'Reproduce entity-only context retrieval')
        result=source_retrieval.enrich(packet,[legend,*unrelated],graph=graph,feature_context=True)
        self.assertIn(legend,result['anchors'])
        self.assertEqual(result['featureSourceContext']['star'],['legend'])
        self.assertEqual(result['targets'],['photo'])
        repeated=source_retrieval.enrich(result,[legend,*unrelated],graph=graph,feature_context=True)
        self.assertIn(legend,repeated['anchors'])
        self.assertEqual(repeated['featureSourceContext']['star'],['legend'])
        self.assertEqual(packet,before)

    def test_feature_context_budget_ranks_symbol_terms_before_entity_name_overlap(self):
        packet={'targets':['photo'],'anchors':[anchor('photo','Alpha wall photograph','image')],
                'identities':[]}
        graph={'entities':[{'name':'Alpha','label':'wall'}],'claims':[],'coverage':[],
            'features':[{'id':'star','kind':'symbol','label':'*',
                         'meaning':'A red asterisk; meaning unknown.'}]}
        legend=anchor('legend','A red asterisk marks a fixed anchor point.')
        distractions=[anchor('other'+str(i),'Alpha wall red '+('Alpha wall '*50)) for i in range(20)]
        result=source_retrieval.enrich(packet,[legend,*distractions],graph=graph,
                                       maximum=1200,feature_context=True)
        self.assertIn(legend,result['anchors'])
        self.assertIn('legend',result['featureSourceContext']['star'])

    def identity_case(self):
        packet={'targets':['target'],'anchors':[anchor('target','Alica')],
            'identities':[{'key':'known','kind':'problem','name':'Alica','label':'3','parent_key':None,
                           'citation':{'anchorId':'exact-source'}}]}
        graph={'entities':[{'id':'climb','kind':'problem','name':'Alica','label':'3','parentId':None,
                           'existingKey':None,'evidence':['target'],'definitionEvidence':[]}],
               'claims':[],'features':[],'coverage':[]}
        return packet,graph

    def test_exact_identity_support_is_retrieved_even_without_lexical_overlap(self):
        packet,graph=self.identity_case();before=copy.deepcopy(packet)
        original=anchor('exact-source','The linked place is not open in winter.')
        result=source_retrieval.enrich(packet,[original],graph=graph)
        self.assertIn(original,result['anchors'])
        self.assertEqual(result['targets'],['target'])
        self.assertEqual(result['identitySupportAnchors'],['exact-source'])
        self.assertEqual(result['identitySupportPolicy'],source_retrieval.IDENTITY_SUPPORT_POLICY)
        self.assertEqual(packet,before)

    def test_identity_support_cannot_discard_cited_context_or_exceed_its_budget(self):
        packet,graph=self.identity_case()
        cited=anchor('cited','A complete paragraph including its restriction. '*50)
        packet['anchors'].append(cited);graph['entities'][0]['evidence'].append('cited')
        result=source_retrieval.enrich(packet,[anchor('exact-source','Unrelated wording.')],
                                       graph=graph,maximum=100)
        self.assertIn(cited,result['anchors'])
        self.assertNotIn('exact-source',[a['id'] for a in result['anchors']])
        self.assertEqual(result['targets'],['target'])

    def test_matching_identity_support_renews_relationships_without_rechecking_geometry(self):
        from rockingest_engine import identity_checks
        packet,graph=self.identity_case()
        base={'entity:climb':'entity-hash','coverage:target':'coverage-hash',
              'feature:line':'line-hash','claim:grade':'grade-hash'}
        before=identity_checks.dependencies(graph,packet,base)
        result=source_retrieval.enrich(packet,[anchor('exact-source','A different original passage.')],graph=graph)
        after=identity_checks.dependencies(graph,result,base)
        self.assertNotEqual(before['entity:climb'],after['entity:climb'])
        self.assertEqual(before['coverage:target'],after['coverage:target'])
        self.assertEqual(before['feature:line'],after['feature:line'])
        self.assertEqual(before['claim:grade'],after['claim:grade'])
        self.assertEqual(after,identity_checks.dependencies(graph,
            source_retrieval.enrich(result,[anchor('exact-source','A different original passage.')],graph=graph),base))

    def test_original_identity_images_remain_context_with_bounded_and_exact_attachment_mapping(self):
        from rockingest_engine import interpretation
        packet,graph=self.identity_case();packet['identities']=[];graph['entities']=[];pool=[]
        for i in range(5):
            key='k'+str(i);ref='photo'+str(i);identifier='subject'+str(i)
            graph['entities'].append({'id':identifier,'kind':'problem','name':'Alica'+str(i),
                'label':str(i),'parentId':None,'existingKey':key,'evidence':['target']})
            packet['identities'].append({'key':key,'kind':'problem','name':'Alica'+str(i),
                'label':str(i),'parent_key':None,'citation':{'anchorId':ref}})
            pool.append({**anchor(ref,'','image'),'imageSha256':str(i)*64,
                         'originalImageSha256':str(i+1)*64})
        before=copy.deepcopy(packet)
        result=source_retrieval.identity_images(packet,pool,graph,['entity:'+e['id'] for e in graph['entities']])
        self.assertEqual(result['targets'],['target'])
        self.assertEqual(packet,before)
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertEqual(result['identityImageContext']['deferred'],['photo4'])
        visible=interpretation.prompt_packet(result,False)
        self.assertEqual(visible['imageAttachments'],[{'anchorId':'photo'+str(i),'attachment':i+1} for i in range(4)])
        self.assertEqual([a['id'] for a in interpretation.attached_images(result)],['photo'+str(i) for i in range(4)])
        # A native scoped step requests the deferred original without losing
        # the earlier anchors needed by immutable candidate/check references.
        scoped=source_retrieval.identity_images(result,pool,graph,['entity:subject4'])
        self.assertEqual(scoped['identityImageAttachments'],['photo4'])
        self.assertEqual(scoped['identityImageContext']['deferred'],[])
        self.assertEqual({a['id'] for a in scoped['anchors']},{a['id'] for a in result['anchors']})
        self.assertEqual(interpretation.prompt_packet(scoped,False)['imageAttachments'],[{'anchorId':'photo4','attachment':1}])

    def test_explicit_comparison_original_has_priority_over_other_identity_images(self):
        packet,graph=self.identity_case();pool=[];packet['identities']=[];graph['entities']=[]
        for i in range(6):
            identifier='subject'+str(i);key='k'+str(i);ref='photo'+str(i)
            graph['entities'].append({'id':identifier,'kind':'problem','name':'Alica'+str(i),
                'label':str(i),'parentId':None,'existingKey':key,'evidence':['target']})
            packet['identities'].append({'key':key,'kind':'problem','name':'Alica'+str(i),
                'label':str(i),'parent_key':None,'citation':{'anchorId':ref}})
            pool.append({**anchor(ref,'','image'),'imageSha256':str(i)*64})
        packet['identityComparisons']={'questions':[{'target':'entity:subject5',
            'candidates':[{'key':'k5','anchorId':'photo5'}]}]}
        result=source_retrieval.identity_images(packet,pool,graph,['entity:'+e['id'] for e in graph['entities']])
        self.assertEqual(result['identityImageAttachments'][0],'photo5')
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertNotIn('photo5',result['identityImageContext']['deferred'])
        self.assertEqual(result['targets'],['target'])

    def test_target_images_are_always_attached_and_original_aliases_share_a_file(self):
        from rockingest_engine import interpretation
        packet,graph=self.identity_case()
        packet['anchors'].append({**anchor('target-image','','image'),'imageSha256':'t'*64})
        packet['targets'].append('target-image')
        packet['identityImageAttachments']=['context','alias']
        packet['anchors'] += [{**anchor(ref,'','image'),'imageSha256':'c'*64} for ref in ('context','alias')]
        self.assertEqual(interpretation.prompt_packet(packet,False)['imageAttachments'],[
            {'anchorId':'target-image','attachment':1},{'anchorId':'context','attachment':2},{'anchorId':'alias','attachment':2}])

    def test_retrieves_original_cross_article_context_without_promoting_it_to_target(self):
        target=anchor('target','Moedinhas is shown on this image.','image')
        local=anchor('local','This boulder is Moedinhas.')
        other=anchor('other','Moedinhas belongs to the Meca sector. The grade is not yet confirmed.')
        packet={'targets':['target'],'anchors':[target,local]};before=copy.deepcopy(packet)
        result=source_retrieval.enrich(packet,[other,anchor('unrelated','Unrelated history.')])
        self.assertIn(other,result['anchors'])
        self.assertEqual(result['targets'],['target'])
        self.assertEqual(packet,before)
        self.assertNotIn('unrelated',[a['id'] for a in result['anchors']])

    def test_cited_context_survives_tight_budget_without_truncating_qualifiers(self):
        cited=anchor('cited','Full cited source paragraph. '*30)
        packet={'targets':['target'],'anchors':[anchor('target','Alica','image'),cited]}
        graph={'entities':[{'name':'Alica','label':'','evidence':['cited'],'definitionEvidence':['cited']}]}
        result=source_retrieval.enrich(packet,[anchor('new','Alica has another name.')],graph=graph,maximum=100)
        self.assertIn(cited,result['anchors'])
        self.assertEqual(result['targets'],packet['targets'])

    def test_accented_identity_matches_original_text_without_rewriting_it(self):
        packet={'targets':['t'],'anchors':[anchor('t','Baía Mexilhoeiro')]}
        source=anchor('context','A Baia do Mexilhoeiro has access restrictions.')
        result=source_retrieval.enrich(packet,[source])
        self.assertIn(source,result['anchors'])


if __name__=='__main__':unittest.main()
