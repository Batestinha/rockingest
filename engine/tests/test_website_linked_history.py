from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from io import BytesIO

from rockingest_engine import source_imports
from rockingest_engine.website_linked_pdf_supplement import merge_documents,select_documents,MemberArchive,verify_pack
from website_linked_history import blocks,observations
from website_pitch_records import document_indices


def line(text,y,x=20,page=1):
    return {'text':text,'page':page,'pageSizePoints':[600,800],'boxPoints':[x,y,x+200,y+10]}


def fixture():
    lines=[line('8 / EXAMPLE',10),line('P1. 6a - Test pitch',30),line('Route development',50),
           line('A stated event.',75,30),line('Still part of the statement.',92,30),line('9 / OTHER',130)]
    entry={'label':'8','name':'Example'}; proof={'binding':'direct_publisher_row_link','heading':[lines[0]],
              'routeIdentity':{'sourceRowId':'row8'},'publisherLinks':[{'sourceUrl':'pt'},{'sourceUrl':'en'}],'catalogueCitations':[]}
    return lines,entry,proof


class Tests(unittest.TestCase):
    def test_explicit_development_is_not_description_or_date(self):
        lines,e,p=fixture();[(entry,history)]=list(blocks(lines,[(e,p)]))
        self.assertIs(entry,e)
        self.assertEqual(history['kind'],'DEVELOPMENT')
        self.assertEqual(history['field'],'record_information')
        self.assertEqual(history['text'],'A stated event. Still part of the statement.')
        self.assertEqual(history['nextHeading']['text'],'9 / OTHER')
        self.assertNotIn('dateText',history)

    def test_ambiguous_scope_crossed_page_or_column_or_boundary_held(self):
        lines,e,p=fixture()
        self.assertEqual(list(blocks(lines,[(e,{**p,'binding':'same_named_sector_and_unique_chapter'})])),[])
        self.assertEqual(list(blocks(lines[:-1],[(e,p)])),[])
        self.assertEqual(next(observations(lines[:-1],[(e,p)]))[1]['code'],'linked_history_heading_extent_unverified')
        self.assertEqual(next(observations(lines,[(e,{**p,'binding':'same_named_sector_and_unique_chapter'})]))[1]['code'],'linked_history_direct_row_link_required')
        for broken in ([*lines[:4],line('Other column',77,320),lines[-1]],
                       [*lines[:4],line('Next page',92,page=2),lines[-1]],
                       [*lines[:4],line('Route development',95),lines[-1]],
                       [*lines[:4],line('GEAR: other field',95),lines[-1]],
                       [*lines, line('8 / EXAMPLE',145)]):
            self.assertEqual(list(blocks(broken,[(e,p)])),[])

    def test_original_page_indices_stable_and_original_manifest_immutable(self):
        a,b,c=('a','urlA'),('b','urlB'),('0','urlC')
        self.assertEqual(document_indices([a,b]),{a:0,b:1})
        self.assertEqual(document_indices([a,b,c],[c]),{a:0,b:1,c:2})
        old={'linkedPitchDocuments':[{'requestedUrl':'same','code':'missing'}]}
        result=merge_documents(old,[{'requestedUrl':'same','sha256':'a'*64}])
        self.assertEqual(old['linkedPitchDocuments'][0]['code'],'missing')
        self.assertEqual(result['linkedPitchDocuments'][0]['sha256'],'a'*64)
        with self.assertRaisesRegex(ValueError,'linked_pitch_supplement_frozen_document_conflict'):
            merge_documents(result,[{'requestedUrl':'same','sha256':'b'*64}])

    def test_component_merge_bound_no_wrong_roles_and_map_inputs_stay(self):
        mk=lambda role,values:{'input':{'role':role},'receipt':{'inputs':values}}
        rows=[mk('linkedPitchSupplement',{'linkedPitchSupplement':'x'}),mk('linkedMapTopoSupplement',{'linkedMap':'z'}),
             mk('sectorOverviewSupplement',{'sectorOverviewSupplement':'y'})]
        def db(items):return SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchall=lambda:items))
        inputs={'section':'test','linkedMapHold':'old'}
        source_imports.scoped_components(db(rows),'edition','sha',inputs)
        self.assertEqual(inputs,{'section':'test','linkedPitchSupplement':'x','linkedMap':'z','sectorOverviewSupplement':'y'})
        for bad in ([rows[0],rows[0]], [mk('other',{})], [*rows,rows[0]]):
            with self.assertRaises(ValueError):
                source_imports.scoped_components(db(bad),'edition','sha',{'section':'test'})

    @unittest.skipUnless(os.getenv('ROCKINGEST_LINKED_HISTORY_ACTUAL'),'requires the genuine scoped original archive and typed supplement')
    def test_actual_redundant_missing_and_wrong_source_pdf_controls(self):
        data=Path(os.environ['ROCKINGEST_LINKED_HISTORY_ACTUAL']);real=data/'original.zip';supp=data/'supplement.zip'
        assert sha256(real.read_bytes()).hexdigest()=='5bf76fa8dccfe1c2d41698938a472abe5f5f740d0f3b3225430e16cddcad6013'
        assert sha256(supp.read_bytes()).hexdigest()=='686ee0888f58e76f68edab6d7b472a218435d1b0a6e3204a469e7bfa0a125590'
        verify_pack(supp,'686ee0888f58e76f68edab6d7b472a218435d1b0a6e3204a469e7bfa0a125590')
        with self.assertRaisesRegex(ValueError,'linked_pitch_supplement_digest_mismatch'):verify_pack(supp,'f'*64)
        with ZipFile(real) as original,ZipFile(supp) as extra:
            source=json.loads(original.read('manifest.json'));pack=json.loads(extra.read('manifest.json'))
            section=pack['section'];urls=[d['url'] for d in source['documents']]
            real_hash=sha256(real.read_bytes()).hexdigest()
            local={**pack,'sourceArchiveSha256':real_hash}
            self.assertEqual(select_documents(extra,local,original,source,urls,real_hash,section),[])
            missing={**source,'linkedPitchDocuments':[]}
            self.assertEqual(select_documents(extra,local,original,missing,urls,real_hash,section),local['documents'])
            class NoMember:
                def __getattr__(self,key):return getattr(original,key)
                def getinfo(self,name):
                    if name=='sha256/'+local['documents'][0]['sha256']:raise KeyError(name)
                    return original.getinfo(name)
            self.assertEqual(select_documents(extra,local,NoMember(),source,urls,real_hash,section),local['documents'])
            merged=merge_documents(source,local['documents'],supplement_sha='c'*64)
            self.assertEqual(merged['linkedPitchDocuments'][0]['supplementSha256'],'c'*64)
            self.assertEqual(source['linkedPitchDocuments'][0].get('supplementSha256'),None)

            for changed in ({**local,'sourceArchiveSha256':'a'*64},{**local,'section':'https://wrong.invalid'},
                            {**local,'documents':[dict(local['documents'][0],requestedUrl='https://wrong.invalid',finalUrl='https://wrong.invalid')]},
                            {**local,'documents':[dict(local['documents'][0],httpStatus=404)]},
                            {**local,'documents':[dict(local['documents'][0],pages=1)]},
                            {**local,'documents':[dict(local['documents'][0],sha256='e'*64)]}):
                with self.assertRaises(ValueError):select_documents(extra,changed,original,missing,urls,real_hash,section)
            wrong={**source,'linkedPitchDocuments':[dict(source['linkedPitchDocuments'][0],sha256='a'*64)]}
            with self.assertRaisesRegex(ValueError,'linked_pitch_supplement_frozen_document_conflict'):
                select_documents(extra,local,original,wrong,urls,real_hash,section)
            with self.assertRaises(ValueError):
                select_documents(extra,local,original,missing,urls[:1],real_hash,section)
            stream=BytesIO()
            with ZipFile(stream,'w') as corrupt:
                corrupt.writestr('manifest.json',extra.read('manifest.json'))
                corrupt.writestr('sha256/'+local['documents'][0]['sha256'],b'corrupt')
            stream.seek(0)
            with ZipFile(stream) as corrupt:
                with self.assertRaisesRegex(ValueError,'linked_pitch_supplement_document_invalid'):
                    select_documents(corrupt,local,original,missing,urls,real_hash,section)


if __name__=='__main__':unittest.main()
