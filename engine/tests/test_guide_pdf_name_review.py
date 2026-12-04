import json
from email.message import Message
from io import BytesIO
from pathlib import Path
from shutil import which
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import test_guide_observer as fixtures
from rockingest_engine import blobs, guide_observer, guide_pdf_name_review
from rockingest_guide_observer import __main__ as observer, engineering, pdf_name_review, proposals, review


def test_font():
    for candidate in ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
                      '/usr/share/fonts/google-noto/NotoSans-Regular.ttf'):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate,32)
    raise unittest.SkipTest('requires DejaVu Sans or Noto Sans for the raster control')


class ReadDatabase(fixtures.Q):
    def execute(self,sql,params=()):
        if sql.startswith('SELECT p.id,p.number,p.sha256'):
            rows = self.test.pages
            if len(params)==3:
                rows = [r for r in rows if r['number']==params[1] and r['id']==str(params[2])]
        elif 'SELECT input FROM units' in sql:
            rows = [{'input':self.test.inventory}]
        elif 'FROM facts f JOIN' in sql:
            rows = []
        elif sql.startswith('SELECT 1 FROM source_import_sections'):
            rows = [{'exists':1}] if self.test.inventory_current else []
        else:
            return super().execute(sql,params)
        return SimpleNamespace(fetchone=lambda:next(iter(rows),None),fetchall=lambda:rows)


class ServiceFeed(observer.Feed):
    def __init__(self,test):
        self.test = test
        self.opened = []

    def request(self,path,params,limit,*,capability=None):
        headers = self.test.headers.copy()
        if capability is not None:
            headers['X-Guide-Evidence-Capability'] = capability
            self.opened.append(path)
        response = self.test.client.get(guide_observer.PREFIX+path,headers=headers,params=params)
        if response.status_code!=200:
            raise observer.FeedError(response.status_code,response.json()['error'])
        headers = Message()
        for name,value in response.headers.items():
            headers[name] = value
        return response.content,headers


