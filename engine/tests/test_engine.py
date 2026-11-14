import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import httpx
from dbos import DBOS
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, capture, extract, semantics, intake, review, views, workflows, delivery
from rockingest_engine.db import APP, connect, database_url, migrate, uid, add_unit, schedule_next, digest, canonical

ACTOR = '11f039ef-2578-436c-8794-9ce3ce8d2657'


def interpretation(value='7A+'):
    return {'entities': [{'ref': 'climb', 'kind': 'problem', 'name': 'Moedinhas', 'label': '', 'parentRef': None,
        'citation': {'pageNumber': 1, 'quote': 'Moedinhas 7A+'}, 'facts': [
            {'field': 'grade', 'sourceField': '', 'value': value, 'pageNumber': 1, 'quote': 'Moedinhas 7A+', 'uncertain': False, 'note': ''}]}]}


def finish_review(version_id):
    with connect() as db:
        unit = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify' AND receipt IS NULL ORDER BY ordinal LIMIT 1", (version_id,)).fetchone()
    assert unit is not None, 'extraction must schedule independent verification'
    with patch('rockingest_engine.semantics.review', return_value={'output': {'accepted': True, 'issues': []}, 'provider': {'fixture': True}}):
        workflows.attempt_unit(str(unit['id']), 0)


def save_settings(case, settings):
    """Save settings for one test and put the shared row back exactly as it was.

    Admission only admits an account in the saved configuration (5710821), so a
    removed or disabled account cannot run from a captured one. The row may not
    exist yet in a fresh database, and every module shares it, so it is upserted
    here and restored (or removed again) when the test ends.
    """
    with connect() as db:
        previous = db.execute('SELECT configuration,revision,paused FROM settings WHERE id=1').fetchone()
        db.execute("""INSERT INTO settings(id,configuration,revision,paused) VALUES(1,%s,%s,false)
            ON CONFLICT(id) DO UPDATE SET configuration=excluded.configuration,revision=excluded.revision,paused=false""",
                   (Jsonb(settings['configuration']), settings['revision']))
    def restore():
        with connect() as db:
            if previous is None:
                db.execute('DELETE FROM settings WHERE id=1')
            else:
                db.execute('UPDATE settings SET configuration=%s,revision=%s,paused=%s WHERE id=1',
                           (Jsonb(previous['configuration']), previous['revision'], previous['paused']))
    case.addCleanup(restore)
    return settings


class only_source:
    """Run maintenance as if this were the only source: the legacy backfill takes a bounded batch of pages, and other
    tests' sources in the shared database must not crowd this one out. The sources it retires are restored exactly."""
    def __init__(self, source_id):
        self.source_id = source_id

    def __enter__(self):
        with connect() as db:
            self.retired = [row['id'] for row in db.execute(
                'UPDATE sources SET retired_at=now() WHERE retired_at IS NULL AND id<>%s RETURNING id', (self.source_id,)).fetchall()]
        return self

    def __exit__(self, *_):
        with connect() as db:
            db.execute('UPDATE sources SET retired_at=NULL WHERE id=ANY(%s::uuid[])', ([str(i) for i in self.retired],))
        return False


class NoBody(httpx.SyncByteStream):
    def __iter__(self):
        raise AssertionError('PDF body was downloaded before consent')
        yield b''


class CaptureTests(unittest.TestCase):
    def test_image_response_budget_is_separate_from_html_and_pdf_consent(self):
        payload=b'abcdefghijk'
        with patch.object(capture,'MAX_HTML',10),patch.object(capture,'MAX_IMAGE',20):
            with httpx.Client(transport=httpx.MockTransport(lambda _:httpx.Response(200,
                    headers={'content-type':'image/png'},content=payload))) as client:
                result=capture.fetch('https://example.org/map.png',image_only=True,client=client,validate=lambda x:x)
                self.assertEqual(result['data'],payload)
            for media,length,image_only in [('text/html',11,False),('image/png',21,True)]:
                with httpx.Client(transport=httpx.MockTransport(lambda _:httpx.Response(200,
                        headers={'content-type':media,'content-length':str(length)},stream=NoBody()))) as client:
                    with self.assertRaisesRegex(capture.CaptureError,'source_response_too_large'):
                        capture.fetch('https://example.org/large',image_only=image_only,client=client,validate=lambda x:x)
            with httpx.Client(transport=httpx.MockTransport(lambda _:httpx.Response(200,
                    headers={'content-type':'application/pdf'},stream=NoBody()))) as client:
                self.assertEqual(capture.fetch('https://example.org/opaque',image_only=True,client=client,validate=lambda x:x),
                                 {'pdf':'https://example.org/opaque'})
            with httpx.Client(transport=httpx.MockTransport(lambda _:httpx.Response(200,
                    headers={'content-type':'image/png'},content=b'x'*21))) as client:
                with self.assertRaisesRegex(capture.CaptureError,'source_response_too_large'):
                    capture.fetch('https://example.org/oversized',image_only=True,client=client,validate=lambda x:x)

    def test_review_order_follows_printed_hierarchy_despite_earlier_map_citations(self):
        pages = {'map': {'number': 2, 'text': 'MAP'},
                 'detail': {'number': 3, 'text': 'Boulder A\n1. First\n2. Second\nBoulder B\nBoulder C\n3. Alicate'}}
        def cite(text, page='detail', visual=False):
            return {'pageId': page, 'pageNumber': pages[page]['number'], 'sourceText': text,
                    'locator': {'evidenceKind': 'visual', 'region': {'x': .4, 'y': .1}} if visual else {}}
        subjects, entities = {}, {}
        # Deliberately reverse insertion/UUID order, as with completed async jobs.
        for key, name, parent, quote in [('a', 'Boulder C', None, 'Boulder C'),
                                        ('b', 'Second', 'z', '2. Second'),
                                        ('c', 'Alicate', 'a', '3. Alicate'),
                                        ('d', 'Boulder B', None, 'Boulder B'),
                                        ('y', 'First', 'z', '1. First'),
                                        ('z', 'Boulder A', None, 'Boulder A')]:
            subjects[key] = {'key': key, 'name': name, 'parentKey': parent,
                             'facts': [{'field': 'topo_line', 'citation': cite(name, 'map', True)}]}
            entities[key] = {'citation': cite(quote)}
        self.assertEqual([s['name'] for s in views.document_subject_order(subjects, entities, pages)],
                         ['Boulder A', 'First', 'Second', 'Boulder B', 'Boulder C', 'Alicate'])
        # A missing source quote must never precede a located entry at offset -1.
        entities['z']['citation'] = cite('Missing heading')
        self.assertEqual(views.document_subject_order(subjects, entities, pages)[0]['name'], 'Boulder B')

    def test_pdf_url_makes_no_request(self):
        client = httpx.Client(transport=httpx.MockTransport(lambda _: self.fail('PDF request')))
        self.assertEqual(capture.fetch('https://example.org/guide.pdf', client=client, validate=lambda x: x),
                         {'pdf': 'https://example.org/guide.pdf'})

    def test_redirect_and_content_type_do_not_read_pdf(self):
        visited = []
        def handle(request):
            visited.append(request.url.path)
            return httpx.Response(302, headers={'location': '/opaque'}) if request.url.path == '/start' else \
                httpx.Response(200, headers={'content-type': 'application/pdf'}, stream=NoBody())
        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            result = capture.fetch('https://example.org/start', client=client, validate=lambda x: x)
        self.assertEqual(result, {'pdf': 'https://example.org/opaque'})
        self.assertEqual(visited, ['/start', '/opaque'])

    def test_embeds_are_choices_and_visible_text_is_captured(self):
        result = capture.html_page(b'<h1>Moedinhas 7A+</h1><script>secret script</script><a href="a.pdf">Guide</a>'
                                   b'<embed src="/download" type="application/pdf"><iframe src="/other">', 'https://example.org/')
        self.assertIn('Moedinhas 7A+', result['text'])
        self.assertNotIn('secret script', result['text'])
        self.assertEqual(len(result['pdfs']), 3)
        self.assertEqual(result['links'], [])

    def test_evidence_mismatch_fails(self):
        page = {'id': uid(), 'version_id': uid(), 'number': 1, 'sha256': 'a'*64, 'image_blob': None,
                'url': 'https://example.org', 'text': 'Moedinhas 7A+'}
        with self.assertRaisesRegex(ValueError, 'extraction_value_not_in_quote'):
            semantics.compile_graph(interpretation('8B'), page, uid())


class PersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        DBOS(config={'name': APP, 'system_database_url': database_url(), 'application_version': 'engine-v1',
                     'executor_id': 'tests', 'sys_db_pool_size': 4, 'max_executor_threads': 4})
        DBOS.listen_queues([])
        DBOS.launch()
        migrate()
        for queue in ('control', 'capture', 'extract', 'delivery'):
            DBOS.register_queue(queue, worker_concurrency=1, global_concurrency=1)

    def setUp(self):
        # These fixtures exercise the historical capture recipe. Forward migration
        # is qualified independently by the guidebook integration tests.
        patcher=patch('rockingest_engine.web_documents.upgrade')
        patcher.start();self.addCleanup(patcher.stop)

    @classmethod
    def tearDownClass(cls):
        DBOS.destroy()

    def test_unreadable_evidence_reports_its_cause_without_the_path(self):
        source=self.source()
        with connect() as db:
            version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
            data={'url':'https://example.org/unreadable.png','componentOnly':True}
            identifier=add_unit(db,version,'asset',data['url'],data)
        with patch('rockingest_engine.capture.fetch',side_effect=PermissionError(13,'Permission denied','/private/blob')):
            with self.assertLogs('rockingest_engine.workflows','WARNING') as logs:
                workflows.attempt_unit(identifier,0)
        self.assertIn('PermissionError',logs.output[0]);self.assertNotIn('/private/blob',logs.output[0])
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
        self.assertEqual(unit['error_code'],'evidence_access_denied')
        self.assertEqual(unit['last_execution_error'],'evidence_access_denied')
        self.assertEqual(unit['attempt'],1);self.assertIsNotNone(unit['retry_at'])

    def test_an_unparsable_answer_is_retried_at_once_but_the_same_failure_again_waits(self):
        source=self.source()
        with connect() as db:
            version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
            data={'url':'https://example.org/unparsable.png','componentOnly':True}
            identifier=add_unit(db,version,'asset',data['url'],data)
        def unparsable(*args,**kwargs):
            failure=RuntimeError('provider_output_invalid_json');failure.retry_after=1;raise failure
        def wait(attempt):
            with connect() as db:
                return db.execute('SELECT extract(epoch FROM retry_at-now()) AS s,attempt FROM units WHERE id=%s',(identifier,)).fetchone()
        with patch('rockingest_engine.capture.fetch',side_effect=unparsable):
            workflows.attempt_unit(identifier,0)
            first=wait(0)
            self.assertEqual(first['attempt'],1);self.assertLess(first['s'],5,'a first unparsable answer is tried again at once')
            workflows.attempt_unit(identifier,1)
            second=wait(1)
        self.assertEqual(second['attempt'],2)
        self.assertGreater(second['s'],50,'the same failure again waits like any repeated failure')

    def source(self):
        with connect() as db:
            return intake.accept(db, ACTOR, 'web:' + uid(), 'web', 'Test source', url='https://example.org/', scope='website')

    def test_image_limit_upgrade_rechecks_once_without_mutating_original_inputs(self):
        source=self.source()
        with connect() as db:
            version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
            data={'url':'https://example.org/large-map.png','componentOnly':True}
            identifier=add_unit(db,version,'asset',data['url'],data)
        with patch('rockingest_engine.capture.fetch',side_effect=capture.CaptureError('source_response_too_large',3600)):
            workflows.attempt_unit(identifier,0)
        with connect() as db:
            before=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(before['attempt'],1)
            workflows.recover_image_limits(db)
            after=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(after['input'],data)
            self.assertEqual(after['attempt'],2)
            self.assertIsNone(after['retry_at'])
            self.assertIsNotNone(db.execute('SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s',(before['workflow_id'],)).fetchone())
        workflows.retry_once(identifier,1)
        with connect() as db:
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone(),after)
        with patch('rockingest_engine.capture.fetch',side_effect=capture.CaptureError('source_response_too_large',3600)):
            workflows.attempt_unit(identifier,2)
        with connect() as db:
            before=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            workflows.recover_image_limits(db)
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone(),before)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action='capture.limit_recheck'",(identifier,)).fetchone()['n'],1)

    def test_concurrent_child_inserts_do_not_deadlock_source_arbitration(self):
        from threading import Barrier
        source=self.source()
        with connect() as db:
            version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
        inserted=Barrier(2)
        def submit(index):
            with connect() as db:
                identifier=add_unit(db,version,'asset','concurrent:'+str(index),{'url':f'https://example.org/{index}.png'})
                inserted.wait(timeout=10)  # Both transactions now hold FK key-share locks on this version.
                schedule_next(db,version)
            return identifier
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids=list(pool.map(submit,range(2)))
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE id=ANY(%s::uuid[])',(ids,)).fetchone()['n'],2)
            self.assertEqual(db.execute('''SELECT count(*) n FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.version_id=%s AND w.queue_name='capture' AND w.status IN ('ENQUEUED','PENDING')''',(version,)).fetchone()['n'],1)

    def test_fresh_guidebook_pages_have_one_preparation_owner_and_old_recipes_still_upgrade(self):
        from rockingest_engine import web_documents
        source,fact=self.ready_fact()
        with connect() as db:
            document=uid()
            db.execute('UPDATE versions SET web_recipe=%s WHERE id=%s',(web_documents.RECIPE,fact['version_id']))
            db.execute('''INSERT INTO review_documents(id,version_id,language,recipe,revision,outline,coverage,complete)
                VALUES(%s,%s,'en',%s,%s,'[]','{}',true)''',(document,fact['version_id'],web_documents.RECIPE,uid()))
            db.execute('''INSERT INTO review_document_pages(document_id,page_id,ordinal,section,source_blocks)
                VALUES(%s,%s,1,%s,'[]')''',(document,fact['page_id'],Jsonb({'path':[],'role':'welcome'})))
            db.execute('UPDATE pages SET interpretation_recipe=NULL WHERE id=%s',(fact['page_id'],))
            self.assertNotIn(fact['page_id'],[p['id'] for p in workflows.legacy_interpretation_pages(db)],
                             'Fresh guidebook pages belong to source arbitration, not legacy backfill')
            with patch('rockingest_engine.workflows.interpret_page') as native:
                web_documents.schedule_interpretation(db,fact['version_id'])
                native.assert_called_once()
                self.assertEqual(native.call_args.args[1]['id'],fact['page_id'])
            db.execute("UPDATE pages SET interpretation_recipe='obsolete-test-recipe' WHERE id=%s",(fact['page_id'],))
            # The backfill takes 20 pages at a time; other tests' sources must not crowd this one out.
            class Undo(Exception):
                pass
            try:
                with db.transaction():
                    db.execute("UPDATE sources SET retired_at=now() WHERE retired_at IS NULL AND id<>(SELECT source_id FROM versions WHERE id=%s)",(fact['version_id'],))
                    self.assertIn(fact['page_id'],[p['id'] for p in workflows.legacy_interpretation_pages(db)])
                    raise Undo
            except Undo:
                pass

    def test_metadata_heading_is_checked_by_native_agents_before_review_and_retrofitted(self):
        import copy
        from rockingest_engine import identity_quality
        for legacy in (False,True):
            with self.subTest(legacy=legacy):
                source=self.source();text='PARKING COORD. 38.694108, -9.435589'
                raw={'entities':[{'ref':'parking','kind':'place','name':'PARKING COORD.','label':'','parentRef':None,
                    'citation':{'pageNumber':1,'quote':text,'region':None},'facts':[
                        {'field':'latitude','sourceField':'','value':'38.694108','pageNumber':1,'quote':text,
                         'region':None,'uncertain':False,'note':''}]}]}
                with connect() as db:
                    version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
                    page_unit=add_unit(db,version['id'],'page','heading-fixture',{'number':1})
                    unit=db.execute('SELECT * FROM units WHERE id=%s',(page_unit,)).fetchone()
                    page_id=workflows.register_page(db,unit,{'blob':blobs.put(text.encode()),'text':text})
                    page=db.execute('SELECT * FROM pages WHERE id=%s',(page_id,)).fetchone()
                    identifier=add_unit(db,version['id'],'verify','original-heading',{'pageId':str(page_id),'candidateBlob':blobs.put(canonical(raw))})
                    original=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    result={'assessment':{'accepted':True,'issues':[]},**semantics.compile_graph(raw,page,identifier)}
                    if legacy:
                        with patch('rockingest_engine.identity_quality.defer_incoming',return_value=None):
                            workflows.commit_result(db,original,source,version,result)
                        self.assertEqual(identity_quality.pending_count(db,version['id']),1)
                    else:
                        workflows.commit_result(db,original,source,version,result)
                        self.assertFalse(db.execute('SELECT 1 FROM facts WHERE unit_id=%s',(identifier,)).fetchone())
                    before=db.execute('SELECT input,receipt FROM units WHERE id=%s',(identifier,)).fetchone()
                    identity_quality.schedule(db);identity_quality.schedule(db)
                    children=db.execute("SELECT * FROM units WHERE version_id=%s AND input->>'identityHeadingCheck'=%s",(version['id'],identity_quality.RECIPE)).fetchall()
                    self.assertEqual(len(children),1);child=children[0]
                    self.assertEqual(child['input']['candidateBlob'],original['input']['candidateBlob'])
                    self.assertFalse(db.execute('SELECT 1 FROM facts WHERE unit_id=%s AND ready AND NOT superseded',(identifier,)).fetchone())
                with patch('rockingest_engine.semantics.review',return_value={'output':{'accepted':False,'issues':['Coordinates heading is an attribute of PARKING, not a separate place.']},'provider':{'fixture':True}}):
                    workflows.attempt_unit(str(child['id']),0)
                with connect() as db:
                    repair=db.execute("SELECT * FROM units WHERE input_key=%s",('repair:'+str(child['id']),)).fetchone()
                    self.assertEqual(repair['kind'],'correct')
                    self.assertEqual(repair['input']['identityHeadingCheck'],identity_quality.RECIPE)
                corrected=copy.deepcopy(raw);corrected['entities'][0]['name']='PARKING'
                with patch('rockingest_engine.semantics.request',return_value={'output':corrected,'provider':{'fixture':True}}):
                    workflows.attempt_unit(str(repair['id']),0)
                finish_review(version['id'])
                with connect() as db:
                    current=db.execute('SELECT subject_name,field,value FROM facts WHERE version_id=%s AND ready AND NOT superseded',(version['id'],)).fetchall()
                    self.assertTrue(current);self.assertEqual({f['subject_name'] for f in current},{'PARKING'})
                    self.assertEqual(next(f['value'] for f in current if f['field']=='latitude'),'38.694108')
                    self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s',(identifier,)).fetchone(),before)
                    self.assertEqual(identity_quality.pending_count(db,version['id']),0)

    def test_web_image_scope_rechecks_copied_text_via_agents_and_preserves_human_payloads(self):
        from rockingest_engine import image_scope
        for protection in ('unreviewed','approved','prepared'):
            with self.subTest(protection=protection):
                source,text_fact=self.ready_fact()
                raw=interpretation()
                raw['entities'][0]['facts'][0].update(field='description',value='Moedinhas 7A+')
                with connect() as db:
                    version=db.execute('SELECT * FROM versions WHERE id=%s',(text_fact['version_id'],)).fetchone()
                    page=db.execute('SELECT * FROM pages WHERE id=%s',(text_fact['page_id'],)).fetchone()
                    data={'pageId':str(page['id']),'webEvidence':page['web_evidence']['manifestSha256'],
                          'evidenceScope':'image','visualBounds':dict(x=0,y=0,width=1,height=1),
                          'candidateBlob':blobs.put(canonical(raw))}
                    identifier=add_unit(db,version['id'],'verify',uid(),data)
                    original=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    # Reproduce a historical accepted image candidate, bypassing
                    # perform only to seed the exact defect being repaired.
                    workflows.commit_result(db,original,source,version,{'assessment':{'accepted':True,'issues':[]},
                        **semantics.compile_graph(raw,page,identifier)})
                    copied=db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='description'",(identifier,)).fetchone()
                    if protection=='approved':
                        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                            VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                            (uid(),uid(),copied['id'],ACTOR,copied['fact_sha256'],copied['evidence_sha256'],Jsonb(copied['value'])))
                    elif protection=='prepared':
                        db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input)
                            VALUES(%s,%s,%s,%s,%s)''',(uid(),source['id'],ACTOR,'a'*64,
                                Jsonb({'body':{'runId':str(version['id']),'decisions':[{'factSha256':copied['fact_sha256']}]}})))
                    before=db.execute('SELECT input,receipt FROM units WHERE id=%s',(identifier,)).fetchone()
                    self.assertEqual(image_scope.pending_count(db,version['id']),int(protection=='unreviewed'))
                    image_scope.schedule(db);image_scope.schedule(db)
                    checks=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'imageScopeCheck'",(version['id'],)).fetchall()
                    if protection!='unreviewed':
                        self.assertEqual(checks,[])
                        self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(copied['id'],)).fetchone(),copied)
                        continue
                    self.assertEqual(len(checks),1);check=checks[0]
                    self.assertEqual(check['input']['targetIds'],[str(copied['id'])])
                    self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(copied['id'],)).fetchone(),
                                     {'ready':False,'superseded':False})
                    self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(version['id'],)).fetchone()['complete_at'])
                with patch('rockingest_engine.semantics.review',side_effect=AssertionError('structural scope failure cannot be accepted')):
                    workflows.attempt_unit(str(check['id']),0)
                with connect() as db:
                    repair=db.execute('SELECT * FROM units WHERE input_key=%s',('repair:'+str(check['id']),)).fetchone()
                    self.assertIn('extraction_image_scope',repair['input']['issues'][0])
                with patch('rockingest_engine.semantics.request',return_value={'output':{'entities':[]},'provider':{'fixture':True}}) as agent:
                    workflows.attempt_unit(str(repair['id']),0)
                    agent.assert_called_once()
                finish_review(version['id'])
                with connect() as db:
                    self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s',(copied['id'],)).fetchone()['superseded'])
                    self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(text_fact['id'],)).fetchone(),text_fact)
                    self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s',(identifier,)).fetchone(),before)
                    self.assertEqual(image_scope.pending_count(db,version['id']),0)
                self.assertEqual(blobs.read(data['candidateBlob']),canonical(raw))

                # New extraction is rejected before it can enter semantic review.
                incoming={**original,'kind':'extract','input':{k:v for k,v in data.items() if k!='candidateBlob'}}
                with patch('rockingest_engine.semantics.request',return_value={'output':raw,'provider':{'fixture':True}}):
                    result=workflows.perform(incoming,source,version)
                self.assertIn('extraction_image_scope',result['issues'][0])

    def test_context_upgrade_rechecks_existing_candidates_and_never_copies_them_as_ready(self):
        from rockingest_engine import source_context
        source, fact = self.ready_fact()
        with connect() as db:
            old = db.execute('SELECT * FROM units WHERE id=%s', (fact['unit_id'],)).fetchone()
            db.execute("UPDATE units SET receipt=receipt-'semanticReviewRecipe' WHERE id=%s", (old['id'],))
            old_receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (old['id'],)).fetchone()['receipt']
            schedule_next(db, fact['version_id'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'],
                              'the source cannot be complete before maintenance registers its required revalidation')
            source_context.refresh(db)
            source_context.refresh(db)
            children = db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s',
                (fact['version_id'], f"context:{old['id']}:{source_context.RECIPE}")).fetchall()
            self.assertEqual(len(children), 1)
            child = children[0]
            self.assertEqual(child['kind'], 'verify')
            self.assertEqual(child['input']['candidateBlob'], old['input']['candidateBlob'])
            self.assertIsNone(child['receipt'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s', (fact['id'],)).fetchone(),
                             {'ready': False, 'superseded': True})
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s', (old['id'],)).fetchone()['receipt'], old_receipt)
        with patch('rockingest_engine.semantics.review', return_value={'output': {
                'accepted': False, 'issues': ['The article heading is not a physical area.']}, 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(child['id']), 0)
        with connect() as db:
            repair = db.execute("SELECT * FROM units WHERE input_key=%s AND kind='correct'", ('repair:'+str(child['id']),)).fetchone()
            self.assertEqual(repair['input']['issues'], ['The article heading is not a physical area.'])
            self.assertIsNone(db.execute('SELECT 1 FROM facts WHERE unit_id=%s', (child['id'],)).fetchone())

    def test_geographic_context_upgrade_rechecks_held_facts_and_keeps_human_decisions(self):
        from rockingest_engine import source_context
        source, fact = self.ready_fact()
        with connect() as db:
            db.execute("UPDATE units SET input=jsonb_set(input,'{sourceContextRecipe}','\"captured-source-context-v1\"') WHERE id=%s",
                       (fact['unit_id'],))
            db.execute('UPDATE facts SET ready=false WHERE id=%s', (fact['id'],))
            old = db.execute('SELECT * FROM units WHERE id=%s', (fact['unit_id'],)).fetchone()
            name = db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='name'", (fact['unit_id'],)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (uid(), uid(), name['id'], ACTOR, name['fact_sha256'], name['evidence_sha256'], Jsonb(name['value'])))
            source_context.refresh(db)
            source_context.refresh(db)
            children = db.execute('SELECT * FROM units WHERE input_key=%s',
                (f"context:{old['id']}:{source_context.RECIPE}",)).fetchall()
            self.assertEqual(len(children), 1)
            child = children[0]
            self.assertEqual(child['kind'], 'verify')
            self.assertIsNone(child['receipt'])
            self.assertEqual(child['input']['sourceContextRecipe'], source_context.RECIPE)
            self.assertEqual(child['input']['candidateBlob'], old['input']['candidateBlob'])
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s', (fact['id'],)).fetchone(),
                             {'ready': False, 'superseded': True})
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s', (name['id'],)).fetchone(), name)
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s', (old['id'],)).fetchone(),
                             {k: old[k] for k in ('input', 'receipt')})
        with patch('rockingest_engine.semantics.review', return_value={'output': {
                'accepted': False, 'issues': ['The overview skipped the containing area from the detailed section.']},
                'provider': {'fixture': True}}):
            workflows.attempt_unit(str(child['id']), 0)
        with connect() as db:
            repair = db.execute("SELECT * FROM units WHERE input_key=%s AND kind='correct'", ('repair:'+str(child['id']),)).fetchone()
            self.assertIsNotNone(repair)
            self.assertIsNone(db.execute('SELECT 1 FROM facts WHERE unit_id=%s', (child['id'],)).fetchone())

    def test_constructed_page_retires_disconnected_proposals_but_preserves_human_decisions(self):
        from rockingest_engine import source_context
        source, fact = self.ready_fact()
        with connect() as db:
            db.execute("UPDATE units SET input=input-'webEvidence' WHERE id=%s", (fact['unit_id'],))
            name = db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='name'", (fact['unit_id'],)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (uid(), uid(), name['id'], ACTOR, name['fact_sha256'], name['evidence_sha256'], Jsonb(name['value'])))
            source_context.refresh(db)
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s', (fact['id'],)).fetchone(),
                             {'ready': False, 'superseded': True})
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s', (name['id'],)).fetchone(),
                             {'ready': True, 'superseded': False})
            self.assertIsNotNone(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='source_context.retire_disconnected'", (fact['unit_id'],)).fetchone())

    def test_web_image_waits_for_text_identity_work_and_other_text_can_progress(self):
        source, fact = self.ready_fact()
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            base = {'pageId': str(page['id']), 'webEvidence': page['web_evidence']['manifestSha256']}
            visual = add_unit(db, fact['version_id'], 'extract', 'image-before-text', {**base, 'evidenceScope': 'image'})
            written = add_unit(db, fact['version_id'], 'extract', 'text-after-image', {**base, 'evidenceScope': 'text'})
            schedule_next(db, fact['version_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (visual,)).fetchone()['workflow_id'])
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (written,)).fetchone()['workflow_id'])
            unit = db.execute('SELECT * FROM units WHERE id=%s', (visual,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
        with patch('rockingest_engine.semantics.request', side_effect=AssertionError('no image agent before written identity context')):
            with self.assertRaisesRegex(RuntimeError, 'source_text_pending'):
                workflows.perform(unit, source, version)

    def test_current_cross_page_citations_survive_cleanup_and_prior_retirements_reverify_once(self):
        from rockingest_engine import source_context
        from rockingest_engine.web_evidence import construct
        from rockingest_engine.db import audit
        source, fact = self.ready_fact()
        with connect() as db:
            old = db.execute('SELECT * FROM units WHERE id=%s', (fact['unit_id'],)).fetchone()
            # The replacement verification below supersedes the page's earlier unreviewed
            # interpretation in the same commit, as source_context.refresh does. Left ready,
            # that interpretation is an established identity, and the re-parented climb is a
            # source_identity_conflict (identity consistency covers text since 4b20b61).
            source_context.retire_unreviewed(db, old['id'])
            context_id, context_unit = uid(), add_unit(db, fact['version_id'], 'capture', 'context-page', {})
            context_html = blobs.put(b'<p>Test area</p>')
            rendered = construct({'blob': context_html}, context_html, [])
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256,
                    image_blob,width,height,geometry,web_evidence)
                VALUES(%s,%s,%s,2,'https://example.org/context','Test area','Test area',%s,%s,%s,%s,%s,%s,%s)''',
                (context_id, fact['version_id'], context_unit, context_html, rendered['image_blob'],
                 rendered['image_blob'], rendered['width'], rendered['height'], Jsonb(rendered['geometry']),
                 Jsonb(rendered['webEvidence'])))
            context = db.execute('SELECT * FROM pages WHERE id=%s', (context_id,)).fetchone()
            add_unit(db, fact['version_id'], 'extract', 'context-evidence',
                     {'pageId': context_id, 'webEvidence': rendered['webEvidence']['manifestSha256']})
            candidate = interpretation()
            candidate['entities'][0]['parentRef'] = 'area'
            candidate['entities'].append({'ref': 'area', 'kind': 'area', 'name': 'Test area', 'label': '',
                'parentRef': None, 'citation': {'pageNumber': 2, 'quote': 'Test area'}, 'facts': []})
            identifier = add_unit(db, fact['version_id'], 'verify', 'cross-page-citations',
                {**old['input'], 'candidateBlob': blobs.put(canonical(candidate)),
                 'sourceContextRecipe': source_context.RECIPE, 'context': [source_context.snapshot(context)]})
        accepted_fixture = {'output': {'accepted': True, 'issues': []}, 'provider': {'fixture': True}}
        with patch('rockingest_engine.semantics.review', return_value=accepted_fixture):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            source_context.refresh(db)
            facts = db.execute('SELECT * FROM facts WHERE unit_id=%s', (identifier,)).fetchall()
            self.assertTrue(any(str(f['page_id']) == context_id for f in facts))
            self.assertTrue(all(f['ready'] and not f['superseded'] for f in facts),
                            'other-page identity citations do not make the owning presentation obsolete')
            retired = source_context.retire_unreviewed(db, identifier)
            audit(db, None, 'source_context.retire_disconnected', identifier,
                  {'pageId': context_id, 'facts': retired})  # Reproduce the former maintenance defect.
            self.assertEqual(len(source_context.misretired_citation_units(db, fact['version_id'])), 1)
            self.assertGreater(source_context.pending_refresh(db, fact['version_id']), 0)
            source_context.refresh(db)
            source_context.refresh(db)
            children = db.execute('SELECT * FROM units WHERE input_key=%s',
                ('citation-recovery:'+identifier+':owned-page-v1',)).fetchall()
            self.assertEqual(len(children), 1)
            child = children[0]
            self.assertEqual(child['kind'], 'verify')
            self.assertIsNone(child['receipt'])
            self.assertFalse(db.execute('SELECT 1 FROM facts WHERE unit_id=%s AND ready', (identifier,)).fetchone(),
                             'maintenance cannot reinstate facts without native verification')
        with patch('rockingest_engine.semantics.review', return_value=accepted_fixture):
            workflows.attempt_unit(str(child['id']), 0)
        with connect() as db:
            source_context.refresh(db)
            self.assertTrue(db.execute('SELECT 1 FROM facts WHERE unit_id=%s AND ready AND NOT superseded',
                                       (child['id'],)).fetchone())
            self.assertEqual(source_context.misretired_citation_units(db, fact['version_id']), [])

    def test_missing_cited_context_is_retrieved_before_reusing_and_reviewing_candidate(self):
        source, fact = self.ready_fact()
        raw = interpretation()
        raw['entities'][0]['parentRef'] = 'area'
        raw['entities'].insert(0, {'ref': 'area', 'kind': 'area', 'name': 'Example Valley', 'label': '',
            'parentRef': None, 'citation': {'pageNumber': 2, 'quote': 'Example Valley', 'region': None}, 'facts': []})
        candidate = blobs.put(canonical(raw))
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            context_id = uid()
            captured = add_unit(db, fact['version_id'], 'page', 'context-page', {})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (captured,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                VALUES(%s,%s,%s,2,'Area','Example Valley',%s,%s)''',
                (context_id, fact['version_id'], captured, 'a'*64, 'a'*64))
            optional = {'number': 3, 'text': 'x'*32000}
            data = {'pageId': str(page['id']), 'webEvidence': page['web_evidence']['manifestSha256'],
                'candidateBlob': candidate, 'context': [optional], 'evidenceScope': 'text',
                'sourceContextRecipe': 'captured-source-context-v1', 'issues': ['extraction_context_page_missing']}
            identifier = add_unit(db, fact['version_id'], 'correct', 'missing-context', data)
        with patch('rockingest_engine.semantics.request', side_effect=AssertionError('retrieving evidence does not require rewriting facts')):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            original = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(original['input'], data, 'stored input is immutable')
            self.assertEqual(original['receipt']['resolvedContextPages'], [context_id])
            self.assertTrue(original['receipt']['evidenceRevalidated'])
            verifier = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (identifier,)).fetchone()
            self.assertEqual([p['number'] for p in verifier['input']['context']], [2], 'required page outranks optional context in the budget')
            self.assertEqual(verifier['input']['candidateBlob'], candidate)
            self.assertIsNone(db.execute('SELECT 1 FROM facts WHERE unit_id=%s', (identifier,)).fetchone())
        with patch('rockingest_engine.semantics.review', return_value={'output': {
                'accepted': False, 'issues': ['The exact quote does not establish physical containment.']}, 'provider': {'fixture': True}}) as reviewer:
            workflows.attempt_unit(str(verifier['id']), 0)
        reviewer.assert_called_once()
        with connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM facts WHERE unit_id=%s', (verifier['id'],)).fetchone())

    def test_context_resolution_cannot_read_a_citation_from_another_source_version(self):
        from rockingest_engine.source_context import bind_cited_context
        source, fact = self.ready_fact()
        other, foreign = self.ready_fact()
        with connect() as db:
            db.execute('UPDATE pages SET number=900 WHERE id=%s', (foreign['page_id'],))
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            raw = interpretation()
            raw['entities'][0]['citation']['pageNumber'] = 900
            unit = {'id': uid(), 'version_id': fact['version_id'], 'input': {'pageId': str(page['id']),
                'webEvidence': page['web_evidence']['manifestSha256'], 'context': [], 'candidateBlob': blobs.put(canonical(raw))}}
            self.assertEqual(bind_cited_context(db, unit), unit)
            with self.assertRaisesRegex(ValueError, 'extraction_context_page_missing'):
                semantics.compile_graph(raw, page, unit['id'])
            # Captured pages are never renumbered. Committing it would leave the other
            # source's accepted interpretation citing a page it no longer has, and every
            # later maintenance pass in this shared database would stop on it.
            db.rollback()

    def test_technical_recovery_feeds_the_current_evidence_error_to_the_agent(self):
        source, fact = self.ready_fact()
        invalid = interpretation()
        invalid['entities'][0]['facts'][0]['quote'] = 'This quote is not present'
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
        unit = {'id': uid(), 'version_id': fact['version_id'], 'kind': 'correct', 'attempt': 0,
            'input': {'pageId': str(page['id']), 'webEvidence': page['web_evidence']['manifestSha256'],
                'candidateBlob': blobs.put(canonical(invalid)), 'context': [], 'issues': ['extraction_context_page_missing']}}
        with patch('rockingest_engine.semantics.request', return_value={'output': interpretation(), 'provider': {'fixture': True}}) as agent:
            result = workflows.perform(unit, source, version)
        self.assertTrue(agent.call_args.args[0]['input']['issues'][0].startswith('extraction_quote_not_in_evidence'))
        self.assertEqual(unit['input']['issues'], ['extraction_context_page_missing'], 'stored input and prior diagnostic remain unchanged')
        self.assertIn('candidateBlob', result)
        self.assertNotIn('assessment', result, 'correction still requires a separate semantic review')

    def test_visual_scope_correction_still_requires_independent_semantic_verification(self):
        import json
        from test_semantics import boulder_s,page
        source,prior=self.ready_fact()
        raw=boulder_s()
        for item,value,x in [(raw['entities'][1],'5',.49),(raw['entities'][2],'6',.59)]:
            item['facts']=[dict(field='topo_line',sourceField='',value=value,pageNumber=12,quote=value,
                region=dict(x=x,y=.4,width=.01881,height=.02),uncertain=False,note='')]
        with connect() as db:
            original=add_unit(db,prior['version_id'],'asset',uid(),{'number':12})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(original,)).fetchone()
            image=blobs.put(b'visual-scope-test')
            page_id=workflows.register_page(db,unit,{'text':page(12)['text'],'blob':image,'image_blob':image})
            candidate=blobs.put(json.dumps(raw).encode())
            identifier=add_unit(db,prior['version_id'],'correct',uid(),{'pageId':page_id,'recipe':semantics.RECIPE,
                'candidateBlob':candidate,'visualBounds':dict(x=.5,y=0,width=.5,height=1),
                'issues':['A neighbouring tile owns problem 5.']})
            before=db.execute('SELECT count(*) AS n FROM facts WHERE version_id=%s',(prior['version_id'],)).fetchone()['n']
        def correct_scoped(unit,*_):
            scoped=json.loads(blobs.read(unit['input']['candidateBlob']))
            self.assertEqual([e['ref'] for e in scoped['entities']],['s','six'])
            self.assertEqual(unit['input']['issues'],['A neighbouring tile owns problem 5.'])
            return {'output':scoped,'provider':{'fixture':True}}
        with patch('rockingest_engine.semantics.request',side_effect=correct_scoped) as corrector:
            workflows.attempt_unit(identifier,0)
        corrector.assert_called_once()
        with connect() as db:
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            self.assertEqual(receipt['scopeFilteredFacts'],1)
            verification=db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s",(identifier,)).fetchone()
            self.assertEqual([e['ref'] for e in json.loads(blobs.read(verification['input']['candidateBlob']))['entities']],['s','six'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE version_id=%s',(prior['version_id'],)).fetchone()['n'],before)
        with patch('rockingest_engine.semantics.review',return_value={'output':{'accepted':False,'issues':['The line identifies the wrong climb.']},'provider':{'fixture':True}}) as verifier:
            workflows.attempt_unit(str(verification['id']),0)
        verifier.assert_called_once()
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE version_id=%s',(prior['version_id'],)).fetchone()['n'],before)

    def test_visual_identity_conflict_cannot_pass_even_if_a_model_would_accept_it(self):
        source,fact=self.ready_fact()
        raw=interpretation();raw['entities'][0]['name']='Moedinhas 7A+'
        with connect() as db:
            identifier=add_unit(db,fact['version_id'],'verify',uid(),{'pageId':str(fact['page_id']),
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'photo',
                'visualBounds':dict(x=0,y=0,width=1,height=1)})
        with patch('rockingest_engine.semantics.review',side_effect=AssertionError('identity conflict needs repair before model verification')):
            workflows.attempt_unit(identifier,0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE unit_id=%s',(identifier,)).fetchone()['n'],0)
            result=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            self.assertFalse(result['assessment']['accepted'])
            self.assertIn('source_identity_conflict',result['assessment']['issues'][0])

    def test_photo_adds_visual_evidence_without_duplicate_identity_checkboxes(self):
        source,fact=self.ready_fact()
        raw=interpretation();raw['entities'][0]['citation']['quote']='Moedinhas\n7A+'
        raw['entities'][0]['facts']=[dict(field='topo_line',sourceField='',value='3',pageNumber=1,
            quote='3',region=dict(x=.3,y=.4,width=.1,height=.2),uncertain=False,note='')]
        with connect() as db:
            page=db.execute('SELECT * FROM pages WHERE id=%s',(fact['page_id'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            identifier=add_unit(db,fact['version_id'],'verify',uid(),{'pageId':str(fact['page_id']),
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'photo',
                'visualBounds':dict(x=0,y=0,width=1,height=1)})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},
                **semantics.compile_graph(raw,page,identifier)})
            fields=db.execute('SELECT field FROM facts WHERE unit_id=%s',(identifier,)).fetchall()
            self.assertEqual([f['field'] for f in fields],['topo_line'])
            line=db.execute('SELECT citation FROM facts WHERE unit_id=%s',(identifier,)).fetchone()['citation']
            self.assertEqual(line['locator']['subject']['key'],fact['subject_key'])
            self.assertTrue(line['locator']['contextCitations'],'visual fact retains its full supporting identity evidence')

    def test_visual_identity_scan_advances_past_a_full_batch_and_rechecks_changed_anchors(self):
        candidates=[]
        for _ in range(31):
            source=self.source()
            with connect() as db:
                version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
                asset_id=add_unit(db,version['id'],'asset',uid(),{})
                asset=db.execute('SELECT * FROM units WHERE id=%s',(asset_id,)).fetchone()
                image=blobs.put(b'identity-archive-fixture')
                page_id=workflows.register_page(db,asset,{'blob':image,'image_blob':image,'text':'Moedinhas 7A+'})
                page=db.execute('SELECT * FROM pages WHERE id=%s',(page_id,)).fetchone()
                identifier=add_unit(db,version['id'],'verify',uid(),{'pageId':page_id})
                unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},
                    **semantics.compile_graph(interpretation(),page,identifier)})
                fact=db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='grade'",(identifier,)).fetchone()
            candidates.append((fact,self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2))))
        identifiers=[identifier for _,identifier in candidates]
        with connect() as db:
            # More than one batch must complete even while already checked
            # versions remain active in the archive.
            for _ in range(10):workflows.repair_visual_identities(db)
            checked=db.execute("SELECT DISTINCT resource_id FROM audit WHERE action='visual_identity_checked' AND resource_id=ANY(%s::uuid[])",
                (identifiers,)).fetchall()
            self.assertEqual({str(r['resource_id']) for r in checked},set(identifiers))
            before=db.execute("SELECT count(*) AS n FROM audit WHERE action='visual_identity_checked' AND resource_id=ANY(%s::uuid[])",
                (identifiers,)).fetchone()['n']
            workflows.repair_visual_identities(db)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE action='visual_identity_checked' AND resource_id=ANY(%s::uuid[])",
                (identifiers,)).fetchone()['n'],before,'An unchanged archive must not generate idle audit rows')
            fact,identifier=candidates[-1]
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            db.execute("UPDATE entities SET citation=citation || %s WHERE version_id=%s AND key=%s",
                (Jsonb({'fixtureNewCitation':True}),fact['version_id'],fact['subject_key']))
            workflows.repair_visual_identities(db)
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE action='visual_identity_checked' AND resource_id=ANY(%s::uuid[])",
                (identifiers,)).fetchone()['n'],before+1)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt'],receipt)

    def add_topo_candidate(self, source, fact, bounds, *, value='3', uncertain=False, legacy=False):
        raw=interpretation()
        raw['entities'][0]['facts']=[dict(field='topo_line',sourceField='',value=value,pageNumber=1,
            quote=value,region=bounds,uncertain=uncertain,note='')]
        with connect() as db:
            page=db.execute('SELECT * FROM pages WHERE id=%s',(fact['page_id'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            identifier=add_unit(db,fact['version_id'],'verify',uid(),{'pageId':str(page['id']),
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'photo',
                'visualBounds':dict(x=0,y=0,width=1,height=1)})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            compiled=semantics.compile_graph(raw,page,identifier)
            if legacy:
                with patch('rockingest_engine.fact_evidence.reuse',return_value=None):
                    workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},**compiled})
            else:
                workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},**compiled})
            return identifier

    def test_overlapping_topo_passes_share_evidence_but_distinct_marks_and_values_do_not(self):
        source,fact=self.ready_fact()
        first=self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2))
        self.add_topo_candidate(source,fact,dict(x=.305,y=.405,width=.1,height=.195))
        self.add_topo_candidate(source,fact,dict(x=.32,y=.55,width=.02,height=.02))
        self.add_topo_candidate(source,fact,dict(x=.7,y=.4,width=.1,height=.2))
        self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2),value='4')
        self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2),uncertain=True)
        with connect() as db:
            lines=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='topo_line' AND NOT superseded",(fact['version_id'],)).fetchall()
            self.assertEqual(len(lines),4,'Only the same verified marking may share a review checkbox')
            original=next(f for f in lines if str(f['unit_id'])==first)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM fact_evidence WHERE fact_id=%s',(original['id'],)).fetchone()['n'],2)
            workspace=views.workspace(db,source['id'])
            visible=next(f for s in workspace['subjects'] for f in s['facts'] if f['key']==str(original['id']))
            self.assertEqual(visible['factSha256'],original['fact_sha256'])
            self.assertEqual(len(visible['sourceLocations']),3,'All independently checked boxes remain inspectable')

    def test_duplicate_reconciliation_preserves_approval_payload_and_native_receipts(self):
        from rockingest_engine.fact_evidence import reconcile
        from rockingest_engine.processing import history
        source,fact=self.ready_fact()
        first=self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2))
        with connect() as db:
            original=db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='topo_line'",(first,)).fetchone()
            body={'requestId':uid(),'runId':str(fact['version_id']),'decisions':[{
                'subjectKey':original['subject_key'],'field':'topo_line','factSha256':original['fact_sha256'],
                'evidenceSha256':original['evidence_sha256'],'decision':'approved','note':''}]}
            prepared=review.prepare(db,ACTOR,str(source['id']),body)
            authorization={'schemaVersion':1,'contract':'platform.approved-delivery.v1','id':uid(),
                'payloadSha256':prepared['payloadSha256'],'idempotencyKey':body['requestId'],
                'approvingUserId':ACTOR,'destination':'rockdb','applicationKey':'climbing-ingest'}
            review.commit(db,ACTOR,str(source['id']),body['requestId'],authorization)
        duplicate=self.add_topo_candidate(source,fact,dict(x=.305,y=.405,width=.1,height=.195),legacy=True)
        with connect() as db:
            before=db.execute('SELECT input,receipt FROM units WHERE id=%s',(duplicate,)).fetchone()
            reconcile(db);reconcile(db)
            after=db.execute('SELECT * FROM facts WHERE id=%s',(original['id'],)).fetchone()
            self.assertEqual(after,original,'Sharing supporting evidence must not rewrite an approved payload')
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s',(duplicate,)).fetchone(),before)
            self.assertTrue(db.execute("SELECT superseded FROM facts WHERE unit_id=%s AND field='topo_line'",(duplicate,)).fetchone()['superseded'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM fact_evidence WHERE fact_id=%s',(original['id'],)).fetchone()['n'],1)
            proof=review.proof(db,{'idempotencyKey':body['requestId'],'payloadSha256':prepared['payloadSha256'],'authorizationId':authorization['id']})
            self.assertEqual(proof['factCount'],1)
            records=history(db,source['id'],category='correction')
            adjustment=next(r for r in records['items'] if r['id'].startswith('evidence:'))
            self.assertEqual(adjustment['pageNumber'],1)
            self.assertIn('all citations retained',adjustment['summary'])
            self.assertEqual(adjustment['outcome'],'completed')

    def test_duplicate_reconciliation_preserves_an_in_progress_human_decision(self):
        from rockingest_engine.fact_evidence import reconcile
        source,fact=self.ready_fact()
        self.add_topo_candidate(source,fact,dict(x=.3,y=.4,width=.1,height=.2))
        duplicate=self.add_topo_candidate(source,fact,dict(x=.305,y=.405,width=.1,height=.195),legacy=True)
        with connect() as db:
            selected=db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='topo_line'",(duplicate,)).fetchone()
            body={'requestId':uid(),'runId':str(fact['version_id']),'decisions':[{
                'subjectKey':selected['subject_key'],'field':'topo_line','factSha256':selected['fact_sha256'],
                'evidenceSha256':selected['evidence_sha256'],'decision':'rejected','note':''}]}
            review.prepare(db,ACTOR,str(source['id']),body)
            reconcile(db)
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(selected['id'],)).fetchone()['superseded'])
            review.commit(db,ACTOR,str(source['id']),body['requestId'],None)
            reconcile(db)
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(selected['id'],)).fetchone()['superseded'])

    def test_prose_formatting_and_parent_aliases_share_exact_unchanged_primary_payloads(self):
        from rockingest_engine.fact_evidence import reconcile
        source,fact=self.ready_fact()
        parent_key=uid()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            cases=[('description','Moedinhas\n7A+','Moedinhas 7A+', 'Moedinhas 8A'),
                   ('parent',{'kind':'boulder','name':'Muro dos Fetiches','subjectKey':parent_key},
                    {'kind':'boulder','name':'Boulder S - Muro dos Fetiches','subjectKey':parent_key},
                    {'kind':'boulder','name':'Muro dos Fetiches','subjectKey':uid()})]
            for field,first_value,equivalent,distinct in cases:
                primary=None;created=[]
                for value in (first_value,equivalent,distinct):
                    identifier=add_unit(db,fact['version_id'],'verify',uid(),{})
                    unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    # Fixture for already verified output at the commit boundary.
                    candidate={**fact,'id':uid(),'field':field,'value':value,
                               'fact_sha256':digest([field,value,identifier]),
                               'citation':{**fact['citation'],'sourceText':'Moedinhas 7A+ ' if value==equivalent else 'Moedinhas 7A+'}}
                    candidate['evidence_sha256']=digest(candidate['citation'])
                    with patch('rockingest_engine.fact_evidence.reuse',return_value=None):
                        workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},'facts':[candidate]})
                    # Historical passes arrived in separate transactions; give
                    # their fixture rows that same unambiguous arrival order.
                    db.execute('UPDATE facts SET created_at=clock_timestamp() WHERE id=%s',(candidate['id'],))
                    created.append(candidate['id'])
                    if primary is None:primary=db.execute('SELECT * FROM facts WHERE id=%s',(candidate['id'],)).fetchone()
                reconcile(db)
                self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(primary['id'],)).fetchone(),primary)
                self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s',(created[1],)).fetchone()['superseded'])
                self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(created[2],)).fetchone()['superseded'])
                self.assertEqual(db.execute('SELECT count(*) AS n FROM fact_evidence WHERE fact_id=%s',(primary['id'],)).fetchone()['n'],1)

    def test_previously_accepted_duplicate_visual_identity_is_repaired_without_erasing_receipts(self):
        source,fact=self.ready_fact()
        raw=interpretation();raw['entities'][0]['name']='Moedinhas 7A+'
        with connect() as db:
            page=db.execute('SELECT * FROM pages WHERE id=%s',(fact['page_id'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            identifier=add_unit(db,fact['version_id'],'verify',uid(),{'pageId':str(fact['page_id']),
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'photo',
                'visualBounds':dict(x=0,y=0,width=1,height=1)})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},
                **semantics.compile_graph(raw,page,identifier)})
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            workflows.repair_visual_identities(db)
            workflows.repair_visual_identities(db)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt'],receipt)
            affected=db.execute('SELECT id,ready,superseded FROM facts WHERE unit_id=%s',(identifier,)).fetchall()
            self.assertTrue(affected)
            self.assertTrue(all(not f['ready'] and not f['superseded'] for f in affected))
            self.assertTrue(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'])
            repair=db.execute("SELECT input FROM units WHERE kind='correct' AND input_key=%s",('repair:'+identifier,)).fetchall()
            self.assertEqual(len(repair),1)
            self.assertEqual(set(repair[0]['input']['targetIds']),{str(f['id']) for f in affected})
    def test_identity_recheck_holds_only_changed_branch_and_references_preserving_decisions(self):
        self.check_identity_recheck_scope(visual=True)

    def test_text_identity_recheck_preserves_unrelated_facts_and_human_decisions(self):
        self.check_identity_recheck_scope(visual=False)

    def check_identity_recheck_scope(self,*,visual):
        from copy import deepcopy
        from test_semantics import entity,field
        source=self.source()
        raw={'entities':[
            entity('area','area','Test cliff','',None,'Test cliff',1),
            entity('b','sector','Bloco Superior','','area','Bloco Superior',1),
            entity('climb','problem','First','1','b','1. First 6b',1,
                   [field('grade','6b','1. First 6b',1)]),
            entity('other','boulder','Boulder C','C','area','Boulder C',1),
            entity('sibling','problem','Second','2','other','2. Second 6a',1,
                   [field('grade','6a','2. Second 6a',1)])],
            'references':[dict(ownerRef='area',targetRef='climb',
                citation=dict(pageNumber=1,quote='1. First 6b',region=None),uncertain=False,note='')]}
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            asset_id=add_unit(db,version['id'],'asset',uid(),{})
            asset=db.execute('SELECT * FROM units WHERE id=%s',(asset_id,)).fetchone()
            image=blobs.put(b'scoped-identity-fixture')
            page_id=workflows.register_page(db,asset,{'blob':image,'image_blob':image,
                'text':'Test cliff\nB / Bloco Superior\n1. First 6b\nBoulder C\n2. Second 6a'})
            page=db.execute('SELECT * FROM pages WHERE id=%s',(page_id,)).fetchone()
            identifier=add_unit(db,version['id'],'verify',uid(),{'pageId':page_id,
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'photo' if visual else 'text',
                **({'visualBounds':dict(x=0,y=0,width=1,height=1)} if visual else {})})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            workflows.commit_result(db,unit,source,version,{'assessment':{'accepted':True,'issues':[]},
                **semantics.compile_graph(raw,page,identifier)})
            original=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            facts=db.execute('SELECT * FROM facts WHERE unit_id=%s',(identifier,)).fetchall()
            reviewed=next(f for f in facts if f['subject_name']=='First' and f['field']=='grade')
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (uid(),uid(),reviewed['id'],ACTOR,reviewed['fact_sha256'],reviewed['evidence_sha256'],Jsonb(reviewed['value'])))
            # Only the container acquires a new text anchor. Its child still
            # depends on that parent; the sibling and human decision do not.
            text=deepcopy(raw);text['entities']=text['entities'][:2];text['references']=[]
            text['entities'][1]['label']='B'
            text['entities'][1]['citation']['quote']='B / Bloco Superior'
            text_id=add_unit(db,version['id'],'verify',uid(),{'pageId':page_id,'evidenceScope':'text'})
            text_unit=db.execute('SELECT * FROM units WHERE id=%s',(text_id,)).fetchone()
            workflows.commit_result(db,text_unit,source,version,{'assessment':{'accepted':True,'issues':[]},
                **semantics.compile_graph(text,page,text_id)})
            # Preserve a separately inherited decision as well as the direct one.
            inherited=next(f for f in facts if f['subject_name']=='First' and f['field']=='source_label')
            decision=db.execute('SELECT id FROM decisions WHERE fact_id=%s',(reviewed['id'],)).fetchone()['id']
            db.execute('UPDATE facts SET inherited_decision_id=%s WHERE id=%s',(decision,inherited['id']))
            prepared=next(f for f in facts if f['subject_name']=='First' and f['field']=='name')
            db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input)
                VALUES(%s,%s,%s,%s,%s)''',(uid(),source['id'],ACTOR,'a'*64,
                    Jsonb({'body':{'runId':str(version['id']),'decisions':[{'factSha256':prepared['fact_sha256']}]}})))
            before=db.execute('SELECT * FROM facts WHERE unit_id=%s ORDER BY id',(identifier,)).fetchall()
            workflows.repair_visual_identities(db)
            workflows.repair_visual_identities(db)
            after=db.execute('SELECT * FROM facts WHERE unit_id=%s ORDER BY id',(identifier,)).fetchall()
            expected={str(f['id']) for f in before if
                (f['subject_name'] in ('Bloco Superior','First') or f['field']=='climb_reference')
                and f['id'] not in (reviewed['id'],inherited['id'],prepared['id']) and not f['superseded']}
            self.assertTrue(expected)
            for old,new in zip(before,after):
                if str(old['id']) in expected:
                    self.assertFalse(new['ready'],f"{new['subject_name']} {new['field']}")
                    self.assertEqual({**new,'ready':old['ready']},old)
                elif old['subject_name']!='Test cliff':
                    self.assertEqual(new,old,'unrelated facts and human decisions stay unchanged')
            repairs=db.execute("SELECT input FROM units WHERE input_key=%s",('repair:'+identifier,)).fetchall()
            self.assertEqual(len(repairs),1)
            self.assertEqual(set(repairs[0]['input']['targetIds']),expected)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt'],original)

    def test_accepting_native_text_review_cannot_bypass_identity_consistency(self):
        import json
        from rockingest_engine.identity_feedback import attach
        source,fact=self.ready_fact()
        raw=interpretation();raw['entities'][0]['name']='Moedinhas 7A+'
        with connect() as db:
            data=attach(db,fact['version_id'],{'pageId':str(fact['page_id']),
                'candidateBlob':blobs.put(canonical(raw)),'evidenceScope':'text'})
            self.assertTrue(data['identityAnchors'])
            identifier=add_unit(db,fact['version_id'],'verify',uid(),data)
        native={'accepted':True,'issues':[],'identityRechecks':[]}
        with patch('rockingest_engine.semantics.review',return_value={'output':native,'provider':{'fixture':True}}) as reviewer:
            workflows.attempt_unit(identifier,0)
        reviewer.assert_called_once()
        with connect() as db:
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            self.assertFalse(receipt['assessment']['accepted'])
            self.assertTrue(receipt['nativeAssessmentAccepted'])
            self.assertEqual(json.loads(blobs.read(receipt['responseBlob'])),native,'preserve the actual native response')
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE unit_id=%s',(identifier,)).fetchone()['n'],0)
            self.assertTrue(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'])
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE kind='correct' AND input_key=%s",('repair:'+identifier,)).fetchone())

    def test_image_with_no_text_is_interpreted_and_empty_page_is_not_shown_as_complete(self):
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE source_id=%s',(source['id'],)).fetchone()
            identifier = add_unit(db, version['id'], 'asset', uid(), {})
            unit = db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            image = blobs.put(b'image-fixture')
            page_id = workflows.register_page(db, unit, {'text':'','blob':image,'image_blob':image})
            units = db.execute("SELECT input FROM units WHERE input->>'pageId'=%s AND kind='extract'",(page_id,)).fetchall()
            self.assertEqual(len(units),3)
            self.assertEqual([round(u['input']['visualBounds']['height'],3) for u in units],[.333]*3)
            self.assertEqual(views.page_interpretations(db,version['id'])[page_id]['state'],'processing')

    def test_repeated_semantic_failure_yields_with_visible_incomplete_status(self):
        source, fact = self.ready_fact()
        with connect() as db:
            data={'pageId':str(fact['page_id']),'recipe':semantics.RECIPE,'candidateBlob':'a'*64,'repairCandidates':['a'*64]}
            identifier = add_unit(db,fact['version_id'],'correct',uid(),data)
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            workflows.schedule_repair(db,unit,data,['visual region identifies the wrong rock'])
            delayed=db.execute("SELECT * FROM units WHERE input_key=%s",('repair:'+identifier,)).fetchone()
            self.assertEqual(delayed['error_code'],'interpretation_not_verified')
            self.assertIsNotNone(delayed['retry_at'])
            self.assertIsNone(delayed['receipt'])
            self.assertEqual(views.page_interpretations(db,fact['version_id'])[str(fact['page_id'])]['state'],'waiting')

    def test_visual_upgrade_preserves_accepted_text_facts_and_replaces_failed_map_work(self):
        source, fact = self.ready_fact()
        with connect() as db:
            db.execute("UPDATE pages SET interpretation_recipe='source-relationships-v3',image_blob=%s WHERE id=%s",('a'*64,fact['page_id']))
            db.execute("UPDATE units SET input=jsonb_set(input,'{recipe}','\"source-relationships-v3\"') WHERE input->>'pageId'=%s",(str(fact['page_id']),))
            db.execute("UPDATE facts SET recipe='source-relationships-v3' WHERE page_id=%s",(fact['page_id'],))
            identifier=add_unit(db,fact['version_id'],'asset',uid(),{})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            map_id=workflows.register_page(db,unit,{'text':'MAP TITLE','blob':'b'*64,'image_blob':'b'*64})
            db.execute("UPDATE pages SET interpretation_recipe='source-relationships-v3' WHERE id=%s",(map_id,))
            db.execute("UPDATE units SET id=gen_random_uuid(),input=jsonb_set(input,'{recipe}','\"source-relationships-v3\"'), input_key='old:'||input_key WHERE input->>'pageId'=%s",(map_id,))
        with only_source(source['id']):
            workflows.maintain_once()
        with connect() as db:
            self.assertEqual(db.execute('SELECT interpretation_recipe FROM pages WHERE id=%s',(fact['page_id'],)).fetchone()['interpretation_recipe'],'source-relationships-v3')
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
            self.assertEqual(db.execute('SELECT interpretation_recipe FROM pages WHERE id=%s',(map_id,)).fetchone()['interpretation_recipe'],semantics.RECIPE)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'pageId'=%s AND input->>'recipe'='source-relationships-v3' AND receipt IS NULL",(map_id,)).fetchone())
            self.assertEqual(db.execute("SELECT count(*) AS n FROM units WHERE input->>'pageId'=%s AND input->>'recipe'=%s AND receipt IS NULL",(map_id,semantics.RECIPE)).fetchone()['n'],3)

    def test_upgrade_of_partial_page_keeps_accepted_compatible_facts(self):
        source,fact=self.ready_fact()
        with connect() as db:
            db.execute("UPDATE pages SET interpretation_recipe='source-relationships-v3' WHERE id=%s",(fact['page_id'],))
            db.execute("UPDATE facts SET recipe='source-relationships-v3' WHERE page_id=%s",(fact['page_id'],))
            add_unit(db,fact['version_id'],'correct',uid(),{'pageId':str(fact['page_id']),'recipe':'source-relationships-v3'})
        with only_source(source['id']):
            workflows.maintain_once()
        with connect() as db:
            actual=db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()
            self.assertEqual(actual,{'ready':True,'superseded':False})
            self.assertEqual(db.execute('SELECT interpretation_recipe FROM pages WHERE id=%s',(fact['page_id'],)).fetchone()['interpretation_recipe'],semantics.RECIPE)

    def test_visual_timeout_subdivides_work_and_remains_incomplete(self):
        source,fact=self.ready_fact()
        with connect() as db:
            identifier=add_unit(db,fact['version_id'],'extract',uid(),{'pageId':str(fact['page_id']),
                'recipe':semantics.RECIPE,'visualBounds':dict(x=0,y=0,width=1,height=1/3)})
        with patch('rockingest_engine.semantics.request',side_effect=RuntimeError('agent_timeout')):
            result=workflows.attempt_unit(identifier,0)
        self.assertTrue(result['subdivided'])
        with connect() as db:
            parent=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            ids=parent['receipt']['childUnits']
            children=db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) ORDER BY ordinal',(ids,)).fetchall()
            self.assertEqual(len(children),2)
            self.assertEqual([u['input']['visualBounds']['x'] for u in children],[0,.5])
            self.assertTrue(all(u['receipt'] is None for u in children))
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()['complete_at'])

    def test_repeated_visual_repair_subdivides_without_losing_child_receipt(self):
        source,fact=self.ready_fact()
        data={'pageId':str(fact['page_id']),'recipe':semantics.RECIPE,'candidateBlob':'a'*64,
              'repairCandidates':['a'*64],'visualBounds':dict(x=0,y=0,width=1,height=1/3)}
        with connect() as db:
            identifier=add_unit(db,fact['version_id'],'correct',uid(),data)
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            workflows.commit_result(db,unit,source,version,{'candidateBlob':'a'*64,'issues':['missing marked boulders']})
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            self.assertTrue(receipt['splitVisualEvidence'])
            self.assertEqual(len(receipt['childUnits']),2)

    def test_visual_upgrade_prioritizes_repair_over_uncounted_asset_backlog(self):
        source,fact=self.ready_fact()
        data={'pageId':str(fact['page_id']),'recipe':semantics.RECIPE,
              'visualBounds':dict(x=0,y=0,width=1,height=1/3)}
        with connect() as db:
            backlog=[add_unit(db,fact['version_id'],'extract',uid(),data) for _ in range(25)]
            important=add_unit(db,fact['version_id'],'correct',uid(),data)
        workflows.maintain_once()
        with connect() as db:
            self.assertTrue(db.execute('SELECT receipt FROM units WHERE id=%s',(important,)).fetchone()['receipt']['splitVisualEvidence'])
            self.assertGreater(db.execute('SELECT count(*) AS n FROM units WHERE id=ANY(%s::uuid[]) AND receipt IS NULL',(backlog,)).fetchone()['n'],0)


    def test_short_pdf_uses_distant_detail_pages_as_context(self):
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE source_id=%s', (source['id'],)).fetchone()
            db.execute("UPDATE versions SET media_type='application/pdf',capture_closed=false WHERE id=%s", (version['id'],))
            for number, text in [(1, 'AREA Baia\nCLASSIC PROBLEMS Logical Progression 6a+'), (12, 'Boulder S\n5. Logical Progression 6a+')]:
                identifier = add_unit(db, version['id'], 'page', str(number), {'number': number})
                unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
                workflows.register_page(db, unit, {'text': text, 'blob': blobs.put(text.encode())})
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='extract'", (version['id'],)).fetchone())
            db.execute('UPDATE versions SET capture_closed=true WHERE id=%s', (version['id'],))
            page = db.execute('SELECT * FROM pages WHERE version_id=%s AND number=1', (version['id'],)).fetchone()
            workflows.interpret_page(db, page)
            unit = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='extract'", (version['id'],)).fetchone()
            self.assertEqual(unit['input']['context'][0]['number'], 12)
            self.assertIn('Boulder S', unit['input']['context'][0]['text'])

    def test_multiple_values_of_one_field_survive_storage_and_review_projection(self):
        source, fact = self.ready_fact()
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            raw = interpretation()
            raw['entities'][0]['facts'] = [dict(field='description', sourceField='', value=value, pageNumber=1,
                quote='Moedinhas 7A+', uncertain=False, note='') for value in ('Moedinhas', '7A+')]
            identifier = add_unit(db, fact['version_id'], 'verify', 'multiple-values', {'pageId': str(page['id'])})
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            workflows.commit_result(db, unit, source, version, {'assessment': {'accepted': True, 'issues': []},
                **semantics.compile_graph(raw, page, identifier)})
            projected = views.workspace(db, source['id'])
            self.assertEqual({f['value'] for s in projected['subjects'] for f in s['facts'] if f['field']=='description'}, {'Moedinhas', '7A+'})

    def ready_fact(self):
        source = self.source()
        with connect() as db:
            unit = db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='capture'", (source['id'],)).fetchone()
            db.execute('INSERT INTO settings(id,configuration) VALUES(1,%s) ON CONFLICT DO NOTHING', (Jsonb({}),))
        with patch('rockingest_engine.capture.fetch', return_value={'url': source['url'], 'data': b'<p>Moedinhas 7A+</p>', 'media': 'text/html'}):
            workflows.attempt_unit(str(unit['id']), 0)
        # Keep this fact-review fixture independent of real category inference.
        with connect() as db:
            category_unit = db.execute("SELECT id FROM units WHERE version_id=%s AND kind='categorize_source'", (unit['version_id'],)).fetchone()
        with patch('rockingest_engine.source_categorization.perform', return_value={'categoryIds': [], 'reason': 'Synthetic fact-review fixture'}):
            workflows.attempt_unit(str(category_unit['id']), 0)
        with connect() as db:
            presentation=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='render_web'",(unit['version_id'],)).fetchone()
        workflows.attempt_unit(str(presentation['id']),0)
        with connect() as db:
            seal=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='seal_source'",(unit['version_id'],)).fetchone()
        workflows.attempt_unit(str(seal['id']),0)
        with connect() as db:
            from rockingest_engine.source_context import refresh
            refresh(db)
            extraction = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='extract' AND receipt IS NULL", (unit['version_id'],)).fetchone()
        with patch('rockingest_engine.semantics.request', return_value={'output': interpretation(), 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(extraction['id']), 0)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM facts WHERE version_id=%s', (unit['version_id'],)).fetchone())
        finish_review(unit['version_id'])
        with connect() as db:
            fact = db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade'", (unit['version_id'],)).fetchone()
        self.assertIsNotNone(fact)
        return source, fact

    def web_image_page(self, text='', image_size=.8):
        source=self.source()
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration) VALUES(1,'{}') ON CONFLICT DO NOTHING")
            version=db.execute('SELECT * FROM versions WHERE source_id=%s',(source['id'],)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s",(version['id'],))
            html=blobs.put(b'<main><img src="topo.png"></main>')
            db.execute("UPDATE versions SET capture_closed=true,sha256=%s,media_type='text/html' WHERE id=%s",(html,version['id']))
            identifier=add_unit(db,version['id'],'page',uid(),{})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            with patch('rockingest_engine.workflows.interpret_page'):
                page_id=workflows.register_page(db,unit,{'text':text,'blob':html,'image_blob':html,'width':1000,'height':1400})
            web={'manifestSha256':digest(page_id),'normalizedHtmlSha256':html,
                 'imageRegions':[{'boundingBox':dict(x=.1,y=.1,width=image_size,height=image_size)}]}
            db.execute("UPDATE pages SET web_evidence=%s,geometry=%s WHERE id=%s",
                       (Jsonb(web),Jsonb({'layers':[{'text':text,'spans':[]}]}),page_id))
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(identifier,))
            return source,db.execute('SELECT * FROM pages WHERE id=%s',(page_id,)).fetchone()

    def test_image_only_webpage_uses_visual_agents_without_empty_text_work(self):
        for text,size,scopes in [('',.8,{'image'}),('  \n ',.8,{'image'}),
                                 ('Boulder A',.8,{'text','image'}),('',.04,{'text'})]:
            with self.subTest(text=text,image_size=size):
                source,page=self.web_image_page(text,size)
                with connect() as db:
                    workflows.interpret_page(db,page)
                    work=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='extract'",(page['version_id'],)).fetchall()
                    self.assertEqual({u['input']['evidenceScope'] for u in work},scopes)
                    self.assertTrue(all(u['receipt'] is None for u in work),'native interpretation and review are still required')

    def test_empty_web_text_retrofit_preserves_started_work_and_requires_image_review(self):
        from rockingest_engine import empty_web_text
        for protection in ('none','queued','attempted','receipt','fact','feedback','missing_image','changed_evidence'):
            with self.subTest(protection=protection):
                source,page=self.web_image_page()
                with connect() as db:
                    workflows.interpret_page(db,page)
                    image=db.execute("SELECT * FROM units WHERE version_id=%s AND input->>'evidenceScope'='image'",(page['version_id'],)).fetchone()
                    data={'pageId':str(page['id']),'recipe':semantics.RECIPE,'evidenceScope':'text',
                          'webEvidence':page['web_evidence']['manifestSha256'],'fullText':'','text':''}
                    if protection=='feedback':data['feedbackId']=uid()
                    if protection=='changed_evidence':data['webEvidence']='b'*64
                    identifier=add_unit(db,page['version_id'],'extract',uid(),data)
                    if protection=='queued':db.execute("UPDATE units SET workflow_id='reserved-fixture' WHERE id=%s",(identifier,))
                    if protection=='attempted':
                        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                            settings_revision,reasoning_settings,prompt_sha256,state) VALUES(%s,%s,0,'topo_extraction',%s,
                            'fixture','fixture',1,'{}',%s,'failed')''',(uid(),identifier,uid(),'a'*64))
                    if protection=='receipt':db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(identifier,))
                    if protection=='fact':
                        fact_id=uid()
                        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                            field,value,citation,fact_sha256,evidence_sha256,ready) VALUES(%s,%s,%s,%s,%s,'area','Fixture',
                            'name','"Fixture"','{}',%s,%s,true)''',(fact_id,page['version_id'],page['id'],identifier,uid(),'a'*64,'b'*64))
                        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                            VALUES(%s,%s,%s,%s,'approved',%s,%s,'"Fixture"')''',(uid(),uid(),fact_id,ACTOR,'a'*64,'b'*64))
                        prior_fact=db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
                    if protection=='missing_image':db.execute('DELETE FROM units WHERE id=%s',(image['id'],))
                    before=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    empty_web_text.retire_pending(db)
                    after=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    if protection!='none':
                        self.assertEqual(after,before)
                        if protection=='fact':self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone(),prior_fact)
                        continue
                    self.assertEqual(after['input'],before['input'])
                    self.assertEqual(after['receipt']['skippedEmptyText'],empty_web_text.RECIPE)
                    self.assertEqual(after['receipt']['imageUnits'],[str(image['id'])])
                    self.assertNotIn('assessment',after['receipt'])
                    status=views.page_status_rows(db,page['version_id'])[0]
                    self.assertEqual(status['pending'],1)
                    self.assertFalse(status['extracted']);self.assertFalse(status['checked'])
                    self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(image['id'],)).fetchone(),{'receipt':None})
                with patch('rockingest_engine.semantics.request',return_value={'output':{'entities':[]},'provider':{'fixture':True}}) as agent:
                    workflows.attempt_unit(str(image['id']),0)
                    agent.assert_called_once()
                with connect() as db:
                    status=views.page_status_rows(db,page['version_id'])[0]
                    self.assertEqual(status['pending'],1);self.assertTrue(status['extracted']);self.assertFalse(status['checked'])
                finish_review(page['version_id'])
                with connect() as db:
                    status=views.page_status_rows(db,page['version_id'])[0]
                    self.assertEqual(status['pending'],0);self.assertTrue(status['checked'])
                    empty_web_text.retire_pending(db)
                    self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='interpretation.empty_text_skipped' AND resource_id=%s",(identifier,)).fetchone()['n'],1)

    def test_webpage_waits_for_images_then_interprets_one_coherent_presentation(self):
        import io
        from PIL import Image
        source=self.source()
        html=b'<main><h1>Boulder C</h1><img src="photo.png"><table><tr><td>3</td><td>Alicate de Crimpar</td><td>6c+</td></tr></table><a href="guide.pdf">Guide</a></main>'
        with connect() as db:
            unit=db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='capture'",(source['id'],)).fetchone()
        with patch('rockingest_engine.capture.fetch',return_value={'url':source['url'],'data':html,'media':'text/html'}):
            workflows.attempt_unit(str(unit['id']),0)
        with connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='extract'",(unit['version_id'],)).fetchone())
            renderer=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='render_web'",(unit['version_id'],)).fetchone()
            self.assertIsNone(renderer['workflow_id'])
            asset=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='asset'",(unit['version_id'],)).fetchone()
            page=db.execute('SELECT * FROM pages WHERE unit_id=%s',(unit['id'],)).fetchone()
            self.assertEqual(views.workspace(db,source['id'])['subjects'],[])
        image=io.BytesIO();Image.new('RGB',(400,250),'blue').save(image,format='PNG')
        with patch('rockingest_engine.capture.fetch',return_value={'url':asset['input']['url'],'data':image.getvalue(),'media':'image/png'}):
            workflows.attempt_unit(str(asset['id']),0)
        workflows.attempt_unit(str(renderer['id']),0)
        with connect() as db:
            updated=db.execute('SELECT * FROM pages WHERE id=%s',(page['id'],)).fetchone()
            self.assertEqual((updated['sha256'],updated['blob'],updated['text']),(page['sha256'],page['blob'],page['text']))
            self.assertIsNotNone(updated['image_blob'])
            self.assertEqual(len(updated['web_evidence']['imageRegions']),1)
            work=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='extract'",(unit['version_id'],)).fetchall()
            self.assertEqual({u['input']['evidenceScope'] for u in work},{'text','image'})
            self.assertEqual({u['input']['pageId'] for u in work},{str(page['id'])})
            self.assertEqual(len(views.workspace(db,source['id'])['reviewGroups']),1)
            self.assertEqual(set(views.page_interpretations(db,unit['version_id'])),{str(page['id'])})
            self.assertEqual(db.execute('SELECT decision FROM discovered_pdfs WHERE source_id=%s',(source['id'],)).fetchone()['decision'],'pending')
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='download'",(unit['version_id'],)).fetchone())
        from rockingest_engine.locations import locate
        boxes=locate({'sourceText':'Alicate de Crimpar'},updated)['boxes']
        self.assertEqual(len(boxes),1)
        photo=updated['web_evidence']['imageRegions'][0]['boundingBox']
        self.assertGreater(boxes[0]['y'],photo['y']+photo['height'])

    def test_text_rich_pdf_also_schedules_photo_interpretation(self):
        from test_semantics import page as fixture
        source=self.source()
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE source_id=%s',(source['id'],)).fetchone()
            db.execute("UPDATE versions SET media_type='application/pdf',capture_closed=true WHERE id=%s",(version['id'],))
            identifier=add_unit(db,version['id'],'page','3',{'number':3})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            bounds=dict(x=.1,y=.72,width=.4,height=.23)
            page_id=workflows.register_page(db,unit,{'text':fixture(3)['text'],'blob':'a'*64,'image_blob':'b'*64,
                                                   'geometry':{'imageRegions':[bounds]}})
            photo=db.execute("SELECT input FROM units WHERE input->>'pageId'=%s AND input->>'evidenceScope'='photo'",(page_id,)).fetchone()
            self.assertEqual(photo['input']['visualBounds'],bounds)
            self.assertTrue(photo['input']['visualDetail'])
            self.assertEqual(photo['input']['text'],'')

    def test_photo_retrofit_reads_guide_context_instead_of_legacy_job_context(self):
        from test_semantics import page as fixture
        source=self.source()
        bounds=dict(x=.1,y=.72,width=.4,height=.23)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE source_id=%s',(source['id'],)).fetchone()
            db.execute("UPDATE versions SET media_type='application/pdf',capture_closed=true WHERE id=%s",(version['id'],))
            # Reproduce an already captured guide and its old context-free jobs.
            with patch('rockingest_engine.workflows.interpret_page'):
                for number,text in [(1,'AREA BAÍA DO MEXILHOEIRO'),(3,fixture(3)['text'])]:
                    identifier=add_unit(db,version['id'],'page',str(number),{'number':number})
                    unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    page_id=workflows.register_page(db,unit,{'text':text,'blob':'a'*64,'image_blob':'b'*64,
                        'geometry':{'imageRegions':[bounds] if number==3 else []}})
            legacy=add_unit(db,version['id'],'extract','legacy-photo',{'pageId':page_id,
                'evidenceScope':'photo','visualBounds':bounds,'context':[]})
            db.execute("UPDATE units SET receipt='{}'::jsonb WHERE version_id=%s AND kind IN ('capture','page')",(version['id'],))
        workflows.maintain_once()
        workflows.maintain_once()
        with connect() as db:
            photos=db.execute("SELECT input FROM units WHERE input->>'pageId'=%s AND input->>'photoRecipe'=%s",
                              (page_id,workflows.PHOTO_RECIPE)).fetchall()
            self.assertEqual(len(photos),1)
            self.assertEqual([p['number'] for p in photos[0]['input']['context']],[1])
            self.assertEqual(photos[0]['input']['context'][0]['text'],'AREA BAÍA DO MEXILHOEIRO')
            self.assertEqual(photos[0]['input']['visualBounds'],bounds)
            old=db.execute('SELECT input,receipt FROM units WHERE id=%s',(legacy,)).fetchone()
            self.assertEqual(old['input']['context'],[],'original attempt input stays immutable')
            self.assertEqual(old['receipt']['replacedByPhotoRecipe'],workflows.PHOTO_RECIPE)

    def test_pdf_in_an_image_slot_remains_a_choice_and_does_not_block_the_webpage(self):
        source=self.source()
        with connect() as db:
            unit=db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='capture'",(source['id'],)).fetchone()
        with patch('rockingest_engine.capture.fetch',return_value={'url':source['url'],'data':b'<main><h1>Climbing area</h1><img src="opaque" alt="Topo guide"></main>','media':'text/html'}):
            workflows.attempt_unit(str(unit['id']),0)
        with connect() as db:
            asset=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='asset'",(unit['version_id'],)).fetchone()
            renderer=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='render_web'",(unit['version_id'],)).fetchone()
        with patch('rockingest_engine.capture.fetch',return_value={'pdf':'https://example.org/guide.pdf'}):
            workflows.attempt_unit(str(asset['id']),0)
        workflows.attempt_unit(str(renderer['id']),0)
        with connect() as db:
            page=db.execute('SELECT * FROM pages WHERE unit_id=%s',(unit['id'],)).fetchone()
            self.assertIsNotNone(page['image_blob'])
            self.assertEqual(page['web_evidence']['omissions'][0]['reason'],'pdf_choice')
            self.assertEqual(db.execute('SELECT decision FROM discovered_pdfs WHERE source_id=%s',(source['id'],)).fetchone()['decision'],'pending')
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='download'",(unit['version_id'],)).fetchone())

    def test_approval_is_exact_human_bound_and_requests_climb_assembly(self):
        source, fact = self.ready_fact()
        body = {'requestId': uid(), 'runId': str(fact['version_id']), 'decisions': [{
            'subjectKey': fact['subject_key'], 'field': fact['field'], 'factSha256': fact['fact_sha256'],
            'evidenceSha256': fact['evidence_sha256'], 'decision': 'approved', 'note': ''}]}
        with connect() as db:
            prepared = review.prepare(db, ACTOR, str(source['id']), body)
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s', (fact['id'],)).fetchone())
        authorization = {'schemaVersion': 1, 'contract': 'platform.approved-delivery.v1', 'id': uid(),
                         'payloadSha256': prepared['payloadSha256'], 'idempotencyKey': body['requestId'],
                         'approvingUserId': ACTOR, 'destination': 'rockdb', 'applicationKey': 'climbing-ingest'}
        with self.assertRaises(Exception):
            with connect() as db:
                review.commit(db, ACTOR, str(source['id']), body['requestId'], {**authorization, 'approvingUserId': uid()})
        with connect() as db:
            receipt = review.commit(db, ACTOR, str(source['id']), body['requestId'], authorization)
        with connect() as db:
            replay = review.commit(db, ACTOR, str(source['id']), body['requestId'], authorization)
            self.assertEqual(receipt, replay)
            self.assertEqual(len(receipt['decisionIds']), 1)
            self.assertEqual(receipt['deliveryIds'], [body['requestId']])
            self.assertIsNone(db.execute('SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s', ('deliver:' + body['requestId'] + ':0',)).fetchone(),
                              'Raw Fact approval must never schedule Raw Fact delivery')
            self.assertEqual(db.execute('SELECT state FROM deliveries WHERE id=%s', (body['requestId'],)).fetchone()['state'], 'reviewed')
            self.assertIsNotNone(db.execute('SELECT 1 FROM climb_assembly_requests WHERE version_id=%s', (fact['version_id'],)).fetchone())
            proof = review.proof(db, {'idempotencyKey': body['requestId'], 'payloadSha256': prepared['payloadSha256'], 'authorizationId': authorization['id']})
            self.assertEqual(proof['approvingUserId'], ACTOR)
            self.assertEqual(proof['factCount'], 1)

    def test_correction_automatically_registers_work_without_approval(self):
        source, fact = self.ready_fact()
        body = {'requestId': uid(), 'runId': str(fact['version_id']), 'decisions': [{
            'subjectKey': fact['subject_key'], 'field': fact['field'], 'factSha256': fact['fact_sha256'],
            'evidenceSha256': fact['evidence_sha256'], 'decision': 'corrected', 'value': '7A+', 'note': 'Check the grade.'}]}
        with connect() as db:
            result = review.prepare(db, ACTOR, str(source['id']), body)
            self.assertIsNone(result['payload'])
            review.commit(db, ACTOR, str(source['id']), body['requestId'], None)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM units WHERE version_id=%s AND kind='correct'", (fact['version_id'],)).fetchone()['n'], 1)
            self.assertIsNone(db.execute('SELECT 1 FROM deliveries WHERE version_id=%s', (fact['version_id'],)).fetchone())

    def test_concurrent_duplicate_intake_creates_one_source_and_workflow(self):
        identity = 'web:' + uid()
        def accept(_):
            with connect() as db:
                return str(intake.accept(db, ACTOR, identity, 'web', 'Duplicate', url='https://example.org/')['id'])
        with ThreadPoolExecutor(max_workers=5) as executor:
            ids = list(executor.map(accept, range(5)))
        self.assertEqual(len(set(ids)), 1)
        with connect() as db:
            rows = db.execute('''SELECT u.kind,u.workflow_id FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s''', (ids[0],)).fetchall()
            self.assertEqual({row['kind'] for row in rows}, {'capture', 'categorize_source'})
            self.assertEqual(len(rows), 2)
            capture = next(row for row in rows if row['kind'] == 'capture')
            self.assertTrue(db.execute('SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s', (capture['workflow_id'],)).fetchone())
            self.assertIsNone(next(row for row in rows if row['kind'] == 'categorize_source')['workflow_id'])

    def test_rollback_does_not_leave_scheduled_work(self):
        identity = 'web:' + uid()
        with self.assertRaisesRegex(RuntimeError, 'simulated'):
            with connect() as db:
                intake.accept(db, ACTOR, identity, 'web', 'Rolled back', url='https://example.org/')
                raise RuntimeError('simulated')
        with connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM sources WHERE identity=%s', (identity,)).fetchone())

    def test_pdf_selection_is_durable_and_download_is_only_registered_once(self):
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE source_id=%s', (source['id'],)).fetchone()
            workflows.pdf_link(db, source['id'], version['id'], 'https://example.org/guide.pdf', 'Guide', source['url'])
            link = db.execute('SELECT * FROM discovered_pdfs WHERE source_id=%s', (source['id'],)).fetchone()
            self.assertIsNone(link['child_id'])
            intake.choose_pdf(db, ACTOR, link['id'], 'ignore')
            workflows.pdf_link(db, source['id'], version['id'], link['url'], 'Guide again', source['url'])
            self.assertEqual(db.execute('SELECT decision FROM discovered_pdfs WHERE id=%s', (link['id'],)).fetchone()['decision'], 'ignore')
            first = intake.choose_pdf(db, ACTOR, link['id'], 'ingest')
            second = intake.choose_pdf(db, ACTOR, link['id'], 'ingest')
            self.assertEqual(first['child_id'], second['child_id'])
            child = db.execute('SELECT * FROM sources WHERE id=%s', (first['child_id'],)).fetchone()
            self.assertIsNone(child['monitor_minutes'])
            self.assertEqual(db.execute('''SELECT count(*) AS n FROM units u JOIN versions v ON v.id=u.version_id
                WHERE v.source_id=%s AND u.kind='download' ''', (child['id'],)).fetchone()['n'], 1)

    def test_captured_content_precedes_extraction_and_receipt_replay_is_safe(self):
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE source_id=%s', (source['id'],)).fetchone()
            unit = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'", (version['id'],)).fetchone()
        data = b'<h1>Moedinhas 7A+</h1><a href="guide.pdf">Guide</a>'
        with patch('rockingest_engine.capture.fetch', return_value={'url': source['url'], 'data': data, 'media': 'text/html'}):
            workflows.attempt_unit(str(unit['id']), 0)
        with patch('rockingest_engine.capture.fetch', side_effect=AssertionError('repeated fetch')):
            workflows.attempt_unit(str(unit['id']), 0)
        with connect() as db:
            captured = db.execute('SELECT * FROM pages WHERE version_id=%s', (version['id'],)).fetchall()
            self.assertEqual(len(captured), 1)
            self.assertIn('Moedinhas', captured[0]['text'])
            workspace = views.workspace(db, str(source['id']))
            self.assertTrue(workspace['processing'])
            self.assertEqual(workspace['subjects'], [])
            self.assertIn('Moedinhas', workspace['pages'][0]['text'])
            self.assertEqual(db.execute('SELECT decision FROM discovered_pdfs WHERE source_id=%s', (source['id'],)).fetchone()['decision'], 'pending')

    def test_failure_has_durable_retry_and_does_not_block_other_source(self):
        source, other = self.source(), self.source()
        with connect() as db:
            unit = db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='capture'", (source['id'],)).fetchone()
        with patch('rockingest_engine.capture.fetch', side_effect=capture.CaptureError('website_rate_limited', 120)):
            workflows.attempt_unit(str(unit['id']), 0)
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE id=%s', (unit['id'],)).fetchone()
            self.assertIsNone(unit['receipt'])
            self.assertEqual(unit['error_code'], 'website_rate_limited')
            self.assertEqual(db.execute('SELECT status FROM dbos.workflow_status WHERE workflow_uuid=%s', (unit['workflow_id'],)).fetchone()['status'], 'DELAYED')
            self.assertEqual(db.execute('''SELECT w.status FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid
                JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s''', (other['id'],)).fetchone()['status'], 'ENQUEUED')

    def test_due_retries_share_one_source_slot(self):
        source = self.source()
        with connect() as db:
            first = db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='capture'", (source['id'],)).fetchone()
            second_id = add_unit(db, first['version_id'], 'capture', '/second', {'url': 'https://example.org/second'})
        with patch('rockingest_engine.capture.fetch', side_effect=capture.CaptureError('website_rate_limited', 120)):
            workflows.attempt_unit(str(first['id']), 0)
            workflows.attempt_unit(second_id, 0)
        for identifier in (str(first['id']), second_id):
            with connect() as db:
                row = db.execute('SELECT workflow_id FROM units WHERE id=%s', (identifier,)).fetchone()
                self.assertEqual(db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s', (row['workflow_id'],)).fetchone()['queue_name'], 'control')
            workflows.retry_once(identifier, 1)
        with connect() as db:
            self.assertEqual(db.execute('''SELECT count(*) AS n FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.version_id=%s AND w.queue_name='capture' AND w.status IN ('ENQUEUED','PENDING')''', (first['version_id'],)).fetchone()['n'], 1)

    def test_a_region_read_from_a_book_is_stated_above_its_areas_and_delivered(self):
        from rockingest_engine import book_reading, fact_revisions as revisions
        source, fact = self.ready_fact()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            area = uid()
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                VALUES(%s,%s,'area','Hillside','',NULL,%s,%s)""", (area, version['id'], Jsonb(['area:hillside']), Jsonb(fact['citation'])))
            revisions.bind_subject(db, str(source['id']), {'key': area})
            db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
                VALUES(%s,%s,%s,%s,%s,'area','Hillside','spatial_observation',%s,%s,%s,%s,false,true,'fixture')""",
                       (uid(), version['id'], fact['page_id'], fact['unit_id'], area, Jsonb({'normalized': {'geometry': {'type': 'Point', 'coordinates': [-9.4, 38.8]}}}),
                        Jsonb(fact['citation']), 'a' * 64, fact['evidence_sha256']))
            book_reading.arrange_region(db, version, {'name': 'Some Range', 'kind': 'mountain_range'})
            region = db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='region'", (version['id'],)).fetchone()
            self.assertEqual(region['name'], 'Some Range')
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s', (area,)).fetchone()['parent_key'], region['key'])
            fields = {row['field']: row for row in db.execute('SELECT * FROM facts WHERE subject_key=%s', (region['key'],)).fetchall()}
            self.assertEqual(fields['name']['value'], 'Some Range')
            self.assertEqual(fields['spatial_observation']['value']['normalized']['geometry']['coordinates'], [-9.4, 38.8])
            self.assertEqual(fields['spatial_observation']['value']['extent']['type'], 'Polygon')
            relation = db.execute("SELECT * FROM facts WHERE subject_key=%s AND field='subject_relation'", (area,)).fetchone()
            self.assertEqual(relation['value']['targetSourceSubjectId'], str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (region['key'],)).fetchone()['source_subject_id']))
            live = lambda: db.execute("""SELECT DISTINCT e.* FROM entities e JOIN facts f ON f.subject_key=e.key
                WHERE e.version_id=%s AND e.kind='region' AND f.field='name' AND NOT f.removed""", (version['id'],)).fetchall()
            book_reading.arrange_region(db, version, {'name': 'some range', 'kind': 'mountain_range'})
            self.assertEqual([row['key'] for row in live()], [region['key']], 'the same region read again stays')
            # A later reading naming another region states it and withdraws the old one (#97).
            book_reading.arrange_region(db, version, {'name': 'Another Range', 'kind': 'coast'})
            current = live()
            self.assertEqual([row['name'] for row in current], ['Another Range'])
            region = current[0]
            self.assertEqual(db.execute('SELECT parent_key FROM entities WHERE key=%s', (area,)).fetchone()['parent_key'], region['key'])
            fields = {row['field']: row for row in db.execute('SELECT * FROM facts WHERE subject_key=%s AND NOT removed', (region['key'],)).fetchall()}
            relation = db.execute("SELECT * FROM facts WHERE subject_key=%s AND field='subject_relation' AND NOT removed", (area,)).fetchone()
            self.assertEqual(relation['value']['targetSourceSubjectId'], str(db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (region['key'],)).fetchone()['source_subject_id']))
            from rockingest_engine.place_positions import deliver
            rows = db.execute('''SELECT * FROM facts WHERE id=ANY(%s::uuid[])''', ([fields['name']['id'], fields['spatial_observation']['id'], relation['id']],)).fetchall()
            self.assertTrue(deliver(db, version, rows, 'fixture'), 'the delivery contract accepts a region')
            db.rollback()

    def test_review_has_addressable_rows_and_exact_website_groups(self):
        source, fact = self.ready_fact()
        with connect() as db:
            workspace = views.workspace(db, str(source['id']))
        self.assertEqual(workspace['subjects'][0]['rowNumber'], 1)
        self.assertEqual(workspace['columns'], [{'letter': 'a', 'field': '$subject'}, {'letter': 'b', 'field': 'name'}, {'letter': 'c', 'field': 'grade'}])
        self.assertEqual(workspace['subjects'][0]['groupKey'], str(fact['page_id']))
        self.assertEqual(workspace['reviewGroups'][0]['pageIds'], [str(fact['page_id'])])
        self.assertEqual(workspace['subjects'][0]['facts'][0]['sourceLocations'][0]['pageId'], str(fact['page_id']))
        self.assertEqual(views.column_letter(26), 'aa')

    def test_progress_counts_pages_not_attempts_and_waits_for_all_page_components(self):
        source, fact = self.ready_fact()
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            db.execute('UPDATE versions SET capture_closed=true WHERE id=%s', (version['id'],))
            version['capture_closed'] = True
            for index in range(205):
                identifier = add_unit(db, version['id'], 'correct', uid(),
                                      {'pageId': str(fact['page_id']), 'recipe': semantics.RECIPE})
                db.execute("UPDATE units SET receipt=%s WHERE id=%s", (Jsonb({'corrected': True}), identifier))
            progress = views.source_row(db, source, version)['progress']
            self.assertNotIn('pagesWithReady', progress['facts'], 'old strict clients keep the old projection')
            self.assertEqual(progress['capture']['pages'], 1)
            self.assertEqual(progress['extraction'], {'completed': 1, 'total': 1})
            self.assertEqual(progress['verification'], {'completed': 1, 'total': 1})
            pending = add_unit(db, version['id'], 'extract', uid(),
                               {'pageId': str(fact['page_id']), 'recipe': semantics.RECIPE, 'evidenceScope': 'photo'})
            progress = views.source_row(db, source, version)['progress']
            self.assertEqual(progress['extraction'], {'completed': 0, 'total': 1})
            self.assertEqual(progress['verification'], {'completed': 0, 'total': 1})
            progress = views.source_row(db, source, version, review_page_progress=True)['progress']
            self.assertEqual(progress['facts']['pagesWithReady'], 1, 'partial work does not hide existing reviewable facts')
            db.execute("UPDATE units SET receipt=%s WHERE id=%s", (Jsonb({'replacedByPhotoRecipe': 'new'}), pending))
            component = add_unit(db, version['id'], 'asset', uid(), {'componentOnly': True})
            component_page = uid()
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,container_page_id)
                SELECT %s,version_id,%s,2,'Image component','',blob,sha256,id FROM pages WHERE id=%s''', (component_page, component, fact['page_id']))
            db.execute('UPDATE facts SET page_id=%s WHERE id=%s', (component_page, fact['id']))
            progress = views.source_row(db, source, version, review_page_progress=True)['progress']
            self.assertEqual(progress['capture']['pages'], 1, 'an image component is not a second website page')
            self.assertEqual(progress['verification'], {'completed': 1, 'total': 1})
            self.assertEqual(progress['facts']['pagesWithReady'], 1, 'facts on a component belong to its review page')
            self.assertEqual(views.source_row(db, source, {**version, 'sha256': None},
                review_page_progress=True)['progress']['facts']['pagesWithReady'], 0)
            decide = lambda note, at: db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note,created_at)
                SELECT %s,%s,id,%s,'approved',fact_sha256,evidence_sha256,value,%s,%s::timestamptz FROM facts WHERE id=%s''', (uid(), uid(), uid(), note, at, fact['id']))
            db.execute('UPDATE facts SET superseded=true WHERE version_id=%s AND id<>%s', (version['id'], fact['id']))
            human = lambda: views.source_row(db, source, version, reviewed_pages=True, human_review=True)['progress']['facts']
            self.assertEqual((human()['pagesReviewable'], human()['pagesReviewed'], human()['pagesAutomatic']), (1, 0, 0), 'still to review')
            decide('Automatic: clean fact from a reliable source', '2030-01-01')
            facts = human()
            self.assertEqual((facts['pagesReviewable'], facts['pagesReviewed'], facts['pagesAutomatic'], facts['reviewedByPerson']), (0, 0, 1, 0),
                             'an automatic approval is nobody having reviewed the page')
            self.assertEqual(views.source_row(db, source, version, reviewed_pages=True)['progress']['facts']['pagesReviewed'], 1, 'old clients keep the old projection')
            self.assertNotIn('pagesAutomatic', views.source_row(db, source, version, reviewed_pages=True)['progress']['facts'], 'old strict clients keep the old projection')
            decide('', '2030-01-02')
            facts = human()
            self.assertEqual((facts['pagesReviewable'], facts['pagesReviewed'], facts['pagesAutomatic'], facts['reviewedByPerson']), (1, 1, 0, 1))
            db.execute('UPDATE facts SET ready=false WHERE version_id=%s', (version['id'],))
            self.assertEqual(views.source_row(db, source, version, review_page_progress=True)['progress']['facts']['pagesWithReady'], 0)
            db.execute('UPDATE facts SET ready=true WHERE version_id=%s', (version['id'],))
            for row in db.execute('SELECT * FROM facts WHERE version_id=%s', (version['id'],)).fetchall():
                db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                    VALUES(%s,%s,%s,%s,'rejected',%s,%s,%s)''',
                    (uid(), uid(), row['id'], ACTOR, row['fact_sha256'], row['evidence_sha256'], Jsonb(row['value'])))
            self.assertEqual(views.source_row(db, source, version, review_page_progress=True)['progress']['facts']['pagesWithReady'], 0)

    def test_geometry_backfill_is_durable_and_preserves_fact_authority(self):
        from rockingest_engine import locations
        source, fact = self.ready_fact()
        layer = {'text': 'Moedinhas 7A+', 'spans': [{'start': 0, 'end': 13,
            'box': {'x': .2, 'y': .4, 'width': .3, 'height': .02}, 'rotation': 0, 'textHeight': 14}]}
        geometry = locations.geometry([layer], 'a'*64)
        with connect() as db:
            # A page captured before text geometry existed. Constructed web evidence
            # (web_evidence) is written together with its geometry and never lacks it,
            # so the fixture's rendered page is turned back into such a legacy capture.
            db.execute('UPDATE pages SET image_blob=%s,width=1000,height=1000,geometry=NULL,web_evidence=NULL WHERE id=%s', ('a'*64, fact['page_id']))
        workflows.maintain_once()
        workflows.maintain_once()
        with connect() as db:
            units = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='locate'", (fact['version_id'],)).fetchall()
            self.assertEqual(len(units), 1)
            self.assertIsNotNone(units[0]['workflow_id'])
            self.assertEqual(views.workspace(db, source['id'])['subjects'][0]['facts'][0]['sourceLocations'][0]['boxes'], [])
        with patch('rockingest_engine.locations.backfill', return_value=geometry):
            workflows.attempt_unit(str(units[0]['id']), 0)
            workflows.attempt_unit(str(units[0]['id']), 0)
        with connect() as db:
            updated = db.execute('SELECT * FROM facts WHERE id=%s', (fact['id'],)).fetchone()
            self.assertEqual(updated, fact)
            workspace = views.workspace(db, source['id'])
            self.assertTrue(workspace['subjects'][0]['facts'][0]['sourceLocations'][0]['boxes'])
            self.assertLess(workspace['subjects'][0]['facts'][0]['sourceLocations'][0]['boxes'][0]['y'], layer['spans'][0]['box']['y'])
            self.assertEqual(workspace['pages'][0]['presentation']['textHeight'], 14)


