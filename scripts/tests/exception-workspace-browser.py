#!/usr/bin/env python3
"""Network-isolated browser journeys. Every source, identity and receipt is synthetic."""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import expect, sync_playwright

spec=importlib.util.spec_from_file_location('reviewer_fixture',Path(__file__).with_name('reviewer-browser.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
DOC,PAGE,CAND,STAMP,BATCH=map(f.ident,range(2000,2005))
SHA='a'*64

def document():
    citation=dict(sourceDocumentId=DOC,sourcePageId=PAGE,pageNumber=1,sourceText='São João ?',boundingBox=dict(x=.12,y=.2,width=.4,height=.05))
    payload=dict(entityType='area',name=dict(value='São João',citation=citation))
    issue=dict(id=CAND,kind='candidate',candidateId=CAND,pageId=PAGE,currentValue=payload,suggestedValue={**payload,'name':{**payload['name'],'value':'São João ?'}},revision=SHA,evidence=[citation],rationale='The source includes a placeholder.',resolution=None)
    return dict(documentId=DOC,currentSourceDocumentId=DOC,workspaceDocumentId=DOC,filename='Topo São João.pdf',sourceSha256=SHA,mediaType='application/pdf',
        pages=[dict(id=PAGE,pageNumber=1,width=800,height=600,text='São João ?',extractionVersion='test-v1')],
        candidates=[dict(id=CAND,display_name='São João',entity_type='area',raw_payload=payload,effectivePayload=payload,source_page_id=PAGE,source_citations=[citation],reviewRevision=SHA)],
        members=[dict(kind="candidate",id=CAND,publishable=True)],subjects=[],issues=[issue],mappings=[dict(kind='candidate',id=CAND,request=dict(selection=dict(visibility='MEMBERS')))],mappingRevision=0,
        captures=[dict(id=f.ident(2006),input_sha256='b'*64,deletion_state='deleted')],runs=[dict(id=f.ident(2007))],priorCorrections=[],
        readiness=dict(ready=False,processing=False,blockers=['Resolve open issues'],publishableCount=1),reviewSetSha256=SHA,stamp=None)

class Fixture(f.Fixture):
    def __init__(self,dist,grants=('review','submit','operate','configure')):
        super().__init__(dist);self.grants=grants;self.view=document();self.batches=[];self.attempts=[];self.uploads={};self.captures=[];self.actions=[];self.empty=False
    def route(self,route):
        request=route.request;url=urlparse(request.url);path=url.path;query=parse_qs(url.query);body=request.post_data_json if request.method=='POST' else None
        reply=None;status=200
        if path.endswith('-authorization'):
            key=path.rsplit('/',1)[-1].replace('-authorization','');permission=dict(operation='operate',submission='submit',configuration='configure').get(key,key)
            if permission not in self.grants:route.fulfill(status=403,content_type='application/json',body='{"error":"not_authorized"}');return
        if path.endswith('/inbox'):
            rows=[] if self.empty else [dict(id=DOC,name=self.view['filename'],mediaType='application/pdf',cleanupStatus='promoted',runStatus='completed',candidateCount=1,issueCount=0 if self.view['readiness']['ready'] else 1,bucket='submitted' if self.attempts and self.attempts[-1]['state']=='succeeded' else 'needs_review')]
            reply=dict(items=rows,counts=dict(inbox=len(rows),needs_review=len(rows),processing=len(self.captures)),total=len(rows))
        elif path.endswith('/review-workspace'):reply=copy.deepcopy(self.view)
        elif path.endswith('/resolutions'):
            assert body['reviewSetSha256']==self.view['reviewSetSha256'];assert request.headers['x-topomare-csrf']=='browser-fixture'
            self.actions.append(('correction',body));issue=self.view['issues'][0];issue['resolution']={'id':f.ident(2100)}
            self.view['candidates'][0]['effectivePayload']=issue['suggestedValue'] if body['action']=='use_suggestion' else body.get('value',issue['currentValue'])
            self.view['readiness'].update(ready=True,blockers=[]);self.view['reviewSetSha256']='c'*64;reply={'id':f.ident(2100)}
        elif path.endswith('/parser-feedback'):
            assert body['expectedFact']['extractionVersion']=='test-v1';self.actions.append(('feedback',body));reply=dict(id=f.ident(2101),clusterId=f.ident(2102))
        elif path.endswith('/final-stamp-batches'):
            assert self.view['readiness']['ready'];assert body['reviewSetSha256']==self.view['reviewSetSha256']
            self.actions.append(('stamp',body));self.view['stamp']={'id':STAMP,'outcome':body['outcome']};reply=self.view['stamp']
        elif path.endswith('/submission-batches') and request.method=='POST':
            assert self.view['stamp'];assert 'submittedByUserId' not in body
            self.actions.append(('submit',body));self.attempts=[dict(id=f.ident(2110),member_kind='candidate',member_id=CAND,state='failed',error_code='transport_lost',created_at=f.NOW)]
            self.batches=[dict(id=BATCH,filename=self.view['filename'],submitted=0,total=1,created_at=f.NOW)];reply=dict(id=BATCH,attempts=self.attempts)
        elif path.endswith('/submission-batches'):reply=dict(batches=self.batches)
        elif path.endswith('/retry'):
            self.actions.append(('retry',body));self.attempts.append(dict(id=f.ident(2111),member_kind='candidate',member_id=CAND,state='succeeded',receipt=dict(centralProposalId=f.ident(2112),centralState='SUBMITTED'),created_at=f.NOW))
            self.batches[0]['submitted']=1;reply=dict(id=BATCH,attempts=self.attempts)
        elif '/submission-batches/' in path:reply=dict(batch=self.batches[0],attempts=self.attempts)
        elif path.endswith('/timeline'):reply=dict(events=[dict(kind=kind,at=f.NOW,details={}) for kind in ['capture','cleanup','input_deleted','parse','correction','final_stamp']])
        elif path.endswith('/ingest-batches'):
            reply=dict(id=f.ident(2200),label=body['label']) if body else dict(batches=[])
        elif path.endswith('/uploads') and request.method=='POST':
            manifest=body['manifest'];canonical=json.dumps(manifest,separators=(',',':'),ensure_ascii=False).encode()
            uid=f.ident(2300+len(self.uploads));reply=dict(uploadId=uid,requestId=body['requestId'],manifestSha256=hashlib.sha256(canonical).hexdigest(),sizeBytes=manifest['sizeBytes'],chunkSizeBytes=8388608,committedBytes=0,status='active',expiresAt='2026-12-01T00:00:00Z')
            self.uploads[uid]=dict(status=reply,manifest=manifest,batchId=body['batchId']);self.actions.append(('upload',body))
        elif '/chunks/' in path:
            item=self.uploads[path.split('/')[-3]];item['status']['committedBytes']+=len(request.post_data_buffer);reply=item['status']
        elif '/uploads/' in path and path.endswith('/complete'):
            item=self.uploads[path.split('/')[-2]];capture=dict(id=f.ident(2400+len(self.captures)),filename=item['manifest']['fileName'],state='queued');self.captures.append(capture)
            reply=dict(capture=capture,preparation=dict(status='queued',recipeVersion='capture-cleanup-v2'),document=None,ingestionRun=None,verifiedSha256=SHA)
        if reply is None:return super().route(route)
        route.fulfill(status=status,content_type='application/json',body=json.dumps(reply))

def run(dist,output):
    output.mkdir(parents=True,exist_ok=True);results=[];errors=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'),headless=True,args=['--disable-dev-shm-usage','--disable-gpu','--renderer-process-limit=2'])
        def context(fixture,width=1500):
            ctx=browser.new_context(viewport=dict(width=width,height=1000),service_workers='block')
            ctx.add_cookies([dict(name='__Host-topomare-csrf',value='browser-fixture',url='https://review.test/',secure=True,sameSite='Strict')]);ctx.route('**/*',fixture.route)
            page=ctx.new_page();page.on('pageerror',lambda error:errors.append(str(error)));page.set_default_timeout(15000);return ctx,page
        fixture=Fixture(dist);ctx,page=context(fixture)
        try:
            page.goto('https://review.test/');expect(page.get_by_role('heading',name='Inbox',exact=True)).to_be_visible()
            for area in ['Inbox','Runs','Parsers','Submissions']:expect(page.get_by_role('navigation',name='Rockingest workspace').get_by_role('button',name=area,exact=True)).to_be_visible()
            page.get_by_role('button',name='Resolve issues',exact=True).click();expect(page.get_by_role('heading',name='Topo São João.pdf')).to_be_visible()
            expect(page.get_by_role('button',name='Approve & Submit to RockDB')).to_be_disabled()
            page.get_by_role('button',name='Locate evidence').click();expect(page.locator('.citation-selected')).to_have_count(1)
            page.get_by_role('button',name='Rotate page').click();page.get_by_role('button',name='Zoom in').click();expect(page.locator('svg.source-evidence-svg > g')).to_have_attribute('transform','translate(600 0) rotate(90)')
            page.get_by_role('button',name='Cited region 1').click();expect(page.get_by_text('Fields citing the selected region')).to_be_visible()
            page.get_by_role('textbox',name='Resolution reason').fill('Confirmed the question mark in the source.')
            page.get_by_role('button',name='Use suggestion',exact=True).click();expect(page.get_by_role('button',name='Approve & Submit to RockDB')).to_be_enabled()
            assert [a[0] for a in fixture.actions]==['correction'];results.append('exception correction highlights source regions through zoom and rotation')
            page.get_by_role('button',name='Approve & Submit to RockDB').click();expect(page.get_by_role('button',name='Submit approved document')).to_be_visible()
            assert [a[0] for a in fixture.actions]==['correction','stamp','submit']
            page.get_by_role('navigation',name='Rockingest workspace').get_by_role('button',name='Submissions',exact=True).click()
            expect(page.get_by_text('0/1 RockDB receipts',exact=False)).to_be_visible();page.get_by_role('button',name='Retry unfinished proposals').click();expect(page.get_by_text('1/1 RockDB receipts',exact=False)).to_be_visible()
            results.append('human document approval precedes submission and partial failure has an exact retry')
            page.goto(f'https://review.test/?view=source&source={DOC}&stage=stamp');expect(page.get_by_role('heading',name='Topo São João.pdf')).to_be_visible();results.append('legacy source deep link opens document workspace')
            page.set_viewport_size(dict(width=390,height=844));expect(page.get_by_role('region',name='Facts and issues')).to_be_visible();page.screenshot(path=str(output/'exception-mobile.png'),full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth+1');results.append('responsive page and facts workspace fits a narrow viewport')
        finally:ctx.close()
        empty=Fixture(dist,grants=('review',));empty.view.update(candidates=[],issues=[],members=[],mappings=[]);empty.view['readiness'].update(ready=True,blockers=[],publishableCount=0)
        ctx,page=context(empty)
        try:
            page.goto(f'https://review.test/?view=source&source={DOC}');page.get_by_role('button',name='Finish review — nothing to submit').click();assert [a[0] for a in empty.actions]==['stamp'];results.append('review-only empty outcome records approval without a RockDB call')
            expect(page.get_by_role('navigation',name='Rockingest workspace').get_by_role('button',name='Submissions')).to_have_count(0)
        finally:ctx.close()
        pattern=Fixture(dist,grants=('review',));ctx,page=context(pattern)
        try:
            page.goto(f'https://review.test/?view=source&source={DOC}')
            page.get_by_role('button',name='Report parser pattern').click()
            page.get_by_role('textbox',name='Problem',exact=True).fill('The printed placeholder is missed repeatedly.')
            page.get_by_role('textbox',name='Expected name',exact=True).fill('São João')
            page.get_by_role('textbox',name='Exact cited text',exact=True).fill('São João ?')
            page.locator('button').filter(has_text='Report parser pattern').click()
            expect(page.get_by_text('Pattern linked to parser improvement')).to_be_visible()
            assert [a[0] for a in pattern.actions]==['feedback']
            assert pattern.view['issues'][0]['resolution'] is None
            results.append('parser pattern reporting preserves the unresolved current-document issue')
        finally:ctx.close()
        clean=Fixture(dist,grants=('review',));clean.view['issues']=[];clean.view['readiness'].update(ready=True,blockers=[])
        ctx,page=context(clean)
        try:
            page.goto('https://review.test/');page.get_by_role('button',name='Review document',exact=True).click()
            page.get_by_role('button',name='Approve for submission',exact=True).click()
            assert [a[0] for a in clean.actions]==['stamp']
            results.append('a clean document reaches approval directly from Inbox without pipeline stages')
        finally:ctx.close()
        uploads=Fixture(dist);uploads.empty=True;ctx,page=context(uploads)
        try:
            page.goto('https://review.test/');page.locator('input[type=file]').set_input_files([dict(name='dirty.pdf',mimeType='application/pdf',buffer=b'%PDF-1.7 fixture'),dict(name='guide.docx',mimeType='application/vnd.openxmlformats-officedocument.wordprocessingml.document',buffer=b'PK\x03\x04fixture'),dict(name='topos.zip',mimeType='application/zip',buffer=b'PK\x03\x04fixture')])
            expect(page.get_by_text('received',exact=True)).to_have_count(3,timeout=30000)
            assert len(uploads.captures)==3 and len({u['batchId'] for u in uploads.uploads.values()})==1
            assert not any(a[0]=='stamp' for a in uploads.actions);results.append('PDF DOCX ZIP upload receipts share one batch and leave preparation pending')
        finally:ctx.close()
        assert not errors,errors
        (output/'exception-workspace-report.json').write_text(json.dumps(dict(results=results,pageErrors=errors,syntheticEvidence=True,browserVersion=browser.version,builtAssets={str(p.relative_to(dist)):hashlib.sha256(p.read_bytes()).hexdigest() for p in dist.rglob('*') if p.is_file()}),indent=2))
        browser.close()
    print(json.dumps(dict(passed=len(results),results=results)))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--dist',type=Path,default=Path('apps/web/dist'));parser.add_argument('--output',type=Path,required=True);args=parser.parse_args();run(args.dist,args.output)