class PDFNameReview(unittest.TestCase):
    def setUp(self):
        fixtures.GuideObserverAPI.setUp(self)
        self.db = ReadDatabase(self)
        self.inventory_current = True
        self.path = self.section+f'/{fixtures.INVENTORY}'
        self.feed = ServiceFeed(self)
        subject = fixtures.uid(10)
        image = Image.new('RGB',(800,480),'white')
        draw = ImageDraw.Draw(image)
        font = test_font()
        text,spans,entries = [],[],[]

        def region(left,top,right,bottom):
            return {'x':left/image.width,'y':top/image.height,'width':(right-left)/image.width,
                    'height':(bottom-top)/image.height}

        def cell(x,y,printed,observed,*,ink='black'):
            extent = draw.textbbox((x,y),printed,font=font)
            draw.text((x,y),printed,font=font,fill=ink)
            start = sum(map(len,text))
            text.extend((observed,' '))
            box = region(*extent)
            spans.append({'start':start,'end':start+len(observed),'box':box,'rotation':0})
            return {'text':observed,'region':box}

        draw.rectangle((64,45,635,84),fill=(35,117,127))
        heading = cell(70,50,'Boulder 14','Boulder 14',ink='white')
        for y,mark,visible,name,observed_mark in ((105,'A','Puerta Clara','PuertaClara','A'),
                  (185,'B','España bonita','España bonita','B'),(265,'D','La manana','Lamanana','C')):
            label = cell(70,y,mark,observed_mark)
            literal = cell(150,y,visible,name)
            grade = cell(500,y,'6B','6B')
            proof = {'layout':guide_pdf_name_review.LAYOUT,'heading':'Boulder 14',
                     'headingRegion':heading['region'],'rowRegion':region(65,y,590,y+55),
                     'cells':{'label':label,'name':literal,'grade':grade},'pageId':fixtures.uid(30)}
            entries.append({'place':'Boulder 14','number':observed_mark,'name':name,
                            'subjectId':subject if observed_mark=='B' else None,'appearances':[],
                            'source':{'page':5,'table':proof}})
        text = ''.join(text)
        with BytesIO() as raw:
            image.save(raw,format='PNG'); image_sha = blobs.put(raw.getvalue())
        text_sha = blobs.put(text.encode())
        for entry in entries:
            proof = entry['source']['table']
            proof.update(textSha256=text_sha,pageImageSha256=image_sha)
        scanned = entries[0]['source']['table']
        scanned.update(sourceLayout='fading_lettered_boulder_table',secondTextReading='tesseract-panel',
                       panelRegion=region(50,40,640,340),visualReadingSha256='f'*64,headingReadingSha256='c'*64)
        self.pages = [{'id':fixtures.uid(30),'number':5,'sha256':text_sha,'blob':text_sha,'captured_sha':text_sha,
                       'image_blob':image_sha,'image_sha':image_sha,'regions':[],'capture_kind':'foreground_capture',
                       'native_geometry':True,'width':image.width,'height':image.height,
                       'geometry':{'imageSha256':image_sha,'layers':[{'text':text,'spans':spans}]}}]
        self.inventory = {'entries':entries,'section':'Arches','unresolved':[{
            **entries[0]['source']['table'],'page':5,'number':'A','code':'lettered_table_sector_context_unverified'}]}
        self.source = {'versionId':fixtures.EDITION,'entries':entries,'sections':[{'section':'Arches','unresolved':[]}]}
        self.sqlite = proposals.proposal_db(Path(self.temp)/'names.sqlite')
        self.addCleanup(self.sqlite.close)

    def coverage(self):
        return self.feed.page(self.path.removeprefix(guide_observer.PREFIX)+'/coverage',0,None,16)

    def ingest_sidecar(self):
        page = self.coverage()
        with self.sqlite:
            self.sqlite.execute('INSERT INTO sections(source,edition,section,inventory) VALUES(?,?,?,?)',
                            (fixtures.SOURCE,fixtures.EDITION,'Arches',fixtures.INVENTORY))
            proposals.install_pending_scans(self.sqlite)
            section = self.sqlite.execute('SELECT * FROM sections').fetchone()
            observer.section_step(self.sqlite,self.feed,section,100,10)
            state = self.sqlite.execute('SELECT * FROM capture_scans').fetchone()
            proposals.store_capture_page(self.sqlite,state,page,100,10)
        return page

    def test_signed_crops_are_scope_bound_and_recheck_capture_geometry(self):
        listing = self.coverage()
        packets = [row for row in listing['items'] if row['kind']==pdf_name_review.KIND]
        self.assertEqual(len(packets),3)
        first = next(packet for packet in packets if packet['number']=='A')
        self.assertEqual(first['retention'],'unassigned')
        second = next(packet for packet in packets if packet['number']=='B')
        witness = next(ref for ref in first['evidence'] if ref['role']==pdf_name_review.NAME)
        path = self.path+'/evidence/'+witness['id']
        reopen = lambda item,cap=None: self.client.get(path,headers={**self.headers,
            'X-Guide-Evidence-Capability':cap or witness['capability']},params={'item':item['key'],'snapshot':listing['snapshot']})
        self.assertEqual(reopen(first).headers['X-Evidence-Source-Sha256'],self.pages[0]['image_sha'])
        self.assertEqual(reopen(second).status_code,404)
        tampered = witness['capability'][:-1]+('a' if witness['capability'][-1]!='a' else 'b')
        self.assertEqual(reopen(first,tampered).status_code,403)
        with patch.object(guide_observer.time,'time',return_value=9_000_000_000):
            self.assertEqual(reopen(first).json()['error'],'guide_observer_evidence_capability_expired')
        self.inventory['entries'][0]['source']['table']['cells']['name'] = self.inventory['entries'][1]['source']['table']['cells']['name']
        self.assertEqual(reopen(first).json()['error'],'pdf_name_review_row_unverified')
        self.inventory_current = False
        self.assertEqual(reopen(first).json()['error'],'inventory_superseded')

    @unittest.skipUnless(which('tesseract'),'requires the independent raster reader')
    def test_normal_review_worker_records_raster_difference_and_no_false_cross_row_promotion(self):
        if not {'eng','por','spa'}<=pdf_name_review.installed_languages():
            self.skipTest('requires the commissioned OCR language packs')
        self.ingest_sidecar()
        for now in range(100,105):
            pdf_name_review.step(self.sqlite,self.feed,now)
        checks = [json.loads(row[0]) for row in self.sqlite.execute('SELECT result FROM pdf_name_checks')]
        self.assertEqual({(r['state'],r['reason']) for r in checks},{('match','same_raster_and_retained_name'),
                         ('mismatch','raster_word_boundary'),('unverified','pdf_name_raster_row_label_unverified')})
        findings = self.sqlite.execute('SELECT * FROM holds WHERE key IN (SELECT key FROM review_findings)').fetchall()
        self.assertEqual(len(findings),1)
        hold = findings[0]; doc = json.loads(hold['observation'])
        self.assertEqual(doc['hold']['detail']['sourceAssertion']['value'],'Puerta Clara')
        self.assertEqual(doc['hold']['detail']['currentAssertion']['value'],'PuertaClara')
        self.assertEqual(hold['state'],'open')
        self.assertTrue(review.current_evidence(self.sqlite,hold,doc))
        self.assertEqual(review.alarm(self.sqlite,200,50)['unresolved'],1)
        before = len(self.feed.opened)
        pdf_name_review.step(self.sqlite,self.feed,108)
        self.assertEqual(len(self.feed.opened),before)
        with self.sqlite:
            review.step(self.sqlite,109)
        self.assertEqual(self.sqlite.execute('SELECT state FROM holds WHERE key=?',(hold['key'],)).fetchone()[0],'open')
        coordinator = engineering.writable(Path(self.temp)/'engineering.sqlite')
        self.addCleanup(coordinator.close)
        engineering.intake(coordinator,self.sqlite,110,20)
        work = coordinator.execute('SELECT observation FROM work WHERE hold_key=?',(hold['key'],)).fetchone()
        self.assertEqual(json.loads(work[0])['triage']['status'],'independent_triage_required')

    @unittest.skipUnless(which('tesseract'),'requires the independent raster reader')
    def test_added_diacritic_requires_ink_and_plain_same_glyph_in_the_cell(self):
        if not {'eng','por','spa'}<=pdf_name_review.installed_languages():
            self.skipTest('requires the commissioned OCR language packs')
        font = test_font()
        x,y,w,h = font.getbbox('La mañana')
        image = Image.new('L',(w-x+24,h-y+24),255)
        ImageDraw.Draw(image).text((12-x,12-y),'La mañana',font=font,fill=0)
        with BytesIO() as body:
            image.save(body,'PNG'); raw = body.getvalue()
        detected = pdf_name_review.coherent(raw,'spa+por+eng',(7,13),pdf_name_review.NAME_CONFIDENCE,pdf_name_review.canon)
        self.assertIsNotNone(detected)
        result = pdf_name_review.compare('La manana',detected,raw,'spa+por+eng')
        self.assertEqual(result[:2],('mismatch','raster_additional_diacritic'))
