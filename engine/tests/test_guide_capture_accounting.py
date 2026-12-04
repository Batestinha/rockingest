"""Keep independent captured placements separate from deterministic reading claims."""
from collections import Counter
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from rockingest_engine import guide_capture_accounting as accounting, guide_capture_coverage as capture
from rockingest_engine.db import digest

SHA = 'a'*64
PHOTO = 'b'*64
CITE = {'sourceUrl':'https://publisher.test/sector','sourceSha256':SHA,'block':'31','domPath':'table > tr',
        'stateSha256':'f'*64,'stateRow':5}
CATALOGUE = [
    {'column':i,'label':label,'text':literal,'status':'captured'} for i,(label,literal) in enumerate(
        (('#','Z'),('Sub Sector','Quarry'),('Route Name','Blue bird'),('Grade','V4'),('Style','Adventure'),
         ('Type','Boulder'),('Rebolted','No'),('Notes',''),('Quality','?'),('Unknown','retained wording')),1)]


def scoped(items,data,facts=(),traces=(),media='application/zip'):
    class DB:
        def execute(self,sql,params):
            if 'FROM units WHERE' in sql:
                return self.RESULT({'input':data})
            if 'FROM facts f JOIN' in sql:
                return self.RESULT(facts)
            if 'FROM climb_requirements' in sql:
                return self.RESULT(traces)
            raise AssertionError(sql)

        class RESULT:
            def __init__(self,result):
                self.result=result

            def fetchone(self):
                return self.result

            def fetchall(self):
                return self.result
    return accounting.current_inputs(DB(),{'id':'edition','media_type':media},'inventory',[(item,[]) for item in items])[0]


def fact(id,field,value,**changes):
    return {'id':id,'field':field,'value':value,'subject':'record','page_id':'page-id','quote':None,'text_sha':SHA,
            'block':CITE,'source_column':None,'photo':None,**changes}