if __name__ == '__main__':
    unittest.main()


class ExtendedCaptureTests(unittest.TestCase):
    def test_blank_page_and_docx_zip_preserve_evidence(self):
        import io, zipfile
        from PIL import Image
        output = io.BytesIO(); Image.new('RGB', (300, 400), 'white').save(output, format='PDF')
        sha = blobs.put(output.getvalue())
        page = capture.render_page(sha, 'application/pdf', 1)
        self.assertTrue(page['blank']); self.assertFalse(page['needs_transcription'])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>Moedinhas 7A+</w:t></w:r></w:p></w:document>')
        document = blobs.put(output.getvalue())
        self.assertEqual(capture.file_info(document, capture.DOCX)['pages'], 1)
        self.assertIn('Moedinhas', capture.render_page(document, capture.DOCX, 1)['text'])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('../guide.docx', blobs.read(document))
        members = capture.file_info(blobs.put(output.getvalue()), 'application/zip')['members']
        self.assertEqual(members[0]['blob'], document)
        bundle = blobs.bundle(b'{"source":"fixture"}', [document])
        self.assertEqual(bundle, blobs.bundle(b'{"source":"fixture"}', [document]))
        with zipfile.ZipFile(blobs.path(bundle)) as archive:
            self.assertEqual(archive.read('sha256/' + document), blobs.read(document))

    def test_image_redirect_to_pdf_is_still_a_choice(self):
        def respond(request):
            return httpx.Response(200, headers={'content-type': 'application/pdf'}, stream=NoBody())
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(capture.fetch('https://example.org/image', image_only=True, client=client, validate=lambda x: x), {'pdf': 'https://example.org/image'})


