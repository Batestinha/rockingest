"""Producer-only controls. No signed owner proof, native result or geographic guess."""
from copy import deepcopy
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from rockingest_engine import reader_pending_assessments as pending,reader_delivery as reader,guide_legend_cliff as legend,climb_assembly
from rockingest_engine.db import digest
from test_reader_pending_delivery import candidate,VERSION,SUBJECT,CLIFF,ROOT,PLACE,SECTION,ident,fact

SECTOR=ident(80); SECTOR_SUBJECT=ident(81)
PHOTO_SHA='c'*64; PT_SHA='d'*64; EN_SHA='e'*64; STAGED_SHA='f'*64
PHOTO=SECTION+'/photo.jpg'; PT=SECTION; EN=SECTION+'?en'
REGION={'x':0.1,'y':0.2,'width':0.3,'height':0.2}

def case():
    sample=candidate(); root,cliff=sample['records']; fields=root['fields']
    fields.update(name='Route fourteen',sources=[{'sourceId':VERSION['source_id'],'subjectId':SUBJECT}],grade=None)
    fields['climb']['sectorId']=SECTOR
    cliff['fields']['parentId']=SECTOR
    sample['records'].append({'id':SECTOR,'evidenceIds':[],'fields':{'name':'Sector','kind':'SECTOR',
        'media':[],'sources':[{'sourceId':VERSION['source_id'],'subjectId':SECTOR_SUBJECT}]}})
    sample.update(dependencies=[SUBJECT,PLACE],evidenceRevisionIds=[ident(9),ident(10),ident(11)])
    scope={'section':SECTION,'complete':True,'holds':[],'originalSha256':VERSION['sha256'],
        'pages':[{'url':url,'sha256':ref,'language':lang,'links':[]} for url,ref,lang in [(PT,PT_SHA,'pt'),(EN,EN_SHA,'en')]],
        'images':[{'url':PHOTO,'sha256':PHOTO_SHA,'pageUrls':[PT,EN]}],'mapSha256':None}
    scope['evidenceSha256']=digest(scope)
    gallery=[{'language':lang,'sourceUrl':url,'sourceSha256':ref} for url,ref,lang in [(PT,PT_SHA,'pt'),(EN,EN_SHA,'en')]]
    proof={'name':fields['name'],'number':'14','cliffName':cliff['fields']['name'],'sourceSubjectId':SUBJECT,
           'cliffSourceSubjectId':PLACE,'sectorSourceSubjectId':SECTOR_SUBJECT,
           'sourceId':VERSION['source_id'],'editionId':VERSION['id'],'originalSha256':VERSION['sha256'],
           'section':SECTION,'publisherRows':[{'record':{'sourceRowId':'publisher-row'},'locator':c} for c in gallery],
           'original':{'imageUrl':PHOTO,'originalSha256':PHOTO_SHA,'pixels':[100,100],'routeRowBox':[10,20,40,40],
                       'heading':cliff['fields']['name'],'panelId':'panel-id','printedRow':{'number':'14'},'galleryCitations':gallery,
                       'slot':2,'traceRequirementId':ident(101)}}
    row={'subjectId':SUBJECT,'climbId':ROOT,'number':'14','websiteCliffAssociation':proof,
         'appearances':[{'slot':2,'originalSha256':PHOTO_SHA,'traceRequirementId':ident(101),'panel':{'panelId':'panel-id'},
                        'galleryFrame':{'sourceUrl':PHOTO,'stagedFrameSha256':STAGED_SHA,'pageId':ident(102),'page':3}}]}
    cite={'sourceDocumentId':VERSION['id'],'sourceText':proof['cliffName'],'pageId':ident(102),'pageNumber':3,'locator':{
        'publisherCliffLegend':proof,'panelAssociationKey':digest(proof),'sourceUrl':PHOTO,'sourceOriginalSha256':PHOTO_SHA,
        'sourceSha256':PHOTO_SHA,'imageSha256':STAGED_SHA,'region':REGION}}
    cite['evidenceSha256']=digest(cite)
    relation=fact(10,SUBJECT,'subject_relation',{'relation':'parent','targetSourceSubjectId':PLACE},uncertain=True,
        verificationNote=legend.NOTE,derivation={'recipe':legend.RECIPE+'/revision'},revisionId=ident(10),citation=cite)
    named=fact(11,PLACE,'name',proof['cliffName'])
    return sample,scope,row,relation,[relation,named,fact(9,SUBJECT,'source_label','14')]

