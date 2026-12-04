"""Exercise large ordinary HTTP and observer SQLite scans without source fixtures."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import test_guide_observer as fixture
from test_guide_pdf_name_review import ReadDatabase, ServiceFeed
from rockingest_engine import blobs, guide_observer, guide_observer_projection, guide_pdf_name_review
from rockingest_engine.db import canonical
from rockingest_guide_observer import __main__ as observer, proposals


class LargeDatabase(ReadDatabase):
    def execute(self,sql,params=()):
        test = self.test
        if sql.startswith('SELECT s.section,s.updated_at,u.xmin') and str(params[1])==fixture.INVENTORY:
            rows = [{'section':test.website_section,'inventory_revision':test.revision}]
        elif 'octet_length(u.input' in sql and str(params[1])==fixture.INVENTORY:
            test.bound_metadata_reads+=1
            rows = [{'section':test.website_section,'basis':'f'*64,'stage':0,'count':554,
                     'bytes':test.inventory_bytes,'inventory_revision':test.revision}]
        elif 'AS source_only FROM units' in sql:
            rows = [{'source_only':True}]
        elif 'SELECT 1 FROM facts WHERE version_id=' in sql:
            rows = []
        elif sql.startswith('SELECT p.id,p.number,p.sha256') and len(params)==4:
            rows = [r for r in test.pages if r['number']==params[1] and (params[2] is None or r['id']==str(params[2]))]
        elif 'AS page_revision' in sql:
            rows = [{'id':p['id'],'page_revision':test.pages_revision,'unit_id':p['id'],'capture_revision':'40'}
                    for p in test.pages]
        else:
            return super().execute(sql,params)
        from types import SimpleNamespace
        return SimpleNamespace(fetchone=lambda:next(iter(rows),None),fetchall=lambda:rows)


def region(x,y,w,h):
    return {'x':x,'y':y,'width':w,'height':h}


class LargePDF(TestCase):
    get = fixture.GuideObserverAPI.get
    evidence = fixture.GuideObserverAPI.evidence

    def setUp(self):
        fixture.GuideObserverAPI.setUp(self)
        self.enterContext(patch.object(guide_observer_projection,'cache',guide_observer_projection.ProjectionCache()))
        self.db = LargeDatabase(self)
        self.inventory_current = True
        self.revision = self.pages_revision = '41'
        self.bound_metadata_reads = 0
        self.pages = []
        entries,issues = [],[]
        for page in range(1,103):
            page_id = fixture.uid(20_000+page)
            text = []
            spans = []
            rows = []
            for i in range(6):
                index = (page-1)*6+i
                y = .1+i*.11
                label = chr(65+i)
                name = f'Climb study {index}'
                reading = {'label':{'text':label,'region':region(.08,y,.03,.025)},
                           'name':{'text':name,'region':region(.2,y,.36,.025)}}
                for c in reading.values():
                    start = sum(map(len,text))
                    text.extend([c['text'],' '])
                    r = c['region']
                    spans.append({'start':start,'end':start+len(c['text']),
                                  'box':r,'rotation':0})
                proof = {'layout':guide_pdf_name_review.LAYOUT,'pageId':page_id,'rowRegion':region(.06,y-.01,.60,.06),
                         'cells':reading,'pageImageSha256':self.crop}
                rows.append((index,(label,name,proof)))
            content = ''.join(text)
            sha = blobs.put(content.encode())
            self.pages.append({'id':page_id,'number':page,'sha256':sha,'blob':sha,'captured_sha':sha,'image_blob':self.crop,
                 'image_sha':self.crop,'regions':[],'capture_kind':'foreground_capture','native_geometry':True,
                 'width':16,'height':12,'geometry':{'imageSha256':self.crop,'layers':[{'text':content,'spans':spans}]}})
            for index,(label,name,proof) in rows:
                proof['textSha256']=sha
                if index<554:
                    entries.append({'place':f'Study {page}','number':label,'name':name,'sourceRowKey':str(index),
                        'appearances':[],'source':{'page':page,'table':proof},
                        'sourceHolds':[{'code':'source_heading_unresolved','page':page}]})
                    issues.append({**proof,'page':page,'number':label,'code':'lettered_table_sector_context_unverified'})
                elif index<604:
                    issues.append({**proof,'page':page,'number':label,'cells':{'label':proof['cells']['label']},
                                   'code':'lettered_table_row_alignment_unverified'})
        for number in range(131):
            issues.append({'code':'retained_diagram_unverified','page':1+number%102,'number':str(number)})
        self.inventory = {'entries':entries,'section':'Arches','unresolved':issues}
        self.source = {'versionId':fixture.EDITION,'entries':entries,'sections':[{'section':'Arches','unresolved':issues}]}
        self.inventory_bytes = len(canonical(self.inventory))
        self.sqlite = proposals.proposal_db(Path(self.temp)/'large.sqlite')
        self.addCleanup(self.sqlite.close)
        self.feed = ServiceFeed(self)
        self.item_path = self.items.removeprefix(guide_observer.PREFIX)
        self.coverage_path = self.item_path.replace('/items','/coverage')
        with self.sqlite:
            self.sqlite.execute('INSERT INTO sections(source,edition,section,inventory) VALUES(?,?,?,?)',
                                (fixture.SOURCE,fixture.EDITION,'Arches',fixture.INVENTORY))
            proposals.install_pending_scans(self.sqlite)

    def section_row(self):
        return self.sqlite.execute('SELECT * FROM sections').fetchone()

    def scan(self,now,start_first=False):
        if start_first:
            self.assertEqual(observer.section_step(self.sqlite,self.feed,self.section_row(),now,10),'section_observed')
        while self.section_row()['cursor']:
            self.assertEqual(observer.section_step(self.sqlite,self.feed,self.section_row(),now,10),'section_observed')
        return self.section_row()

    def test_paginated_http_to_sqlite_closes_only_after_last_unique_page(self):
        first = self.get(self.items,limit=10).json()
        self.assertEqual(first.get('total'),1289)
        self.assertEqual(first['nextOffset'],10)
        earlier = self.get(self.items,offset=1205,limit=20,snapshot=first['snapshot'])
        self.assertEqual(earlier.status_code,200)
        self.assertEqual(self.get(self.items,offset=1205).status_code,409)
        self.assertEqual(observer.section_step(self.sqlite,self.feed,self.section_row(),100,10),'section_observed')
        self.assertIsNone(self.section_row()['last_complete'])
        self.assertEqual(observer.report(self.sqlite,300,100)['coverage']['incompleteScans'],1)
        path = Path(self.temp)/'large.sqlite'
        self.sqlite.close()
        self.sqlite = proposals.proposal_db(path)
        self.addCleanup(self.sqlite.close)
        row = self.scan(105)
        self.assertEqual((row['last_complete'],row['item_count']),(105,1289))
        self.assertEqual(self.projection.call_count,1)
        self.assertEqual(self.bound_metadata_reads,1)
        self.assertEqual(self.sqlite.execute("SELECT count(*) FROM holds WHERE state='open'").fetchone()[0],1289)
        self.assertEqual(self.sqlite.execute('SELECT count(*) FROM history').fetchone()[0],1289)
        self.scan(120,start_first=True)
        self.assertEqual(self.sqlite.execute('SELECT count(*) FROM history').fetchone()[0],1289)
        self.assertEqual(self.sqlite.execute('SELECT min(first_seen) FROM holds').fetchone()[0],100)

    def test_scope_revokes_old_handle_when_a_late_page_changes(self):
        first = self.get(self.items,limit=1).json()
        bound = None
        cursor=0
        while cursor is not None and not bound:
            page = self.feed.page(self.item_path,cursor,first['snapshot'],32)
            bound = next(((item,spec) for item in page['items'] for spec in item['evidence']
                          if spec['kind']=='page-text' and spec['expectedTextSha256']),None)
            cursor=page['nextOffset']
        self.assertIsNotNone(bound)
        item,spec = bound
        evidence_path = self.items.removesuffix('/items')+'/evidence/'+spec['id']
        self.assertEqual(self.evidence(evidence_path,spec,item['key'],first['snapshot']).status_code,200)
        self.scan(100,start_first=True)
        held = self.sqlite.execute("SELECT key FROM holds WHERE state='open' ORDER BY key DESC LIMIT 1").fetchone()[0]
        self.revision='42'
        self.source['sections'][0]['unresolved'].pop()
        self.inventory_bytes=len(canonical(self.inventory))
        self.assertEqual(self.get(self.items,offset=1205,snapshot=first['snapshot']).status_code,409)
        self.assertEqual(self.evidence(evidence_path,spec,item['key'],first['snapshot']).status_code,409)
        self.assertEqual(observer.section_step(self.sqlite,self.feed,self.section_row(),250,10),'section_observed')
        self.assertEqual(self.sqlite.execute("SELECT state FROM holds WHERE key=?",(held,)).fetchone()[0],'open')
        self.assertEqual(self.sqlite.execute("SELECT count(*) FROM holds WHERE state='not_reported'").fetchone()[0],0)
        self.scan(260)
        self.assertEqual(self.sqlite.execute("SELECT count(*) FROM holds WHERE state='not_reported'").fetchone()[0],1)
        self.assertEqual(self.projection.call_count,2)

    def test_coverage_has_604_real_name_packets_and_denies_divergent_cells(self):
        notices=[]
        cursor,basis=0,None
        while cursor is not None:
            page=self.feed.page(self.coverage_path,cursor,basis,26)
            notices.extend(page['items'])
            cursor,basis=page['nextOffset'],page['snapshot']
        names=[row for row in notices if row['kind']==guide_pdf_name_review.KIND]
        self.assertEqual(len(notices),706)
        self.assertEqual(len(names),604)
        self.assertEqual(sum(r['status']=='bound' for r in names),554)
        self.assertEqual(sum(r['status']=='pdf_table_name_geometry_unverified' for r in names),50)
        warm_due={}
        for _ in range(100):
            self.assertEqual(proposals.scan_step(self.sqlite,self.feed,200,40,warm_due),'coverage_page_observed')
            captured=self.sqlite.execute('SELECT * FROM capture_scans').fetchone()
            if captured['complete_snapshot']:
                break
        self.assertEqual(captured['complete_snapshot'],basis)
        self.assertEqual(self.sqlite.execute('SELECT count(*) FROM capture_items').fetchone()[0],706)
        self.assertEqual(self.sqlite.execute('SELECT count(*) FROM capture_pending').fetchone()[0],0)
        self.assertEqual(self.bound_metadata_reads,1)
        expected = names[0]
        spec = expected['evidence'][0]
        coverage_root = self.items.removesuffix('/items')+'/evidence/'+spec['id']
        self.assertEqual(self.evidence(coverage_root,spec,expected['key'],basis).status_code,200)
        self.assertEqual(self.evidence(coverage_root,spec,names[-1]['key'],basis).status_code,404)
        self.pages_revision='42'
        self.pages[-1]['geometry_sha']='2'*64
        old_page=self.get(self.items.removesuffix('/items')+'/coverage',offset=630,snapshot=basis)
        self.assertEqual((old_page.status_code,old_page.json()['error']),(409,'guide_observer_snapshot_changed'))
        late_change=self.evidence(coverage_root,spec,expected['key'],basis)
        self.assertEqual((late_change.status_code,late_change.json()['error']),(409,'guide_observer_snapshot_changed'))
        conflict=deepcopy(self.inventory['unresolved'][0])
        conflict['cells']['name']['text']='Divergent literal'
        self.inventory['unresolved'].append(conflict)
        self.revision='43'
        self.inventory_bytes=len(canonical(self.inventory))
        changed_read = self.evidence(coverage_root,spec,expected['key'],basis)
        self.assertEqual((changed_read.status_code,changed_read.json()['error']),(409,'guide_observer_snapshot_changed'))
        fresh=self.get(self.items.removesuffix('/items')+'/coverage',offset=102,snapshot=self.feed.page(self.coverage_path,0,None,20)['snapshot'])
        self.assertEqual(fresh.status_code,200)
        changed=fresh.json()['items'][0]
        self.assertEqual(changed['key'],expected['key'])
        self.assertEqual(changed['status'],'pdf_table_name_row_ambiguous')
        self.assertFalse(changed['evidence'])