class ExtendedPersistenceTests(PersistenceTests):
    def test_matching_quotes_do_not_bypass_semantic_rejection(self):
        source, fact = self.ready_fact()
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            candidate = blobs.put(__import__('json').dumps(interpretation()).encode())
            identifier = add_unit(db, fact['version_id'], 'verify', 'meaning-rejection',
                {'pageId': str(page['id']), 'recipe': semantics.RECIPE, 'candidateBlob': candidate,
                 'text': page['text'], 'context': [], 'targetIds': [str(fact['id'])]})
            before = db.execute('SELECT count(*) AS n FROM facts WHERE version_id=%s', (fact['version_id'],)).fetchone()['n']
        with patch('rockingest_engine.semantics.review', return_value={'output': {
            'accepted': False, 'issues': ['The climb has lost its physical boulder parent.']}, 'provider': {'fixture': True}}):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE version_id=%s', (fact['version_id'],)).fetchone()['n'], before)
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s', (fact['id'],)).fetchone()['superseded'])
            repair = db.execute("SELECT * FROM units WHERE input_key=%s AND kind='correct'", ('repair:' + identifier,)).fetchone()
            self.assertEqual(repair['input']['issues'], ['The climb has lost its physical boulder parent.'])
            self.assertEqual(repair['input']['candidateBlob'], candidate)
            self.assertEqual(repair['input']['context'], [])

    def test_same_correction_retains_a_reviewable_replacement(self):
        source, fact = self.ready_fact()
        with connect() as db:
            feedback = uid()
            db.execute('INSERT INTO feedback(id,version_id,actor_id,prompt,targets) VALUES(%s,%s,%s,%s,%s)',
                       (feedback, fact['version_id'], ACTOR, 'Check grade', Jsonb([str(fact['id'])])))
            identifier = add_unit(db, fact['version_id'], 'correct', feedback, {'pageId': str(fact['page_id']), 'feedbackId': feedback, 'targetIds': [str(fact['id'])]})
        with patch('rockingest_engine.semantics.request', return_value={'output': interpretation(), 'provider': {'fixture': True}}):
            workflows.attempt_unit(identifier, 0)
        finish_review(fact['version_id'])
        with connect() as db:
            rows = db.execute("SELECT id FROM facts WHERE version_id=%s AND NOT superseded AND field='grade'", (fact['version_id'],)).fetchall()
            self.assertEqual(len(rows), 1); self.assertNotEqual(rows[0]['id'], fact['id'])
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s', (rows[0]['id'],)).fetchone())

    def test_unchanged_monitor_cycles_keep_increasing_numbers(self):
        from dbos import SetWorkflowID
        source, fact = self.ready_fact()
        for number in (2, 3):
            workflow_id = 'monitor-test:' + uid()
            with connect() as db:
                db.execute('UPDATE sources SET monitor_minutes=5,monitor_workflow_id=%s WHERE id=%s', (workflow_id, source['id']))
            with SetWorkflowID(workflow_id):
                workflows.monitor_workflow(str(source['id']), number)
            with connect() as db:
                unit = db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND v.number=%s AND u.kind='capture'", (source['id'], number)).fetchone()
            with patch('rockingest_engine.capture.fetch', return_value={'url': source['url'], 'data': b'<p>Moedinhas 7A+</p>', 'media': 'text/html'}):
                workflows.attempt_unit(str(unit['id']), 0)
            with connect() as db:
                rendered=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='render_web'",(unit['version_id'],)).fetchone()
            workflows.attempt_unit(str(rendered['id']),0)
            with connect() as db:
                seal=db.execute("SELECT id FROM units WHERE version_id=%s AND kind='seal_source'",(unit['version_id'],)).fetchone()
            workflows.attempt_unit(str(seal['id']),0)
        with connect() as db:
            rows = db.execute('SELECT number,current FROM versions WHERE source_id=%s ORDER BY number', (source['id'],)).fetchall()
            self.assertEqual([row['number'] for row in rows], [1, 2, 3]); self.assertTrue(rows[0]['current'])

    def saved_settings(self, settings):
        return save_settings(self, settings)

    def test_provider_output_survives_recovery_without_another_call(self):
        from rockingest_engine import provider
        source, fact = self.ready_fact()
        connection = {'id': uid(), 'enabled': True, 'provider': 'openai', 'access_type': 'api', 'credential_file': '/private/test', 'endpoint': None}
        choice = {'provider': 'openai', 'accessType': 'api', 'model': 'configured-model', 'reasoningSettings': {}}
        settings = {'revision': 20, 'configuration': {'connections': [connection], 'routing': {'preferredAccountId': None, 'tasks': {'topo_extraction': {'primary': choice, 'fallbacks': []}}}}}
        self.saved_settings(settings)
        with patch('rockingest_engine.provider.native_api', return_value=('{"facts":[]}', {'input_tokens': 42})) as call:
            identifier = uid()
            result = provider.invoke('topo_extraction', 'prompt', semantics.SCHEMA, identifier, 0, settings)
            replay = provider.invoke('topo_extraction', 'prompt', semantics.SCHEMA, identifier, 0, settings)
            self.assertEqual(result, replay); self.assertEqual(call.call_count, 1)

    def test_provider_binds_multiple_saved_images_and_preserves_their_media_types(self):
        import io
        from PIL import Image
        from rockingest_engine import provider
        from climbing_ingest_worker.agent_runtime import validated_images
        source, fact = self.ready_fact()
        connection = {'id': uid(), 'enabled': True, 'provider': 'openai', 'access_type': 'api', 'credential_file': '/private/test', 'endpoint': None}
        choice = {'provider': 'openai', 'accessType': 'api', 'model': 'configured-model', 'reasoningSettings': {}}
        settings = {'revision': 20, 'configuration': {'connections': [connection], 'routing': {
            'preferredAccountId': None, 'tasks': {'topo_extraction': {'primary': choice, 'fallbacks': []}}}}}
        self.saved_settings(settings)
        images=[]
        for format,color in [('JPEG','red'),('PNG','blue')]:
            out=io.BytesIO();Image.new('RGB',(30,50),color).save(out,format=format);images.append(blobs.put(out.getvalue()))
        def native(connection,model,request):
            checked=validated_images(request)
            self.assertEqual([media for media,_ in checked],['image/jpeg','image/png'])
            self.assertEqual([hashlib.sha256(data).hexdigest() for _,data in checked],images)
            return '{"facts":[]}', {}
        with patch('rockingest_engine.provider.native_api',side_effect=native) as call:
            identifier=uid()
            result=provider.invoke('topo_extraction','prompt',semantics.SCHEMA,identifier,0,settings,image_blobs=images)
            self.assertEqual(provider.invoke('topo_extraction','prompt',semantics.SCHEMA,identifier,0,settings,image_blobs=images),result)
            self.assertEqual(call.call_count,1)
            with self.assertRaisesRegex(RuntimeError,'provider_input_changed'):
                provider.invoke('topo_extraction','prompt',semantics.SCHEMA,identifier,0,settings,image_blobs=list(reversed(images)))

    def test_delivery_copies_evidence_then_sends_exact_seal(self):
        from pathlib import Path
        source, fact = self.ready_fact()
        body = {'requestId': uid(), 'runId': str(fact['version_id']), 'decisions': [{'subjectKey': fact['subject_key'], 'field': fact['field'],
            'factSha256': fact['fact_sha256'], 'evidenceSha256': fact['evidence_sha256'], 'decision': 'approved', 'note': ''}]}
        with connect() as db:
            prepared = review.prepare(db, ACTOR, str(source['id']), body)
            authorization = {'schemaVersion': 1, 'contract': 'platform.approved-delivery.v1', 'id': uid(), 'payloadSha256': prepared['payloadSha256'],
                'idempotencyKey': body['requestId'], 'approvingUserId': ACTOR, 'destination': 'rockdb', 'applicationKey': 'climbing-ingest'}
            review.commit(db, ACTOR, str(source['id']), body['requestId'], authorization)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
        received = bytearray(); sent = []
        token_path = blobs.root() / 'delivery-test-token'; token_path.write_text('isolated-test')
        receipt = {'contract': 'topomare.rockdb.source-copy.v1', 'sourceDocumentId': str(version['id']), 'sha256': version['sha256'],
                   'sizeBytes': blobs.path(version['original_blob']).stat().st_size, 'objectKey': 'source-copies/objects/' + version['sha256'],
                   'verifiedAt': '2026-10-13T00:00:00Z'}
        receipt['receiptSha256'] = digest(receipt)
        def handle(request):
            import json, hashlib
            self.assertEqual(request.headers['authorization'], 'Bearer isolated-test')
            if request.url.path.endswith('/approved-deliveries'):
                value = json.loads(request.content); self.assertEqual(value['payload'], prepared['payload']); self.assertEqual(value['authorizationId'], authorization['id'])
                sent.append(value)
                return httpx.Response(200, json={'id': uid(), 'payloadSha256': prepared['payloadSha256'], 'idempotencyKey': body['requestId']})
            if '/chunks/' in request.url.path:
                self.assertEqual(hashlib.sha256(request.content).hexdigest(), request.headers['x-chunk-sha256']); received.extend(request.content)
            if request.url.path.endswith('/complete'):
                return httpx.Response(200, json=receipt)
            return httpx.Response(200, json={'offset': len(received), 'complete': False, 'receipt': None})
        real_client = httpx.Client
        def mocked_client(**kwargs): return real_client(transport=httpx.MockTransport(handle), **kwargs)
        try:
            with patch.dict(os.environ, {'ROCKDB_SOURCE_COPY_ORIGIN': 'https://media.example', 'ROCKDB_SOURCE_COPY_TOKEN_FILE': str(token_path),
                'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'https://catalog.example', 'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE': str(token_path)}), patch('rockingest_engine.delivery.httpx.Client', mocked_client):
                delivery.deliver_once(body['requestId'], 0)
                self.assertEqual(sent, [])
                delivery.deliver_once(body['requestId'], 1)
                delivery.deliver_once(body['requestId'], 2)
                self.assertEqual(len(sent), 1)
            self.assertEqual(bytes(received), blobs.read(version['original_blob']))
        finally:
            token_path.unlink()

    def test_version_comparison_keeps_real_approval_and_requires_removal_review(self):
        from rockingest_engine.versions import reconcile
        source, fact = self.ready_fact()
        approval_id = uid()
        with connect() as db:
            db.execute('INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                (approval_id, uid(), fact['id'], ACTOR, 'approved', fact['fact_sha256'], fact['evidence_sha256'], Jsonb(fact['value'])))
            db.execute('UPDATE versions SET current=false WHERE source_id=%s', (source['id'],))
            version_id = uid(); db.execute('INSERT INTO versions(id,source_id,number,sha256,capture_closed,complete_at) VALUES(%s,%s,2,%s,true,now())', (version_id, source['id'], 'b'*64))
            identifier = add_unit(db, version_id, 'extract', 'same', {})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (identifier,))
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            page['version_id'] = version_id
            candidate = next(f for f in semantics.compile_graph(interpretation(), page, identifier)['facts'] if f['field']=='grade')
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,ready)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)''', (candidate['id'], version_id, fact['page_id'], identifier,
                candidate['subject_key'], 'problem', 'Moedinhas', 'grade', Jsonb('7A+'), Jsonb(candidate['citation']), candidate['fact_sha256'], candidate['evidence_sha256']))
            reconcile(db, db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone())
            inherited = db.execute('SELECT * FROM facts WHERE version_id=%s', (version_id,)).fetchone()
            self.assertEqual(str(inherited['inherited_decision_id']), approval_id)
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s', (inherited['id'],)).fetchone())
            db.execute('UPDATE versions SET current=false WHERE source_id=%s', (source['id'],))
            removed_version = uid(); db.execute('INSERT INTO versions(id,source_id,number,sha256,capture_closed,complete_at) VALUES(%s,%s,3,%s,true,now())', (removed_version, source['id'], 'c'*64))
            reconcile(db, db.execute('SELECT * FROM versions WHERE id=%s', (removed_version,)).fetchone())
            removed = db.execute('SELECT * FROM facts WHERE version_id=%s', (removed_version,)).fetchone()
            self.assertTrue(removed['removed']); self.assertIsNone(removed['inherited_decision_id'])
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE fact_id=%s', (removed['id'],)).fetchone())

    def test_version_comparison_exposes_removal_of_one_value_in_a_multivalue_field(self):
        from rockingest_engine.versions import reconcile
        source, fact = self.ready_fact()
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (fact['page_id'],)).fetchone()
            def insert_values(version_id, values):
                identifier = add_unit(db, version_id, 'extract', uid(), {})
                raw = interpretation()
                raw['entities'][0]['facts'] = [dict(field='description', sourceField='', value=value,
                    pageNumber=1, quote=page['text'], uncertain=False, note='') for value in values]
                graph = semantics.compile_graph(raw, {**page, 'version_id': version_id}, identifier)
                rows = [row for row in graph['facts'] if row['field']=='description']
                for row in rows:
                    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                        field,value,citation,fact_sha256,evidence_sha256,ready) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)''',
                        (row['id'],version_id,page['id'],identifier,row['subject_key'],row['subject_kind'],row['subject_name'],
                         row['field'],Jsonb(row['value']),Jsonb(row['citation']),row['fact_sha256'],row['evidence_sha256']))
                return rows
            previous = insert_values(fact['version_id'], ['Moedinhas','7A+'])
            for row in previous:
                db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                    VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                    (uid(),uid(),row['id'],ACTOR,row['fact_sha256'],row['evidence_sha256'],Jsonb(row['value'])))
            db.execute('UPDATE versions SET current=false,complete_at=now() WHERE id=%s', (fact['version_id'],))
            next_id = uid()
            db.execute('''INSERT INTO versions(id,source_id,number,sha256,capture_closed,complete_at)
                VALUES(%s,%s,2,%s,true,now())''',(next_id,source['id'],'c'*64))
            insert_values(next_id, ['Moedinhas'])
            reconcile(db, db.execute('SELECT * FROM versions WHERE id=%s',(next_id,)).fetchone())
            removed = db.execute('SELECT * FROM facts WHERE version_id=%s AND removed',(next_id,)).fetchall()
            self.assertEqual([row['value'] for row in removed], ['7A+'])
            self.assertIsNone(removed[0]['inherited_decision_id'])