class Projection:
    def __init__(self,row,relation):
        self.row=row;self.proof=deepcopy(row['websiteCliffAssociation']);self.stored=deepcopy(relation['payload'])
    def execute(self,sql,args):
        if 'FROM versions v' in sql:
            return SimpleNamespace(fetchone=lambda:{'entries':[self.row]})
        if 'FROM units WHERE version_id' in sql:
            val={'input':self.proof} if args==(VERSION['id'],legend.UNIT,digest(self.proof)) else None
            return SimpleNamespace(fetchone=lambda:val)
        if 'FROM source_fact_revisions' in sql:
            val={'payload':self.stored} if args==(ident(10),VERSION['id']) else None
            return SimpleNamespace(fetchone=lambda:val)
        raise AssertionError(sql)

class MarkedCliffPending(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('rockingest_engine.operation_modes.approves_doubts',return_value=True))
        # Ordinary stock question and all original raw bodies exercised by
        # scripts/qualification/studies/retained_marked_cliff_location.py.
        self.enterContext(patch.object(pending,'pending_question',return_value='1'*64))
        self.enterContext(patch.object(pending,'scope_locations',return_value=True))
        self.owner={'heads':[],'records':[],'aliases':[]}
    def bind(self,sample,scope,row,relation,rows,db=None,owner=None):
        return pending.binding(db or Projection(row,relation),VERSION,sample,rows,'location',scope=scope,
                               cliff_owner=self.owner if owner is None else owner)
    def test_exact_elected_mark_and_location_or_refuse(self):
        sample,scope,row,relation,rows=case()
        db=Projection(row,relation)
        original_grade=sample['records'][0]['fields']['grade']
        del sample['records'][0]['fields']['printedLabel'] # ordinary ROUTE projection hides the numeral
        # Simulate the exact approved_rows hot projection; the nominated
        # revision is reopened from storage rather than trusting a caller.
        relation['payload']['citation']={**relation['payload']['citation'],'sourceText':'','locator':{}}
        result=self.bind(sample,scope,row,relation,rows,db)
        self.assertIsNotNone(result)
        self.assertEqual(result['statement']['sourceAssessment']['evidenceIds'],[ident(10)])
        self.assertEqual(result['markedCliffPlacement']['statement']['reason'],'DOUBTFUL')
        sample['readerDelivery']={'assessments':[result]}
        untouched=deepcopy(sample)
        reader.keep_marked_location_combination(untouched)
        self.assertEqual(untouched['errors'],['pending_work:location'])
        self.assertNotIn('readerDelivery',untouched)
        reader.record_cliff_mark(sample,result['markedCliffPlacement'])
        reader.keep_marked_location_combination(sample)
        self.assertEqual(sample['errors'],[])
        self.assertEqual(sample['records'][0]['fields']['grade'],original_grade)
        self.assertEqual(reader.assembly_fields(sample),{'rulesVersion':9,'publication':'MARKED_PENDING'})
        self.assertTrue(reader.exact_marked_location(sample,result))
        root=sample['records'][0]
        root['fields']['climb']['processing']=[result['statement']]
        payload={'climbId':ROOT,'records':deepcopy(sample['records'])}
        self.assertEqual(reader.pending_assessment_bindings(sample,payload)[0]['key'],result['statement']['key'])
        for mutation in ('parent','point','missing_relation'):
            crossed=deepcopy(payload)
            if mutation=='parent': crossed['records'][0]['fields']['parentId']=ident(99)
            if mutation=='point': crossed['records'][1]['fields']['spatial']['point']=[1,2]
            if mutation=='missing_relation': crossed['records'][1]['evidenceIds'].remove(ident(10))
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError,'reader_pending_assessment_binding_changed'):
                reader.pending_assessment_bindings(sample,crossed)
        with patch.object(reader,'automatic_source',return_value=True), patch.object(pending.sector,'current',return_value=scope), patch.object(pending,'roster',return_value=result['originals']):
            self.assertTrue(reader.recheck(db,VERSION,sample,rows,self.owner))
            no_mark=deepcopy(sample);no_mark['records'][0].pop('unverified')
            self.assertFalse(reader.recheck(db,VERSION,no_mark,rows,self.owner))
            db.proof['original']['panelId']='different current unit'
            self.assertFalse(reader.recheck(db,VERSION,sample,rows,self.owner))
        root['unverified'][0]['evidenceIds']=[ident(99)]
        with self.assertRaisesRegex(ValueError,'reader_pending_assessment_binding_changed'):
            reader.pending_assessment_bindings(sample,payload)
    def test_crossed_source_edition_parent_panel_or_mark_and_positive_position(self):
        for test in ('edition','source','parent','panel','name','gallery','no_mark','old_owner','wrong_fact',
                     'positive_position','wrong_root_subject','no_current_unit','different_proof','no_approval','scope_signal',
                     'wrong_frame','missing_frame','wrong_original','wrong_page','wrong_number'):
            with self.subTest(test=test):
                sample,scope,row,relation,rows=case()
                db=Projection(row,relation)
                proof=row['websiteCliffAssociation']
                owner=deepcopy(self.owner)
                if test=='edition': proof['editionId']=ident(99)
                if test=='source': proof['sourceId']=ident(99)
                if test=='parent': proof['cliffSourceSubjectId']=ident(99)
                if test=='panel': proof['original']['panelId']='another'
                if test=='name': proof['cliffName']='Other cliff'
                if test=='gallery': proof['original']['galleryCitations'][0]['sourceSha256']='f'*64
                if test=='no_mark': rows=[rows[1]]
                if test=='old_owner': owner['heads']=[{'climb_id':ROOT}]
                if test=='wrong_fact': db.stored['value']['targetSourceSubjectId']=ident(99)
                if test=='positive_position': sample['records'][1]['fields']['spatial']['point']=[1,2]
                if test=='wrong_root_subject': sample['records'][0]['fields']['sources'][0]['subjectId']=ident(99)
                if test=='no_current_unit': db.proof['original']['panelId']='other'
                if test=='different_proof': row['websiteLocationProof']={'scopeSha256':'f'*64}
                if test=='wrong_frame': row['appearances'][0]['galleryFrame']['stagedFrameSha256']='0'*64
                if test=='missing_frame': row['appearances'][0].pop('galleryFrame')
                if test=='wrong_original': row['appearances'][0]['originalSha256']='0'*64
                if test=='wrong_page': row['appearances'][0]['galleryFrame']['pageId']=ident(99)
                if test=='wrong_number': rows[-1]['payload']['value']='15'
                with patch('rockingest_engine.operation_modes.approves_doubts',return_value=test!='no_approval'), \
                     patch.object(pending,'scope_locations',return_value=test!='scope_signal'):
                    self.assertIsNone(self.bind(sample,scope,row,relation,rows,db=db,owner=owner))
    def test_published_proof_cannot_discard_different_verified_relation(self):
        sample,scope,row,relation,rows=case()
        verified=fact(12,SUBJECT,'subject_relation',{'relation':'parent','targetSourceSubjectId':PLACE})
        sample['records'][0]['evidenceIds'].append(ident(12));sample['evidenceRevisionIds'].append(ident(12))
        self.assertIsNone(self.bind(sample,scope,row,relation,[*rows,verified]))

    def test_ordinary_python_assembly_records_only_combined_processing_and_mark(self):
        # Controlled upstream scope/question and access completion. Exercise
        # persist_candidate, actual marking, pending line binding, and actual
        # location witness. No simulated owner acceptance or outbox POST.
        sample,scope,row,relation,rows=case()
        sample.update(missing=['location','line'],errors=['pending_work:location','pending_work:line'],dependencySha256='5'*64)
        sample['records'][2]['fields']['parentId']=ident(97)
        source_line={'key':'line-work','element':'line','status':'PENDING','reason':'Independent line work',
                     'source':{'sourceDocumentId':VERSION['id'],'sourceSha256':VERSION['sha256'],'evidenceIds':[ident(10)]}}
        line={'section':SECTION,'readings':[{'statement':source_line}]}
        class AssemblyStorage(Projection):
            persisted=None
            def execute(self,sql,args):
                if 'publication_date' in sql:
                    return SimpleNamespace(fetchone=lambda: {'publication_date':None})
                if 'INSERT INTO climb_assemblies' in sql:
                    self.persisted=(deepcopy(args[5].obj),args[6]);return None
                if 'SELECT id FROM climb_outbox' in sql:
                    return SimpleNamespace(fetchone=lambda:None)
                if 'SELECT 1 FROM climb_outbox' in sql:
                    # Prevent outbox execution: this is a persistence/assembly
                    # unit control, not a manufactured publication.
                    return SimpleNamespace(fetchone=lambda:{'exists':True})
                return super().execute(sql,args)
        db=AssemblyStorage(row,relation)
        from rockingest_engine.climb_assessment import omissions as stock_omissions
        version={**VERSION,'capture_closed':False}
        empty_rechecks=[]
        def omissions(db,version,candidate,identifier,*,outstanding=None,plan=True):
            if outstanding is not None:
                outstanding.update({name:'ordinary test work' for name in candidate['missing']})
                return None
            if not candidate['missing']:
                # The previous assembly control returned [] by construction,
                # hiding the open-archive bug. The real stock function
                # refuses this call: no pending field selects a sector scope.
                empty_rechecks.append(True)
                return stock_omissions(db,version,candidate,identifier,plan=plan)
            return None
        self.assertIsNone(stock_omissions(db,version,{**sample,'missing':[]},'test-id',plan=False))
        with ExitStack() as stack:
            for name,kwargs in {
                'rockingest_engine.climb_assembly.label_held_roots':{'return_value':None},
                'rockingest_engine.climb_preparation.prepare':{'return_value':None},
                'rockingest_engine.climb_approach_routing.pin_physical_revisions':{'return_value':None},
                'rockingest_engine.climb_assessment.omissions':{'side_effect':omissions},
                'rockingest_engine.reader_delivery.automatic_source':{'return_value':True},
                'rockingest_engine.reader_delivery.missing_line':{'return_value':line},
                'rockingest_engine.reader_pending_assessments.sector.current':{'return_value':scope},
                'rockingest_engine.pending_delivery.correction_pending':{'return_value':False},
                'rockingest_engine.climb_assembly.retire_superseded':{'return_value':None},
            }.items():stack.enter_context(patch(name,**kwargs))
            climb_assembly.persist_candidate(db,version,sample,rows,self.owner,
                reader_section=SECTION,reader_capabilities={'pendingSourceAssessments','pendingSourceLines','markedCliffPlacement','markedPublicReview'})
        captured,state=db.persisted
        self.assertEqual(empty_rechecks,[])
        self.assertEqual(state,'ready')
        self.assertEqual(captured['errors'],[])
        self.assertEqual(reader.assembly_fields(captured),{'rulesVersion':9,'publication':'MARKED_PENDING'})
        self.assertEqual([w['element'] for w in captured['records'][0]['fields']['climb']['processing']],['line','location'])
        self.assertEqual(captured['records'][0]['fields']['climb']['drawings'],[])
        self.assertIsNone(captured['records'][0]['fields']['grade'])

    def test_actual_exported_readback_combination_is_materialized_by_ordinary_assembly(self):
        import os,json
        from pathlib import Path
        path=os.environ.get('ROCKINGEST_CURRENT_MARKED_G1_DIAGNOSIS')
        if not path:self.skipTest('Requires independent actual current readback with prevalidated pending witnesses')
        path=Path(path);proof=json.loads(path.read_bytes())
        # Inputs reopen a genuine current source/witness artifact; not a receiver
        # simulator. Previous delivery state and outside services remain read-only.
        original=proof['candidate']['candidate']
        sample=deepcopy(original)
        sample['errors']=['pending_work:line','pending_work:location']
        sample['pendingWork']=[]
        version={'id':proof['editionId'],'source_id':proof['sourceId'],
                 'sha256':proof['scope']['originalSha256'],'media_type':'application/zip','capture_closed':False}
        owner=json.loads(path.with_name('all16-after.json').read_bytes())['owner']['body']
        rows=proof['currentSelectedFacts']
        self.assertEqual(proof['stockApprovalRecheck'],'accepted')
        self.assertTrue(proof['currentPanel'] and proof['operationApprovesDoubts'])
        self.assertTrue(all(v['accepted'] for v in proof['productionGateTrace']))
        class Storage:
            persisted=None
            def execute(self,sql,args):
                if 'publication_date' in sql:
                    return SimpleNamespace(fetchone=lambda: {'publication_date':None})
                if 'INSERT INTO climb_assemblies' in sql:
                    self.persisted=deepcopy(args[5].obj),args[6];return None
                if 'SELECT id FROM climb_outbox' in sql:
                    return SimpleNamespace(fetchone=lambda:None)
                if 'SELECT 1 FROM climb_outbox' in sql:
                    return SimpleNamespace(fetchone=lambda:{'exists':True})
                raise AssertionError(sql)
        db=Storage()
        from rockingest_engine.climb_assessment import omissions as stock_omissions
        def omissions(db,version,candidate,identifier,*,outstanding=None,plan=True):
            if outstanding is not None:
                outstanding.update(dict.fromkeys(candidate['missing'],'retained current assessment work'))
                return None
            if not candidate['missing']:
                return stock_omissions(db,version,candidate,identifier,plan=plan)
            return None
        witness=proof['pendingLocationBinding']
        self.assertEqual(reader.marked_cliff(version,sample,rows,owner),proof['prospectiveMark'])
        with ExitStack() as stack:
            for name,kwargs in {
                'rockingest_engine.climb_assembly.reference_book_region':{'return_value':None},
                'rockingest_engine.climb_assembly.label_held_roots':{'return_value':None},
                'rockingest_engine.climb_preparation.prepare':{'return_value':None},
                'rockingest_engine.climb_approach_routing.pin_physical_revisions':{'return_value':None},
                'rockingest_engine.climb_assessment.omissions':{'side_effect':omissions},
                'rockingest_engine.reader_delivery.automatic_source':{'return_value':True},
                'rockingest_engine.reader_delivery.missing_line':{'return_value':proof['pendingLineBinding']},
                'rockingest_engine.reader_pending_assessments.binding':{'return_value':witness},
                'rockingest_engine.pending_delivery.correction_pending':{'return_value':False},
                'rockingest_engine.climb_assembly.retire_superseded':{'return_value':None},
            }.items():stack.enter_context(patch(name,**kwargs))
            climb_assembly.persist_candidate(db,version,sample,rows,owner,reader_section=proof['scope']['section'],
                reader_capabilities={'pendingSourceAssessments','pendingSourceLines','markedCliffPlacement','markedPublicReview'})
        captured,state=db.persisted;root=captured['records'][0]
        self.assertEqual((state,captured['errors']),('ready',[]))
        self.assertEqual(reader.assembly_fields(captured),{'rulesVersion':9,'publication':'MARKED_PENDING'})
        self.assertSetEqual({w['element'] for w in root['fields']['climb']['processing']},{'line','location','container_maps'})
        self.assertEqual(root['fields']['climb']['drawings'],original['records'][0]['fields']['climb']['drawings'])
        self.assertEqual(root['fields']['grade'],original['records'][0]['fields']['grade'])
        self.assertEqual(root['fields']['climb']['omissions'],[])
        self.assertEqual(root['unverified'],[proof['prospectiveMark']['statement']])
        self.assertTrue(reader.exact_marked_location(captured,witness))
