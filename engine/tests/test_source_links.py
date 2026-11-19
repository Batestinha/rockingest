import copy
import html
import json
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, interpretation as engine, interpretation_evidence as evidence
from rockingest_engine import knowledge as k, source_links as links, web_inventory
from rockingest_engine.db import canonical, connect, uid
import test_interpretation_v2 as fixtures


class SourceLinkTests(unittest.TestCase):
    def test_standalone_button_and_inline_links_reach_native_input_without_fetching(self):
        source = b'''<main><h1>Area</h1><h2>Explore Google Earth</h2>
        <a href="https://earth.google.com/earth/d/project"><span>Click here</span></a>
        <p>Parking: <a href="/map?lat=38.7&amp;lon=-9.4">map</a>.</p></main>'''
        before = bytes(source)
        with patch('rockingest_engine.capture.fetch', side_effect=AssertionError('No network')):
            content = web_inventory.inventory(source, 'https://example.org/', original_sha='a'*64)
            anchors = [a for block in content['blocks'] for a in evidence.block_anchors(
                {**block, 'id': uid()}, uid())]
        packet = evidence.bundle('test', anchors, [], title='Area', path=[], role='source_article', language='en', order=1)
        visible = engine.prompt_packet(packet, False)
        targets = {link['url'] for a in visible['anchors'] for link in a.get('sourceLinks', [])}
        self.assertEqual(targets, {'https://earth.google.com/earth/d/project',
                                   'https://example.org/map?lat=38.7&lon=-9.4'})
        button = next(b for b in content['blocks'] if b['text'] == 'Click here')
        self.assertIn('href="https://earth.google.com/earth/d/project"', button['html'])
        self.assertEqual(source, before)

    def test_table_cells_geo_uris_and_document_base_are_retained(self):
        source = b'''<html><head><base href="https://maps.example.org/book/"></head><main>
        <p><a href="point/1">Approach map</a></p>
        <table><tr><th>Place</th><th>Map</th></tr><tr><td>Parking</td>
        <td><a href="geo:38.7,-9.4">Location</a></td></tr></table></main></html>'''
        content = web_inventory.inventory(source, 'https://example.org/', original_sha='a'*64)
        records = [link for block in content['blocks'] for link in block['sourceLinks']]
        self.assertEqual({x['url'] for x in records},
                         {'https://maps.example.org/book/point/1', 'geo:38.7,-9.4'})
        self.assertTrue(all(x['domPath'] for x in records))

    def test_capture_noise_removal_reproduces_the_locator_before_recovery(self):
        source = b'''<main><a role="navigation" href="/menu">Menu</a>
        <a href="https://earth.google.com/project"><span>Click here</span></a></main>'''
        content = web_inventory.inventory(source, 'https://example.org/', original_sha='a'*64)
        block = content['blocks'][0]
        soup, base = links.retained_dom(source, 'https://example.org/')
        node = soup.select_one(block['domPath'])
        self.assertEqual(links.links_for_node(node, base)[0]['url'], 'https://earth.google.com/project')
        self.assertNotIn('Menu', soup.get_text())

    def test_table_links_remain_bound_to_their_own_row(self):
        source = b'''<main><table><tr><td>North</td><td><a href="/north">Map</a></td></tr>
        <tr><td>South</td><td><a href="/south">Map</a></td></tr></table></main>'''
        blocks = web_inventory.inventory(source, 'https://example.org/', original_sha='a'*64)['blocks']
        anchors = [a for block in blocks for a in evidence.block_anchors({**block, 'id': uid()}, uid())]
        self.assertEqual([[link['url'] for link in a['sourceLinks']] for a in anchors],
                         [['https://example.org/north'], ['https://example.org/south']])
        # Legacy recovery uses the same row index in the retained source DOM.
        soup, base = links.retained_dom(source, 'https://example.org/')
        table = soup.select_one('table')
        recovered = links.links_for_node(table, base)
        anchors = evidence.block_anchors({'id': uid(), 'html': str(table), 'sourceUrl': base}, uid())
        self.assertEqual([[l['url'] for l in links.links_for_anchor(a, recovered)] for a in anchors],
                         [['https://example.org/north'], ['https://example.org/south']])

    def test_naked_text_does_not_inherit_a_sibling_link(self):
        source = b'<main><div>Introduction <a href="/map">Map</a> conclusion</div></main>'
        blocks = web_inventory.inventory(source, 'https://example.org/', original_sha='a'*64)['blocks']
        self.assertEqual([b['text'] for b in blocks], ['Introduction', 'Map', 'conclusion'])
        self.assertEqual([len(b['sourceLinks']) for b in blocks], [0, 1, 0])

    def test_structural_locator_resolves_exact_nodes_without_css_scanning(self):
        from climbing_web_capture.html_extract import dom_path
        for source in ('<main><div>First</div><div><a href="/map">Map</a></div></main>',
                       '<html><head></head><body><main><div>First</div><div><a href="/map">Map</a></div></main></body></html>'):
            soup = BeautifulSoup(source, 'html.parser'); locate = links.CapturedLocator(soup)
            nodes = [node for node in soup.find_all(True) if node.name != 'html']
            paths = [(dom_path(node), node) for node in nodes]
            with patch.object(soup, 'select', side_effect=AssertionError('No full-DOM scan')):
                for path, node in paths:
                    self.assertIs(locate(path), node)
                    self.assertIs(locate(path), node)
            with self.assertRaisesRegex(ValueError, 'locator_unresolved'):
                locate('main:nth-of-type(99)')
            with self.assertRaisesRegex(ValueError, 'locator_invalid'):
                locate('a[href]')

    def test_legacy_partial_parent_recovery_does_not_attach_sibling_links(self):
        source = b'<main><div>Intro <a href="/map"><span>Map</span></a> conclusion</div></main>'
        intro, link = uid(), uid()
        rows = [{'id': identifier, 'inventory_blob': 'inventory', 'blob': 'original',
                 'block': {'kind': 'text', 'text': text, 'domPath': path}}
                for identifier, text, path in (
                    (intro, 'Intro', 'main:nth-of-type(1) > div:nth-of-type(1)'),
                    (link, 'Map', 'main:nth-of-type(1) > div:nth-of-type(1) > a:nth-of-type(1) > span:nth-of-type(1)'))]
        db = Mock(); db.execute.return_value.fetchall.return_value = rows
        with patch.object(blobs, 'read', side_effect=lambda sha:
                          canonical({'url': 'https://example.org/'}) if sha == 'inventory' else source):
            result = links.block_links(db, uid(), [intro, link])
        self.assertEqual(result[intro], [])
        self.assertEqual([item['url'] for item in result[link]], ['https://example.org/map'])

    def test_new_binding_policy_removes_old_misattributed_link_metadata(self):
        block = uid()
        packet = {'anchors': [{'id': 'intro', 'kind': 'text', 'text': 'Introduction',
                              'sourceBlock': block, 'sourceLinks': [{'url': 'https://example.org/sibling'}]}],
                  'sourceLinkPolicy': 'captured-source-links-v1',
                  'sourceLinkEvidence': {block: [{'url': 'https://example.org/sibling'}]}}
        with patch.object(links, 'block_links', return_value={block: []}) as recover, \
             patch('rockingest_engine.original_signals.index', return_value=None):
            updated = links.enrich(Mock(), uid(), packet)
        recover.assert_called_once()
        self.assertNotIn('sourceLinks', updated['anchors'][0])
        self.assertEqual(updated['sourceLinkPolicy'], links.POLICY)
        self.assertIn('sourceLinks', packet['anchors'][0], 'Old immutable input remains unchanged')

    def test_immutable_link_cache_avoids_reparsing_without_sharing_mutable_results(self):
        block = uid(); row = {'id':block,'inventory_blob':'inventory-'+uid(),'blob':'original',
            'block':{'kind':'text','text':'Map','domPath':'main:nth-of-type(1) > a:nth-of-type(1)'}}
        db=Mock();db.execute.return_value.fetchall.return_value=[row]
        source=b'<main><a href="/map">Map</a><a href="/other">Other</a></main>'
        with patch.object(blobs,'read',side_effect=lambda sha:source if sha=='original' else
                          canonical({'url':'https://example.org/'})), \
             patch.object(links,'retained_dom',wraps=links.retained_dom) as parse:
            first=links.block_links(db,uid(),[block]);first[block][0]['url']='changed by caller'
            second=links.block_links(db,uid(),[block])
            self.assertEqual(second[block][0]['url'],'https://example.org/map')
            self.assertEqual(parse.call_count,1)
            row['block'].update(text='Other',domPath='main:nth-of-type(1) > a:nth-of-type(2)')
            third=links.block_links(db,uid(),[block])
            self.assertEqual(third[block][0]['url'],'https://example.org/other')
            self.assertEqual(parse.call_count,2,'Changed block content must miss the cache')

    def test_link_cache_eviction_is_bounded(self):
        first,second=uid(),uid()
        with patch.object(links,'CACHE_ENTRIES',1):
            links.remember_links(first,[{'url':'https://example.org/first'}])
            links.remember_links(second,[{'url':'https://example.org/second'}])
            self.assertIsNone(links.cached_links(first))
            self.assertEqual(links.cached_links(second),[{'url':'https://example.org/second'}])

    def test_executable_links_are_not_resources_and_malformed_source_urls_do_not_crash(self):
        soup = BeautifulSoup('<p><a href="javascript:bad()">Run</a><a href="https://[broken">Map</a></p>', 'html.parser')
        found = links.links_for_node(soup, 'https://example.org/')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['sourceHref'], 'https://[broken')
        self.assertEqual(found[0]['resolutionError'], 'malformed_source_url')

    def test_new_links_recheck_identity_and_coverage_without_repeating_printed_grade(self):
        packet, graph = fixtures.sample()
        graph['claims'].append({**graph['claims'][0], 'id': 'map', 'field': 'location',
                                'value': 'Source map'})
        before = k.dependencies(graph, packet)
        packet['anchors'][0]['sourceLinks'] = [{'text': 'Map', 'url': 'https://maps.example.org/point'}]
        after = k.dependencies(graph, packet)
        self.assertEqual(before['claim:grade3'], after['claim:grade3'])
        for target in ('entity:c', 'coverage:t1', 'claim:map'):
            self.assertNotEqual(before[target], after[target])

    def test_native_link_metadata_keeps_exact_destinations_without_long_dom_bookkeeping(self):
        packet, _ = fixtures.sample()
        packet['anchors'][0]['sourceLinks'] = [{'text':'Long label '*100, 'url':'https://maps.example.org/exact',
            'sourceHref':'/exact', 'domPath':'div > '*100+'a', 'sourceBlock':'internal'}]
        before = copy.deepcopy(packet)
        visible = engine.prompt_packet(packet, False)
        link = visible['anchors'][0]['sourceLinks'][0]
        self.assertEqual(link['url'], 'https://maps.example.org/exact')
        self.assertTrue(link['textTruncated'])
        self.assertNotIn('domPath', link)
        self.assertEqual(packet, before)

    def test_map_url_is_checked_against_captured_attributes_without_invented_metadata(self):
        packet, graph = fixtures.sample()
        url = 'https://earth.google.com/earth/d/original-project'
        packet['anchors'][0]['sourceLinks'] = [{'text': 'Map', 'url': url, 'sourceHref': url}]
        claim = graph['claims'][0]
        claim.update(field='location', value='Map', spatial={key: None for key in
            ('coordinateText','sourceCrs','sourceDatum','sourceAxisOrder','geometryText',
             'precisionText','uncertaintyText','extentText','relativeLocation')})
        claim['spatial'].update(basis='map_link',role='area_reference',coordinateText=url)
        self.assertNotIn('unsupported_location_metadata', {i['code'] for i in k.validate(graph,packet)})
        claim['spatial']['sourceDatum'] = 'Invented datum'
        self.assertIn('unsupported_location_metadata', {i['code'] for i in k.validate(graph,packet)})
        claim['spatial'].update(sourceDatum=None,coordinateText='https://earth.google.com/earth/d/other-project')
        self.assertIn('unsupported_location_metadata', {i['code'] for i in k.validate(graph,packet)})
        claim['spatial']['coordinateText'] = None
        self.assertIn('missing_map_link', {i['code'] for i in k.validate(graph,packet)})


class SourceLinkPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.InterpretationPersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.InterpretationPersistenceTests.tearDownClass.__func__)
    setUp = fixtures.InterpretationPersistenceTests.setUp
    tearDown = fixtures.InterpretationPersistenceTests.tearDown
    fixture = fixtures.InterpretationPersistenceTests.fixture
    execute = fixtures.InterpretationPersistenceTests.execute
    next_work = fixtures.InterpretationPersistenceTests.next_work
    accepted = fixtures.InterpretationPersistenceTests.accepted

    def web_fixture(self, complete=False, context_only=False, context_used=False):
        identifier, work, packet, graph = self.fixture(dependency_policy=True)
        block_id = uid(); page = packet['anchors'][0]['pageId']
        original_text = packet['anchors'][0]['text']
        text = original_text if context_only else original_text+' Map'
        source = (('<main><p>'+html.escape(original_text)+'</p><a href="https://maps.example.org/point"><span>Map</span></a></main>')
                  if context_only else '<main><p>'+html.escape(original_text)+
                  ' <a href="https://maps.example.org/point">Map</a></p></main>').encode()
        sha = blobs.put(source)
        packet['anchors'][0].update(text=text, sourceBlock=block_id,
            sourceSha256=sha, domPath='main:nth-of-type(1) > p:nth-of-type(1)')
        context_block = uid()
        if context_only:
            packet['anchors'].append({'id': 'context', 'kind': 'text', 'text': 'Map', 'pageId': page,
                'sourceSha256': sha, 'sourceBlock': context_block,
                'domPath': 'main:nth-of-type(1) > a:nth-of-type(1) > span:nth-of-type(1)'})
            if context_used:
                graph['entities'][0]['evidence'].append('context')
        packet_blob = blobs.put(canonical(packet))
        with connect() as db:
            root = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', (packet_blob, identifier))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',%s::jsonb) WHERE id=%s", (Jsonb(packet_blob), work))
            db.execute('UPDATE pages SET blob=%s,sha256=%s,text=%s,url=%s WHERE id=%s',
                       (sha, sha, text, 'https://example.org/', page))
        if complete:
            # This is a retained legacy result: the old input omitted hrefs.
            with patch.object(links, 'enrich', side_effect=lambda db, version, packet: packet):
                self.execute(work, graph)
                review = self.next_work(identifier)
                self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            db.execute("UPDATE versions SET web_recipe=%s,complete_at=CASE WHEN %s THEN now() ELSE NULL END WHERE id=%s",
                       (web_inventory.RECIPE, complete, root['version_id']))
            inventory = blobs.put(canonical({'url': 'https://example.org/'}))
            db.execute('''INSERT INTO captured_documents(id,version_id,language,inventory_blob,coverage,metadata)
                VALUES(%s,%s,'en',%s,'{}','{"canonicalUrl":"https://example.org/"}')''',
                       (page, root['version_id'], inventory))
            # Same defect as the saved Cabo button: href absent from projected
            # HTML, while its precise DOM locator still binds the original.
            block = {'id': block_id, 'kind': 'text', 'text': text,
                     'html': '<p>'+html.escape(text)+'</p>', 'sourceUrl': 'https://example.org/',
                     'domPath': 'main:nth-of-type(1) > p:nth-of-type(1)'}
            db.execute('INSERT INTO web_blocks(id,document_id,ordinal,block) VALUES(%s,%s,1,%s)',
                       (block_id, page, Jsonb(block)))
            if context_only:
                db.execute('INSERT INTO web_blocks(id,document_id,ordinal,block) VALUES(%s,%s,2,%s)',
                           (context_block, page, Jsonb({'kind':'text','text':'Map','html':'<p>Map</p>',
                            'sourceUrl':'https://example.org/', 'domPath':packet['anchors'][1]['domPath']})))
        return identifier, work, root['version_id'], packet, graph, source

    def test_completed_legacy_result_gets_new_native_review_without_authored_facts(self):
        identifier, work, version, packet, graph, source = self.web_fixture(complete=True)
        with connect() as db:
            self.assertTrue(links.pending(db, version))
            old_work = db.execute('SELECT input FROM units WHERE id=%s', (work,)).fetchone()['input']
            old_revision = db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['revision_id']
            values = db.execute('SELECT id,value,fact_sha256,evidence_sha256 FROM facts WHERE version_id=%s ORDER BY id', (version,)).fetchall()
            links.refresh(db, version); links.refresh(db, version)
            current = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(current['state'], 'verifying')
            self.assertEqual(current['revision_id'], old_revision)
            self.assertIsNone(current['completed_at'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (version,)).fetchone()['complete_at'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (work,)).fetchone()['input'], old_work)
            self.assertEqual(db.execute('SELECT id,value,fact_sha256,evidence_sha256 FROM facts WHERE version_id=%s ORDER BY id', (version,)).fetchall(), values)
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.source_links_checked'", (identifier,)).fetchone()['n'], 1)
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s', (version,)).fetchone()['n'], 0)
        review = self.next_work(identifier)
        self.assertEqual(review['kind'], 'review_interpretation')
        self.assertIn('coverage:t1', review['input']['targets'])
        self.assertNotIn('claim:grade3', review['input']['targets'])
        supplied = json.loads(blobs.read(review['input']['evidenceBlob']))
        self.assertEqual(supplied['anchors'][0]['sourceLinks'][0]['url'], 'https://maps.example.org/point')
        self.assertEqual(blobs.read(packet['anchors'][0]['sourceSha256']), source)

    def test_attempted_input_is_not_replaced_after_source_links_become_available(self):
        identifier, work, version, packet, _, _ = self.web_fixture()
        with connect() as db:
            before = db.execute('SELECT input FROM units WHERE id=%s', (work,)).fetchone()['input']
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,selection)
                VALUES(%s,%s,0,'topo_extraction',%s,'openai','gpt-6-luna',1,'{}',%s,'failed','{}')''',
                       (uid(), work, uid(), 'a'*64))
            engine.refresh_pending_handoffs(db, version)
            after = db.execute('SELECT input,receipt FROM units WHERE id=%s', (work,)).fetchone()
            self.assertEqual(after['input'], before)
            self.assertIsNone(after['receipt'])

    def test_resolved_source_metadata_is_cached_and_reapplied_after_context_retrieval(self):
        _, _, version, packet, _, _ = self.web_fixture()
        with connect() as db:
            first = links.enrich(db, version, packet)
            with patch.object(links, 'block_links', side_effect=AssertionError('No repeated source lookup')):
                self.assertEqual(links.enrich(db, version, first), first)
                # A fresh source paragraph may lack the derived link metadata.
                stripped = {**first, 'anchors': copy.deepcopy(packet['anchors'])}
                self.assertEqual(links.enrich(db, version, stripped), first)

    def test_unreferenced_context_links_do_not_reopen_completed_target_work(self):
        identifier, _, version, packet, _, _ = self.web_fixture(complete=True, context_only=True)
        with connect() as db:
            before = db.execute('SELECT evidence_blob,revision_id,completed_at FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            enriched = links.enrich(db, version, packet)
            self.assertTrue(next(a for a in enriched['anchors'] if a['id']=='context')['sourceLinks'])
            links.refresh(db, version)
            self.assertFalse(links.pending(db, version))
            after = db.execute('SELECT evidence_blob,revision_id,completed_at FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(before, after)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
        self.assertIsNone(self.next_work(identifier))

    def test_context_link_used_by_a_claim_identity_receives_native_requalification(self):
        identifier, _, version, _, _, _ = self.web_fixture(complete=True, context_only=True, context_used=True)
        with connect() as db:
            links.refresh(db, version)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'verifying')
        review = self.next_work(identifier)
        self.assertIn('entity:c', review['input']['targets'])
        self.assertIn('coverage:t1', review['input']['targets'])
        self.assertNotIn('claim:grade3', review['input']['targets'])