class Accounting(unittest.TestCase):
    def test_cells_are_independent_exact_current_literal_claims(self):
        item={'kind':'tableRow','key':'row','locator':CITE,'cells':CATALOGUE}
        altered={**CITE,'stateRow':4}
        readings=[fact('table','source_table_grade','V4'),fact('style','discipline','trad'),
                  fact('typed','record_information',{'classifications':[{'kind':'TYPE','text':'Boulder'}]},source_column='Type'),
                  fact('other-row','name','Blue bird',block=altered),fact('second-source','name','Blue bird',
                       block={**CITE,'sourceSha256':'1'*64}),fact('equipment','equipment_condition','Rebolted: No')]
        data={'entries':[{'source':CITE,'subjectId':'record','pendingWork':[{'element':'name'}]}]}
        result=accounting.account(item,scoped([item],data,readings),False)
        by_column={r['column']:r for r in result['accounting']}
        self.assertEqual([by_column[i]['status'] for i in range(1,11)],
                         ['coverage_hold','coverage_hold','parked','read','coverage_hold','read','read','ignore','ignore','coverage_hold'])
        self.assertEqual(by_column[4]['readingIds'],['table'])
        self.assertEqual(by_column[10]['reason'],'reader_column_not_mapped')
        conflict=readings+[fact('conflict','source_table_grade','V5')]
        record=accounting.account(item,scoped([item],data,conflict),False)['accounting'][3]
        self.assertEqual(record['reason'],'conflicting_current_cell_reading')
        duplicate={**item,'cells':CATALOGUE+[{**CATALOGUE[3],'column':11}]}
        uncertain=accounting.account(duplicate,scoped([item],data,readings),False)['accounting'][3]
        self.assertEqual(uncertain['reason'],'captured_column_unlabelled_or_repeated')

    def test_photo_requires_same_original_location_and_caption_lines_are_not_titles(self):
        item={'kind':'gallery','key':'slot','slot':2,'locator':CITE,'originalSha256':PHOTO,'originalStatus':'bound',
              'caption':'7 Zeta\n8 Bee\nLandmark','title':'Photo reference','status':'captured'}
        panel={'panelId':'left','panelBox':[10,5,120,190]}
        view={'slot':2,'originalSha256':PHOTO,'source':CITE,'quote':'7 Zeta','number':'7',
              'trace':'verified','traceRequirementId':'trace','panel':panel}
        foreign={**view,'source':{**CITE,'sourceUrl':'https://other.invalid/sector'},'quote':'8 Bee','number':'8'}
        def source(v):
            return {'place':'Spur','name':'Zeta','number':'7','appearances':[v]}
        data={'entries':[source(view),source(foreign)],'unresolved':[{'slot':2,'originalSha256':PHOTO,
            'source':CITE,'printedLegendRow':{'number':'8','box':[135,9,175,25]},'code':'legend_number_unlocated'}]}
        report=accounting.account(item,scoped([item],data),False)['accounting']
        self.assertEqual([(r['field'],r['status']) for r in report], [
            ('attachment','read'),('photoCaption','read'),('photoCaption','coverage_hold'),('photoCaption','coverage_hold'),
            ('captionName','read'),('photoMembership','read'),('routeLine','read'),
            ('captionName','coverage_hold'),('photoMembership','coverage_hold'),('routeLine','coverage_hold'),
            ('legendRowForNumber','parked'),('panelHeadingForNumber','parked'),
            ('legendRowForNumber','parked'),('panelHeadingForNumber','parked'),
            ('galleryTitle','coverage_hold'),('panel','read'),('printedKey','parked')])
        self.assertEqual(report[-1]['printedLabel'],'8')
        for change in ({'originalSha256':'f'*64},{'slot':3},{'locator':{**CITE,'block':'foreign'}}):
            wrong={**item,**change}
            state=accounting.account(wrong,scoped([wrong],data),False)['accounting']
            self.assertFalse(any(r['status']=='read' for r in state))

    def test_pdf_native_spans_and_exact_embedded_region(self):
        raw='  Título\r\n\r\nPrinted line\nUnresolved\n'.encode()
        item={'kind':'pdfPage','key':'page','locator':{'page':5,'pageId':'page-id','expectedTextSha256':SHA},
              '_capture':{'blob':SHA,'captured_sha':SHA,'regions':[{'x':.1,'y':.2,'width':.8,'height':.6},
                         {'x':.22,'y':.25,'width':.35,'height':.4}]}}
        trace={'id':'p','input':{'page':5,'frame':[.1,.2,.9,.8],'panel':1,'originalSha256':PHOTO,'geometrySha256':'d'*64},
               'state':'verified','receipt':{'originalSha256':PHOTO,'geometrySha256':'d'*64}}
        v={'page':5,'slot':1,'trace':'verified','originalSha256':PHOTO,'traceRequirementId':'p'}
        data={'entries':[{'appearances':[v]}]}
        facts=[fact('existing','name','Titre',block=None,quote='Título'),fact('foreign','name','Unresolved',
               page_id='another-page',block=None,quote='Unresolved')]
        index=scoped([item],data,facts,[trace],media='application/pdf')
        accounting.native_lines.cache_clear()
        with patch.object(accounting,'read_blob',return_value=raw) as reopen:
            result=accounting.account(item,index,False)
            self.assertEqual(accounting.account(item,index,False),result)
        accounting.native_lines.cache_clear()
        self.assertEqual(reopen.call_count,1)
        self.assertNotIn('_capture',result)
        rows=result['accounting']
        self.assertEqual([r['status'] for r in rows],['read','ignore','coverage_hold','coverage_hold','read','coverage_hold'])
        self.assertEqual(rows[0]['byteSpan'],[0,len('  Título'.encode())])
        self.assertEqual(rows[4]['readingIds'],['p'])
        stale={**item,'_capture':{**item['_capture'],'captured_sha':'c'*64}}
        self.assertEqual(accounting.account(stale,index,False)['accounting'][0]['reason'],'pdf_page_text_digest_unverified')

    @unittest.skipUnless(os.environ.get('GUIDE_CAPTURE_RAVINA') and os.environ.get('GUIDE_ACTUAL_RAVINA_LEDGER'),
                         'requires retained archive and ordinary reader output')
    def test_actual_ravina_capture_and_historical_placements(self):
        section='https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
        progress=json.loads(Path(os.environ['GUIDE_ACTUAL_RAVINA_LEDGER']).read_bytes())
        with patch.object(capture.blobs,'path',return_value=Path(os.environ['GUIDE_CAPTURE_RAVINA'])):
            found=[item for item,_ in capture.website({'id':'edition','original_blob':'fixture'},section)]
        index=scoped(found,{'entries':progress['entries'],'unresolved':progress['sections'][0]['unresolved']})
        disposition=Counter()
        for item in found:
            if item['kind']=='gallery':
                disposition.update(((r['field'],r['status']) for r in accounting.account(item,index,False)['accounting']))
        self.assertGreaterEqual(disposition['photoCaption','read'],15)
        self.assertGreaterEqual(disposition['printedKey','parked'],5)
        self.assertGreaterEqual(disposition['appearance','read'],1)
        self.assertGreaterEqual(disposition['panel','parked'],1)

    @unittest.skipUnless(os.environ.get('GUIDE_CAPTURE_BAIA'),'requires retained ordinary PDF bytes')
    def test_native_baia_page_text_and_embedded_photo_regions_remain_distinct(self):
        from contextlib import closing
        from hashlib import sha256

        import pypdfium2 as pdfium
        from rockingest_engine import locations

        measurements=[]
        with closing(pdfium.PdfDocument(os.environ['GUIDE_CAPTURE_BAIA'])) as document:
            for index in (0,2):
                with closing(document[index]) as page, closing(page.get_textpage()) as layer:
                    raw=layer.get_text_range().encode()
                    measurements.append((raw,locations.image_regions(page)))
        self.assertEqual(len(measurements[0][1]),0)
        self.assertGreaterEqual(len(measurements[1][1]),3)
        for page,(raw,regions) in zip((1,3),measurements,strict=True):
            raw_sha=sha256(raw).hexdigest()
            item={'kind':'pdfPage','key':digest(['real',page]),
                  'locator':{'page':page,'pageId':'native-id','expectedTextSha256':raw_sha},
                  '_capture':{'blob':raw_sha,'captured_sha':raw_sha,'regions':regions}}
            line=2 if page==1 else 3
            current=raw.decode().splitlines()[line-1].strip()
            facts=[fact('real-heading','name',current,block=None,quote=current,page_id='native-id',text_sha=raw_sha)]
            index=scoped([item],{},facts,media='application/pdf')
            with patch.object(accounting,'read_blob',return_value=raw):
                result=accounting.account(item,index,False)['accounting']
            for record in result:
                if record['field']=='panel':
                    self.assertEqual(record['status'],'coverage_hold')
            reading=next(record for record in result if record['status']=='read')
            self.assertEqual(reading['line'],line)
            self.assertEqual(raw[slice(*reading['byteSpan'])].decode().strip(),current)
            self.assertEqual(len([r for r in result if r['field']=='panel']),len(regions))
            accounting.native_lines.cache_clear()

    def test_native_row_key_survives_reenumeration_and_cross_language_requires_dataset_proof(self):
        publisher={'collection':'SectorTable','sourceSectorId':'sector','sourceRowId':'r-7','datasetSha256':'4'*64}
        primary={'kind':'tableRow','key':'pt','locator':{**CITE,'language':'pt','block':'regenerated'},
                 'cells':[{'column':1,'label':'Grade','text':'?','status':'captured'},
                          {'column':2,'label':'Bolt Conditions','text':'Unknown','status':'captured'}],
                 'publisherRecord':{**publisher,'datasetShas':['4'*64]},'publisherLanguageGroup':'group'}
        peer={**primary,'key':'en','locator':{**CITE,'language':'en','sourceSha256':'b'*64,'block':'different'},
              'publisherRecord':{**publisher,'datasetShas':['5'*64]}}
        readings=[fact('grade','source_table_grade','?',publisher=publisher),
                  fact('equip','equipment_condition','Bolt Conditions: Unknown',publisher=publisher)]
        idx=scoped([primary,peer],{},readings)
        one=accounting.account(primary,idx,False)['accounting']
        other=accounting.account(peer,idx,False)['accounting']
        self.assertEqual([r['reason'] for r in one],['native_witness_current_cell_reading']*2)
        self.assertEqual([r['reason'] for r in other],['independent_publisher_language_counterpart']*2)
        self.assertEqual(one[0]['details']['meaning'],'printed_grade_uncertain')
        self.assertEqual(one[1]['details']['meaning'],'printed_equipment_condition_unknown')
        duplicate={**peer,'key':'another'}
        negative=accounting.account(peer,scoped([primary,peer,duplicate],{},readings),False)['accounting']
        self.assertTrue(all(r['status']=='coverage_hold' for r in negative))
        alien={**peer,'publisherRecord':{**peer['publisherRecord'],'sourceRowId':'looks the same'}}
        negative=accounting.account(alien,scoped([primary,alien],{},readings),False)['accounting']
        self.assertTrue(all(r['status']=='coverage_hold' for r in negative))

    def test_review_uses_native_publisher_subject_without_requirements_on_output_style(self):
        source = {**CITE,'block':'71','stateRow':2,
                  'domPath':'body:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(13)'}
        publisher = {'collection':'Import445','sourceSectorId':'sector','sourceRowId':'publisher-route-2'}
        retained = {**publisher,'datasetShas':['4'*64]}
        row = {'kind':'tableRow','key':'pt','locator':{**source,'language':'pt','block':'53'},
               'cells':[{'column':6,'label':'Style','text':'Adventure','status':'captured'}],
               'publisherRecord':retained}
        ordinary = {'place':'Sector Perdido','number':'2','name':'Example','subjectId':'known-subject',
                    'source':source,'appearances':[]}
        fact_proof = fact('label-proof','source_label','2',block=source,subject=ordinary['subjectId'],
                          publisher={**publisher,'datasetSha256':'4'*64})
        index = scoped([row],{'entries':[ordinary]},[fact_proof])
        proof = accounting.account(row,index,False)['reviewRow']
        self.assertEqual(proof,{'status':'bound','sourceSubjectId':'known-subject','publisherRecord':retained,
                                'ordinaryLocator':source,'factRevisionId':'label-proof','datasetSha256':'4'*64})
        no_field = accounting.account(row,scoped([row],{'entries':[ordinary]}),False)['reviewRow']
        self.assertEqual(no_field['sourceSubjectId'],'known-subject')
        self.assertNotIn('factRevisionId',no_field)
        parked = {**ordinary,'pendingWork':[{'element':'style'}]}
        scoped_hold = accounting.account(row,scoped([row],{'entries':[parked]}),False)['reviewRow']
        self.assertEqual(scoped_hold['parkedFields'],['style'])
        other = {**fact_proof,'id':'other-id','subject':'different-subject'}
        duplicate = accounting.account(row,scoped([row],{'entries':[ordinary]},[fact_proof,other]),False)
        self.assertEqual(duplicate['reviewRow']['status'],'ambiguous_native_subject')
        old_block_wrong_native = {**ordinary,'source':{**source,'block':'53','stateRow':4}}
        unverified = accounting.account(row,scoped([row],{'entries':[old_block_wrong_native]}),False)
        self.assertEqual(unverified['reviewRow']['status'],'native_output_row_unavailable')

    def test_classification_witness_distinguishes_bound_pitches_from_competing_climb(self):
        publisher = {'collection':'Import445','sourceSectorId':'sector','sourceRowId':'route-2'}
        retain = {**publisher,'datasetShas':['4'*64]}
        columns = [{'column':6,'label':'Style','quote':'Adventure'}]
        row = {'kind':'tableRow','key':'pt','locator':{**CITE,'block':'53'},'name':'Normal',
               'cells':[{'column':6,'label':'Style','text':'Adventure','status':'captured'}],
               'publisherRecord':retain,'_publisherClassifications':{'publisherRecord':retain,'columns':columns}}
        cat = {'entries':[{'subjectId':'route','source':CITE}]}
        child = fact('child','grade','6a',subject='pitch',kind='pitch',parent='route',
                     publisher={**publisher,'datasetSha256':'4'*64})
        projected = accounting.account(row,scoped([row],cat,[child]),False)
        self.assertEqual(projected['reviewRow']['status'],'ambiguous_native_subject')
        self.assertEqual(projected['reviewClassifications']['columns'],columns)
        self.assertNotIn('_publisherClassifications',projected)
        wrong = [{**child,'parent':'neighbor'},{**child,'parent':None},{**child,'kind':'route'},{**child,'kind':'route','publisher':None}]
        for competing in wrong:
            with self.subTest(competing=competing):
                self.assertNotIn('reviewClassifications',accounting.account(row,scoped([row],cat,[competing]),False))
        self.assertNotIn('reviewClassifications',accounting.account({**row,'name':'Proj.'},scoped([row],cat,[child]),False))
        repeated = {**row,'locator':{**row['locator'],'domPath':'table > tr.next'}}
        self.assertNotIn('reviewClassifications',accounting.account(row,scoped([row,repeated],cat,[child]),False))

    def test_publisher_information_distinguishes_repeated_equipment_evidence_from_competing_values(self):
        published = {'collection':'Catalogue','sourceSectorId':'sector','sourceRowId':'problem','datasetSha256':'4'*64}
        retained = {**published,'datasetShas':['4'*64]}
        columns = [{'column':7,'label':'Rebolted','quote':'No'},
                   {'column':8,'label':'Bolt Conditions','quote':'No bolts'}]
        cells = [{'column':c['column'],'label':c['label'],'text':c['quote'],'status':'captured'} for c in columns]
        item = {'kind':'tableRow','key':'publisher-row','locator':CITE,'publisherRecord':retained,'cells':cells,
                '_publisherInformation':{'publisherRecord':retained,'columns':columns}}
        data = {'entries':[{'source':CITE,'subjectId':'record'}]}
        old = '1'*8+'-0000-0000-0000-'+('1'*12)
        new = '2'*8+'-0000-0000-0000-'+('2'*12)
        one = fact(old,'equipment_condition','Rebolted: No',publisher=published,kind='problem',source_column='Rebolted')
        same = {**one,'id':new}
        bolt = fact('3'*8+'-0000-0000-0000-'+('3'*12),'equipment_condition','Bolt Conditions: No bolts',
                    publisher=published,kind='problem',source_column='Bolt Conditions')
        def proof(extra):
            return accounting.account(item,scoped([item],data,[one,bolt,extra]),False)
        result = proof(same)
        self.assertEqual(result['accounting'][0]['reason'],'conflicting_current_cell_reading')
        self.assertEqual(result['reviewPublisherInformation']['equivalentCurrentReadings'],
                         [{**columns[0],'sourceSubjectId':'record','readingIds':[old,new]}])
        for competing in ({**same,'value':'Rebolted: Yes'},{**same,'subject':'another-problem'},
                          {**same,'publisher':{**published,'sourceRowId':'nearby-problem'}}):
            self.assertNotIn('equivalentCurrentReadings',proof(competing)['reviewPublisherInformation'])

    @unittest.skipUnless(os.environ.get('GUIDE_ESP_FACTS') and os.environ.get('GUIDE_CAPTURE_ESPINHACO'),
                         'requires the ordinary exported current facts and retained archive')
    def test_actual_espinhaco_current_facts_survive_regenerated_inventory_ids(self):
        raw=json.loads(Path(os.environ['GUIDE_ESP_FACTS']).read_bytes())
        with patch.object(capture.blobs,'path',return_value=Path(os.environ['GUIDE_CAPTURE_ESPINHACO'])):
            items=[item for item,_ in capture.website({'id':'real','original_blob':'fixture'},
                'https://www.cabodaroca.pt/sectores/espinhaco')]
        facts=[]
        for r in raw:
            loc=r['citation']['locator']
            facts.append(fact(r['id'],r['field'],r['value'],subject=r['subject_key'],block=loc.get('sourceBlock'),
                publisher=loc.get('publisherRecord'),source_column=loc.get('sourceColumn'),photo=loc.get('documentaryPhoto')))
        index=scoped(items,{},facts)
        counts=Counter()
        unknown=[]
        for item in items:
            if item['kind']!='tableRow':
                continue
            accounted=accounting.account(item,index,False)['accounting']
            counts.update((item['locator']['language'],r['status'],r['reason']) for r in accounted)
            grade=next(cell for cell in item['cells'] if cell['label']=='Grade')
            if grade['text']=='?':
                unknown.append(next(r for r in accounted if r['field']=='grade'))
        self.assertGreater(counts['pt','read','native_witness_current_cell_reading'],1000)
        self.assertGreater(counts['en','read','independent_publisher_language_counterpart'],900)
        self.assertEqual(len(unknown),22)
        self.assertTrue(all(r['status']!='ignore' and r['details']['meaning']=='printed_grade_uncertain' for r in unknown))
