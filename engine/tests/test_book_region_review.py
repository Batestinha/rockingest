"""Native scoped review against disposable producer PostgreSQL."""
import copy
import hashlib
import os
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, book_reading, book_region_review as review, guide_outline, place_positions
from rockingest_engine.db import add_unit, connect, digest, migrate, uid


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL')=='postgres://postgres@127.0.0.1/rockingest_test',
                     'isolated producer PostgreSQL is required')
class BookRegionReviewDatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate()

    def setUp(self):
        self.guide=uid()
        self.parts=[]
        self.quote='The climbing area is in the Serra do Teste.'
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT DO NOTHING")
            db.execute('INSERT INTO source_guides(id,name) VALUES(%s,%s)',(self.guide,'Test guide '+self.guide))
            for number in range(7):
                source,version=uid(),uid()
                source_hash=digest(version)
                db.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow,structure_policy)
                    VALUES(%s,%s,'file',%s,'requirements-v1',%s)""",(source,source,f'Part {number}',guide_outline.POLICY))
                db.execute('''INSERT INTO versions(id,source_id,number,sha256,capture_closed)
                    VALUES(%s,%s,1,%s,true)''',(version,source,source_hash))
                db.execute('''INSERT INTO source_guide_parts(source_id,guide_id,ordinal,area_name,edition)
                    VALUES(%s,%s,%s,'',%s)''',(source,self.guide,number,'earlier' if number==6 else 'current'))
                self.parts.append({'sourceId':source,'sourceDocumentId':version,'sourceSha256':source_hash})
            driver=self.parts[0]['sourceDocumentId']
            self.base_read=add_unit(db,driver,'map_calibration','old-book',{'stage':'book'})
            db.execute("UPDATE units SET receipt=%s WHERE id=%s",(Jsonb({'books':[{'region':'Municipality'}]}),self.base_read))
            self.previous={'workId':str(self.base_read),'name':'Municipality','kind':'municipality','evidence':'AREA MAP'}
            for member in self.parts:
                db.execute("""INSERT INTO source_regions(source_id,reading_version,work_id,name,kind,stated,evidence,book)
                    VALUES(%s,2,%s,%s,%s,true,%s,'Exact book')""",(member['sourceId'],self.base_read,self.previous['name'],
                    self.previous['kind'],self.previous['evidence']))
            refs=[]
            for number,(role,text) in enumerate((('publication','Copyright and publisher'),
                    ('contents','First Area; Second Area'),('region_statement','OCR\ninterleaves both columns')),1):
                capture=add_unit(db,driver,'page',f'p:{number}',{'fixture':True})
                page=uid()
                image=blobs.put(f'fixture original {number}'.encode())
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                    VALUES(%s,%s,%s,%s,'Page',%s,%s,%s,%s)''',(page,driver,capture,number,text,image,image,image))
                refs.append({'sourceDocumentId':driver,'pageId':page,'pageNumber':number,'imageBlob':image,
                             'textSha256':hashlib.sha256(text.encode()).hexdigest(),'role':role})
            self.scope={'guideId':self.guide,'parts':copy.deepcopy(self.parts[:6]),'references':refs,
                        'previous':self.previous,'proposal':{'name':'Serra do Teste','kind':'mountain_range',
                                                            'quote':self.quote,'pageId':refs[-1]['pageId']}}

    def apply(self):
        with connect() as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            plan=review.plan(db,self.scope,'proof-reviewer','test-request')
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action=%s",
                                        (self.guide,review.REQUESTED)).fetchone()['n'],0)
        with connect() as db:
            with self.assertRaisesRegex(ValueError,'preview_changed'):
                review.plan(db,self.scope,'proof-reviewer','test-request',expected='0'*64)
            result=review.plan(db,self.scope,'proof-reviewer','test-request',expected=plan['planHash'])
            repeated=review.plan(db,self.scope,'proof-reviewer','test-request',expected=plan['planHash'])
            self.assertTrue(repeated['alreadyRequested'])
            self.assertEqual(repeated['readUnitId'],result['readUnitId'])
        return result['readUnitId']

    def run_native(self, unit, answer):
        with connect() as db:
            row=db.execute('SELECT * FROM units WHERE id=%s',(unit,)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={'output':answer,'provider':'fixture'}) as paid:
            result=place_positions.perform(row,{})
        self.assertEqual(paid.call_args.kwargs['image_blobs'],
                         [ref['imageBlob'] for ref in sorted(self.scope['references'],key=lambda item:item['role'])])
        self.assertIn('OCR can interleave columns',paid.call_args.args[1])
        if row['input']['stage']==review.VERIFY:
            self.assertIn('Independently verify the prior reader',paid.call_args.args[1])
        with connect() as db:
            receipt=place_positions.commit(db,row,result)
            self.assertEqual(place_positions.commit(db,row,result),receipt)
        return receipt

    def test_two_native_results_preserve_old_rows_and_limit_authority_to_exact_current_scope(self):
        unit=self.apply()
        answer={'supported':True,**self.scope['proposal'],'reason':'Named range context from original'}
        first=self.run_native(unit,answer)
        self.assertEqual(first['outcome'],'verify_pending')
        with connect() as db:
            before=db.execute('SELECT * FROM source_regions WHERE source_id=ANY(%s::uuid[]) ORDER BY source_id',
                              ([p['sourceId'] for p in self.parts],)).fetchall()
            self.assertFalse(db.execute('SELECT 1 FROM audit WHERE action=%s AND resource_id=ANY(%s::uuid[])',
                (review.VERIFIED,[p['sourceDocumentId'] for p in self.parts])).fetchone())
        result=self.run_native(first['verifyUnitId'],answer)
        self.assertTrue(result['accepted'])
        with connect() as db:
            for member in self.parts:
                version=db.execute('SELECT * FROM versions WHERE id=%s',(member['sourceDocumentId'],)).fetchone()
                book,entity=book_reading.book_region(db,version)
                self.assertIsNone(entity)  # An administrative review cannot manufacture source records.
                self.assertEqual(book['name'],'Municipality' if member is self.parts[-1] else 'Serra do Teste')
                self.assertEqual(book_reading.yielding_outline_regions(db,version),[])
            after=db.execute('SELECT * FROM source_regions WHERE source_id=ANY(%s::uuid[]) ORDER BY source_id',
                             ([p['sourceId'] for p in self.parts],)).fetchall()
            self.assertEqual(before,after)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(self.base_read,)).fetchone()['receipt'],
                             {'books':[{'region':'Municipality'}]})
            ref=self.scope['references'][-1]
            db.execute('UPDATE pages SET text=text||%s WHERE id=%s',(' changed',ref['pageId']))
            tested=db.execute('SELECT * FROM versions WHERE id=%s',(self.parts[1]['sourceDocumentId'],)).fetchone()
            self.assertEqual(book_reading.book_region(db,tested),({'held':True},None))

    def test_verifier_municipality_or_wrong_reference_cannot_commit(self):
        unit=self.apply()
        answer={'supported':True,**self.scope['proposal'],'reason':'Named range context from original'}
        verify=self.run_native(unit,answer)['verifyUnitId']
        result=self.run_native(verify,{**answer,'kind':'municipality'})
        self.assertFalse(result['accepted'])
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(self.parts[0]['sourceDocumentId'],)).fetchone()
            self.assertEqual(book_reading.book_region(db,version)[0]['name'],'Municipality')

    def test_preview_refuses_wrong_version_membership_and_original_text(self):
        with connect() as db:
            db.execute('SET TRANSACTION READ ONLY')
            for edit, reason in ((lambda s:s['parts'].append(self.parts[-1]),'current_parts_changed'),
                    (lambda s:s['references'][0].update(imageBlob='1'*64),'original_changed'),
                    (lambda s:s['references'][0].update(textSha256='1'*64),'statement_text_changed'),
                    (lambda s:s['proposal'].update(name='Unprinted Range'),'explicit_original_name')):
                scope=copy.deepcopy(self.scope)
                edit(scope)
                with self.subTest(reason=reason),self.assertRaisesRegex(ValueError,reason):
                    review.plan(db,scope,'proof-reviewer','test-request')

    def test_stale_current_sibling_cannot_override_current_authority(self):
        unit=self.apply()
        answer={'supported':True,**self.scope['proposal'],'reason':'Named range context from original'}
        verify=self.run_native(unit,answer)['verifyUnitId']
        with connect() as db:
            db.execute('UPDATE versions SET sha256=%s WHERE id=%s',
                       ('1'*64,self.parts[3]['sourceDocumentId']))
            row=db.execute('SELECT * FROM units WHERE id=%s',(verify,)).fetchone()
            result=place_positions.commit(db,row,{'answer':answer,'provider':'fixture'})
            self.assertEqual(result['outcome'],'evidence_changed')
            self.assertFalse(result['accepted'])

    def test_matching_ordinary_outline_adopts_but_conflicting_one_stays_unverified(self):
        authority_unit=self.apply()
        answer={'supported':True,**self.scope['proposal'],'reason':'Named range context from original'}
        verified=self.run_native(self.run_native(authority_unit,answer)['verifyUnitId'],answer)
        self.assertTrue(verified['accepted'])
        version_id=self.parts[0]['sourceDocumentId']
        with connect() as db, patch('rockingest_engine.climb_assembly.request'), patch('rockingest_engine.place_positions.deliver'):
            outline_input={'legacyPlaces':[],'imageDocuments':[],
                           'textPages':[{'pageNumber':3}],'mapInventory':{'results':[]}}
            for round_number,region_name in enumerate(('Municipality','Serra do Teste')):
                nodes=[]
                for node,kind,title,parent in (('r','REGION',region_name,None),
                        ('a','AREA','First area','r'),('s','SECTOR','First sector','a')):
                    nodes.append({'id':node,'kind':kind,'name':title,'aliases':[],'parentId':parent,
                                  'evidence':[{'pageNumber':3,'quote':title}],'whereabouts':None,
                                  'guideMaps':{'status':'ABSENT','pageNumbers':[],'reason':'Not printed'}})
                proposal={'nodes':nodes,'legacy':[],'summary':'Original chapter'}
                data={'policy':guide_outline.POLICY,'round':round_number,'inputSha256':digest('input'),
                      'outlineInput':outline_input,'proposal':proposal}
                parent=add_unit(db,version_id,guide_outline.READ,f'read:{round_number}',{})
                verification=add_unit(db,version_id,guide_outline.VERIFY,f'verify:{round_number}',{**data,'readUnitId':str(parent)})
                row=db.execute('SELECT * FROM units WHERE id=%s',(verification,)).fetchone()
                guide_outline.commit(db,row,{'verified':True,'findings':[],'summary':'Native verified'})
                adopted=guide_outline.adopted(db,version_id)
                self.assertEqual(adopted is not None,round_number==1)
            version=db.execute('SELECT * FROM versions WHERE id=%s',(version_id,)).fetchone()
            effective,region=book_reading.book_region(db,version)
            self.assertEqual((effective['name'],region['name']),('Serra do Teste','Serra do Teste'))
            self.assertIsNone(book_reading.govern_outline_region(db,version))
            self.assertEqual(db.execute("""SELECT citation->>'sourceDocumentId' doc FROM facts
                WHERE version_id=%s AND field='name' AND subject_kind='region'""",(version_id,)).fetchone()['doc'],version_id)
