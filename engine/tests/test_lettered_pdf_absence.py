from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_lettered_boulder_pdf import read, small_pdf
from lettered_boulder_pdf import secondary_pages
from lettered_pdf_absence import ACCESS, assess, examine, place_label, sector_access_omission


TITLE = [(43,744,'AREA Orchard Basin')]
SECTOR = [(39,747,'Upper Orchard')]
TABLE = [(69,714,'Boulder 72'), (62,650,'Name'),(295,650,'Grade'),(393,650,'Letter'),
         (62,611,'Pear Arete'),(295,611,'V6'),(393,611,'A'),
         (62,579,'Amber Edge'),(295,579,'V4'),(393,579,'B')]


class ExhaustiveTextEvidence(unittest.TestCase):
    def test_standalone_role_accepts_proper_labels_and_holds_prose(self):
        for heading in ("Sierra de la Luna","Serra da Estrela","Col du Vent","Côte d’Azur",
                        "la Gorge du Loup","Upper Orchard","Granite Steps East"):
            self.assertTrue(place_label(heading),heading)
        for heading in ("Granite Steps is reached through the village","Granite Steps Is Reached Through The Village",
                        "Approaching through olive groves","Village You Can See From Here","Pared se llega desde la aldea"):
            self.assertFalse(place_label(heading),heading)
        with TemporaryDirectory(prefix='lettered-heading-test-') as folder:
            path=Path(folder)/'survey.pdf'
            for name,hold in (("Granite Steps is reached through the village",True),("Sierra de la Luna",False)):
                with self.subTest(heading=name):
                    path.write_bytes(small_pdf([TITLE,[(39,747,name)],TABLE]))
                    reading,_=read(path)
                    self.assertEqual(len(reading['problems']),2)
                    if hold:
                        finding=reading['letteredAccessHold']
                        self.assertEqual((finding['code'],finding['page'],finding['quote']),
                                         ('lettered_pdf_access_heading_unaccounted',2,name))
                        self.assertEqual(finding['originalSha256'],sha256(path.read_bytes()).hexdigest())
                    else:
                        self.assertNotIn('letteredAccessHold',reading)
                        self.assertEqual(reading['letteredTextEvidence']['accessCoverage'],{'status':'NO_ACCESS_CLUE'})

    def test_existing_sector_access_and_unfinished_connections_cannot_use_whole_source_absence(self):
        sector={'id':'sector','fields':{'kind':'SECTOR'}}
        candidate={'_letteredTextOnly':True,'records':[sector],
                   'access':{'sectorId':'sector','missing':['parking_connection'],'parkingIds':['lot']}}
        self.assertIsNone(sector_access_omission(None,{},candidate,{'records':[]}))
        candidate['access']={'sectorId':'sector','missing':['approach','parking','parking_connection']}
        owner={'records':[{'record':{'id':'other-source-lot','kind':'PARKING','sectorIds':['merged-sector']}}],
               'aliases':[['sector','merged-sector']]}
        self.assertIsNone(sector_access_omission(None,{},candidate,owner))

    def test_access_clues_even_in_an_examined_title_or_later_table_hold_access_only(self):
        controls=[
            ([[(43,744,'AREA Orchard Road')],SECTOR,TABLE],1,'Road'),
            ([TITLE,SECTOR,TABLE,[(47,730,'Walk from the old bridge')]],4,'Walk'),
            ([TITLE,SECTOR,[(x,y,'Footpath Edge' if s=='Amber Edge' else s) for x,y,s in TABLE]],3,'Footpath'),
            ([TITLE,[(39,747,'Upper Orchard - ten minutes from the village')],TABLE],2,'ten minutes'),
            ([TITLE,[(39,747,'Upper Orchard dois quilometros da aldeia')],TABLE],2,'quilometros'),
            ([TITLE,[(39,747,'Upper Orchard - By the Village')],TABLE],2,'By the Village'),
        ]
        with TemporaryDirectory(prefix='lettered-absence-test-') as folder:
            path=Path(folder)/'survey.pdf'
            for pages,number,word in controls:
                with self.subTest(page=number,word=word):
                    path.write_bytes(small_pdf(pages))
                    reading,_=read(path)
                    hold=reading['letteredAccessHold']
                    self.assertEqual(hold['page'],number)
                    self.assertEqual(hold['originalSha256'],sha256(path.read_bytes()).hexdigest())
                    self.assertIn(word,hold['quote'])
                    proof=reading['letteredTextEvidence']
                    if not proof.get('pages'):
                        continue
                    manifest=[{'id':p['id'],'number':p['number'],'sha256':p['textSha256'],'imageSha256':p['imageSha256']}
                              for p in proof['pages']]
                    value={'elements':[ACCESS],'scopeManifest':manifest,'evidence':manifest,
                           'sourceCaptureClosed':True,'sourceScopeSha256':'a'*64}
                    unit={'kind':'climb_verify_absence','input':value}
                    self.assertIsNone(assess(unit,proof,hold['originalSha256']))
                    self.assertIsNotNone(assess({**unit,'input':{**value,'elements':['photograph']}},
                                                proof,hold['originalSha256']))

    def test_exact_document_classes_and_distinct_native_assessment_methods(self):
        with TemporaryDirectory(prefix='lettered-absence-test-') as folder:
            path=Path(folder)/'survey.pdf'
            path.write_bytes(small_pdf([TITLE,SECTOR,TABLE]))
            reading,pages=read(path)
            proof=reading['letteredTextEvidence']
            digest=sha256(path.read_bytes()).hexdigest()
            measured=secondary_pages(path)
            self.assertEqual(examine(path,digest,pages,reading['problems'],measured),proof)
            self.assertEqual(examine(path,digest,pages,reading['problems'],measured),proof)
        self.assertEqual([item['kind'] for item in proof['pages']],['area','sector','lettered_table'])
        self.assertEqual(reading['maps'],[])
        manifest=[{'id':item['id'],'number':item['number'],'sha256':item['textSha256'],'imageSha256':item['imageSha256']}
                  for item in proof['pages']]
        value={'elements':['photograph'],'scopeManifest':manifest,'evidence':manifest[:2],
               'sourceCaptureClosed':True,'sourceScopeSha256':'a'*64}
        base={'kind':'climb_assess','input':value}
        primary=assess(base,proof,digest)
        second=assess({**base,'kind':'climb_verify_absence'},proof,digest)
        self.assertNotEqual(primary['method'],second['method'])
        self.assertEqual(primary['assessments'],second['assessments'])
        self.assertEqual(second['originalSha256'],digest)
        self.assertEqual(second['assessments'][0]['pageIds'],[item['id'] for item in proof['pages'][:2]])
        for update in (dict(scopeManifest=manifest[:-1]),dict(scopeManifest=manifest[::-1]),
                       dict(sourceCaptureClosed=False),dict(evidence=[{**manifest[0],'originalLinks':[{}]}]),
                       dict(evidence=[{**manifest[0],'id':'foreign-page'}])):
            with self.subTest(update=update):
                self.assertIsNone(assess({**base,'input':{**value,**update}},proof,digest))
        self.assertIsNone(assess(base,proof,'d'*64))

    def test_unrelated_artwork_active_package_and_ambiguous_map_never_certify_the_text_rows(self):
        with TemporaryDirectory(prefix='lettered-absence-test-') as folder:
            path=Path(folder)/'survey.pdf'
            unknown=[(41,755,'Cross the stream near the old footbridge')]
            glyph=[(41,755,'A ------ B'),(46,722,'N'),(41,690,'West')]
            with_position=[*TABLE,(490,650,'Notes'),(490,611,'Near 38.1 N')]
            for tag,sheets,options in (
                    ('extra-prose',[TITLE,SECTOR,TABLE,unknown],{}),
                    ('glyph-sketch',[TITLE,SECTOR,TABLE,glyph],{}),
                    ('empty-unexamined-page',[TITLE,SECTOR,TABLE,[]],{}),
                    ('title-art',[TITLE,SECTOR,TABLE],{'drawings':{0:['12 23 90 140 re f']}}),
                    ('title-image',[TITLE,SECTOR,TABLE],{'drawings':{0:['q 40 0 0 50 42 100 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID ABC EI Q']}}),
                    ('forms',[TITLE,SECTOR,TABLE],{'catalog':'/AcroF#6Frm << /Fields [] >>'}),
                    ('embedded-file',[TITLE,SECTOR,TABLE],{'catalog':'/AF [<< /Type /Filespec /F (Supplement.pdf) >>]'}),
                    ('boxed-location',[TITLE,SECTOR,with_position],{}),
                    ('reordered',[SECTOR,TITLE,TABLE],{})):
                with self.subTest(case=tag):
                    path.write_bytes(small_pdf(sheets,**options))
                    reading,pages=read(path)
                    self.assertFalse(reading.get('letteredTextEvidence',{}).get('pages'))
                    if held:=reading.get('letteredTextEvidence',{}).get('code'):
                        self.assertIn(held,{issue.get('code') for issue in reading['issues']})
                    if tag!='reordered':
                        self.assertEqual(len(reading['problems']),2)
            path.write_bytes(small_pdf([TITLE,SECTOR,TABLE]))
            reading,pages=read(path)
            committed=reading['letteredTextEvidence']
            path.write_bytes(small_pdf([TITLE,SECTOR,TABLE,unknown]))
            denied=examine(path,committed['originalSha256'],pages,reading['problems'],secondary_pages(path))
            self.assertEqual(denied['code'],'lettered_text_scope_original_changed')
