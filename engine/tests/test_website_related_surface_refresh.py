"""Scope and nonmutation controls for the source-only observation foreground."""
from copy import deepcopy
from types import SimpleNamespace
from pathlib import Path
from os import environ
from zipfile import ZipFile
import json
import unittest

from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import cited
import website_related_surface_refresh as refresh


class SourceOnlyRefreshTests(unittest.TestCase):
    def test_only_held_view_observation_may_change(self):
        row={'subjectId':'subject','number':'4','assemblyErrors':['physical_rock_unresolved'],
             'appearances':[{'number':'4','trace':'verified','visibility':'visible','traceRequirementId':'trace'}]}
        untouched={'subjectId':'different','number':'5','assemblyErrors':[],
                   'appearances':[{'number':'5','trace':'verified','visibility':'visible','traceRequirementId':'other'}]}
        before={'entries':[row,untouched],'basis':'former','stage':3,'unresolved':['prior source issue']}
        changed=deepcopy(before)
        changed['entries'][0]['appearances'][0][refresh.FIELD]={'recipe':'new non-authoritative observation'}
        self.assertEqual(set(refresh.held(before)),{'trace'})
        refresh.bounded_update(before,changed,refresh.held(before))
        for i,key,value in ((0,'trace','blocked'),(1,refresh.FIELD,{'bad':True})):
            wrong=deepcopy(changed);wrong['entries'][i]['appearances'][0][key]=value
            with self.assertRaises(ValueError):refresh.bounded_update(before,wrong,refresh.held(before))
        wrong=deepcopy(changed);wrong['basis']='new'
        with self.assertRaises(ValueError):refresh.bounded_update(before,wrong,refresh.held(before))

    def test_job_admission_existing_terminal_basis_and_no_successor(self):
        plain={'step':'website:section','section':'section'}
        row={'id':'job','basis':digest(plain),'input':{**plain,'readerApproval':'retained'},'state':'completed','due_at':None,'attempts':1}
        def db(rows):return SimpleNamespace(execute=lambda sql,args:SimpleNamespace(fetchall=lambda:rows))
        self.assertIs(refresh.current_job(db([row]),'version','section'),row)
        self.assertEqual(refresh.current_job(db([{**row,'state':'ready','attempts':0,'due_at':1}]),'version','section')['state'],'ready')
        for rows in ([],[row,row],[{**row,'state':'ready'}],[{**row,'due_at':1}],[{**row,'basis':'changed'}]):
            with self.assertRaises(ValueError):refresh.current_job(db(rows),'version','section')

    @unittest.skipUnless(environ.get('ROCKINGEST_RELATED_GALLERY_SOURCE_EVIDENCE'),'retained 913 source fixture')
    def test_current_913_frozen_pages_and_originals_bind_every_held_view(self):
        acquisition=Path(environ['ROCKINGEST_RELATED_GALLERY_SOURCE_EVIDENCE']);root=acquisition.parent
        original=json.loads((root/'reference-census/cabo-manifest.json').read_bytes())
        old=json.loads((root/'W-documentary-four-private-v1/parent-actual/W-documentary-post913-v1-core.json').read_bytes())['inventory']
        with ZipFile(root/'parent-modern-route.orttf_7z/modern-panoramas.zip') as archive:
            captures=[refresh.read_page(archive,rec,True) for rec in json.loads(archive.read('manifest.json'))['documents']]
        self.assertEqual(len(old['entries']),102)
        self.assertEqual(sum(len(row['appearances']) for row in old['entries']),210)
        self.assertEqual(len(refresh.held(old)),4)
        for _,view in refresh.held(old).values():
            doc=next(d for d in captures if d['language']==view['source']['language'])
            block,=[b for b in doc['blocks'] if b.get('galleryItem',{}).get('index')==view['slot']-1]
            self.assertEqual(cited(block,doc),view['source'])
            gallery=block['galleryItem']
            matches=[r for r in original['originals'] if r.get('image') and
                     r['url'] in (gallery['assetUrl'],gallery['declaredUrl'])]
            self.assertEqual({r['original'] for r in matches},{view['originalSha256']})

if __name__=='__main__':unittest.main()
