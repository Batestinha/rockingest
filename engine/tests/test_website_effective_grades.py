from copy import deepcopy
from unittest import TestCase
from unittest.mock import MagicMock, patch
from website_effective_grades import selected, stage


class ScopedEffectiveGradeTests(TestCase):
    def fixture(self, grade='6c'):
        edition = {'id':'edition','source_id':'provider'}
        publisher = dict(collection='table',sourceSectorId='sector',sourceRowId='row')
        entry = dict(place='Some wall',label='12',name='Route',
                     table=[dict(citation=dict(language=language),publisherRecord=publisher,
                                 fields={'#':'12','Sub Sector':'Some wall','Type':'Single','Grade':grade})
                            for language in ('pt','en')],
                     legends=[dict(slot=3,label='12',slug='photo.jpg',grade=grade,printedGrade=grade,
                                   citation=dict(language=language)) for language in ('pt','en')])
        entity = dict(kind='route',key='entity',citation=dict(locator=dict(publisherRecord=publisher)))
        original = 'a'*64; image='b'*64
        plates = {3:dict(original=dict(original=original,image=image,url='photo-url'),
                         gallery=dict(slug='photo.jpg'),reading=dict(originalSha256=original))}
        row = dict(field='grade',subject_key='entity',source_subject_id='subject',recipe='website-publisher-row-v1',
                   version_id='edition',subject_kind='route',ready=True,removed=False,superseded=False,uncertain=False,
                   human_rejected=False,value=grade,delivery_revision_id='grade-revision',revision_operation='upsert',
                   revision_subject='subject',revision_version='edition',revision_value=grade,
                   revision_sha256='fingerprint',fact_sha256='fingerprint',page_id='page',unit_id='unit',
                   revision_field='grade',revision_kind='route',revision_uncertain=False,
                   page_sha256=original,citation=dict(sourceDocumentId='edition',pageId='page',sourceText=grade,
                    locator=dict(evidenceKind='visual',sourceSha256=original,sourceOriginalSha256=original,
                                 imageSha256=image,sourceUrl='photo-url',gallerySlot=3,printedLabel='12',
                                 region=dict(x=.2,y=.2,width=.1,height=.04))))
        row['revision_citation']=deepcopy(row['citation'])
        return edition, {'subject':entry},{'subject':entity},plates,row

    def test_positive_scale_range_and_no_scalar_for_other_source_kinds(self):
        for grade in ('6c','7a+','6b/c'):
            v,entries,entities,photos,row=self.fixture(grade)
            self.assertEqual(selected([row],{'grade-revision'},entries,entities,v,photos),
                             {'subject':(row,'FRENCH')})
        for grade in ('V+','?','Proj. (7a?)','6a, 6b','A0/6a','6'):
            v,entries,entities,photos,row=self.fixture(grade)
            self.assertFalse(selected([row],{'grade-revision'},entries,entities,v,photos))
        v,entries,entities,photos,row=self.fixture()
        entities['subject']['kind']='problem'
        self.assertFalse(selected([row],{'grade-revision'},entries,entities,v,photos))

    def test_references_and_conflicting_current_facts_are_required(self):
        v,entries,entities,photos,row=self.fixture()
        approved={'grade-revision'}
        cases=[{'human_rejected':True},{'revision_operation':'retract'},{'revision_subject':'another'},
               {'revision_version':'other-edition'},{'revision_sha256':'changed'},{'page_sha256':'other'},
               {'revision_citation':{}},{'revision_field':'source_table_grade'},{'revision_uncertain':True},
               {'subject_key':'wrong-entity'},{'uncertain':True},{'recipe':'reviewer-edit-v1'}]
        for changes in cases:
            self.assertFalse(selected([{**row,**changes}],approved,entries,entities,v,photos),changes)
        self.assertFalse(selected([row],set(),entries,entities,v,photos))
        altered=deepcopy(row);altered['citation']['locator']['sourceOriginalSha256']='other'
        self.assertFalse(selected([altered],approved,entries,entities,v,photos))
        altered=deepcopy(row);altered['citation']['locator']['printedLabel']='2'
        self.assertFalse(selected([altered],approved,entries,entities,v,photos))
        altered=deepcopy(entries);altered['subject']['legends'][0]['printedGrade']='6b'
        self.assertFalse(selected([row],approved,altered,entities,v,photos))
        altered=deepcopy(entries);altered['subject']['table'][0]['publisherRecord']['sourceRowId']='other-row'
        # Rebuild the original entity independently: the input reader must not
        # accidentally share fixture dictionaries and hide a cross-row check.
        _,_,original_entities,_,_=self.fixture()
        self.assertFalse(selected([row],approved,altered,original_entities,v,photos))
        self.assertFalse(selected([row,{**row,'field':'grade','value':'7a'}],approved,entries,entities,v,photos))
        self.assertFalse(selected([row,{**row,'field':'source_grade_finding','value':{'kind':'unclear'}}],
                                  approved,entries,entities,v,photos))
        self.assertTrue(selected([row,{**row,'field':'source_grade_finding','value':{'kind':'misread'}}],
                                 approved,entries,entities,v,photos))
        self.assertFalse(selected([row,{**row,'field':'grade_system','value':'UIAA','removed':True}],
                                  approved,entries,entities,v,photos))

    def test_only_exact_approved_successor_retires_old_unclear_finding(self):
        v,entries,entities,photos,grade=self.fixture('7a+')
        old={**grade,'field':'source_grade_finding','delivery_revision_id':'old-unclear',
             'value':{'kind':'unclear','entryGrade':'7a+','printed':'7a','page':3},
             'observation_id':'finding','revision':1}
        corrected={**old,'delivery_revision_id':'accepted-misread','revision':2,'revision_previous':'old-unclear',
                   'value':{**old['value'],'kind':'misread'},'revision_field':'source_grade_finding'}
        corrected['revision_value']=deepcopy(corrected['value'])
        corrected['revision_citation']=deepcopy(corrected['citation'])
        args=(entries,entities,v,photos)
        approved={'grade-revision','accepted-misread'}
        self.assertTrue(selected([grade,old,corrected],approved,*args))
        self.assertFalse(selected([grade,old,corrected],{'grade-revision'},*args))
        self.assertFalse(selected([grade,old,corrected],approved|{'old-unclear'},*args))
        for changes in ({'observation_id':'other'},{'revision_previous':'other'},{'revision':3},
                        {'revision_subject':'another'},{'revision_citation':{}},{'human_rejected':True},
                        {'value':{**corrected['value'],'printed':'6a'}},{'page_id':'another'}):
            self.assertFalse(selected([grade,old,{**corrected,**changes}],approved,*args),changes)

    def test_foreground_release_proof_includes_the_new_reader_and_existing_notation_rule(self):
        from rockingest_engine.source_imports import WEB_MODULES, PDF_MODULES
        self.assertIn('website_effective_grades', WEB_MODULES)
        self.assertIn('rockingest_engine.roped_grades', WEB_MODULES)
        self.assertNotIn('website_effective_grades', PDF_MODULES)

    def test_existing_approval_selection_and_ordinary_writer_noop_on_replay(self):
        version,entries,entities,photos,row=self.fixture()
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[row]
        writer=MagicMock()
        with patch('website_effective_grades.climb_assembly.approved_rows',return_value=[{'revision_id':'grade-revision'}]) as approvals:
            result=stage(db,version,entries,entities,photos,{},writer)
            self.assertEqual(result,[{'sourceSubjectId':'subject','system':'FRENCH','grade':'6c','gradeRevisionId':'grade-revision'}])
            approvals.assert_called_once_with(db,'edition',['subject'],revision_ids=True)
            args=writer.call_args.args
            self.assertEqual(args[2],'unit')
            self.assertEqual(args[5]['locator']['gradeSystemGradeRevisionId'],'grade-revision')
            self.assertEqual(args[6],{'grade_system':'FRENCH'})
            self.assertEqual(args[5]['sourceText'],'6c')
            db.execute.return_value.fetchall.return_value=[row,{**row,'field':'grade_system','value':'FRENCH'}]
            self.assertEqual(stage(db,version,entries,entities,photos,{},writer),[])
            writer.assert_called_once()
