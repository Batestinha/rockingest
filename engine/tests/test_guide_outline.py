"""The verified guide outline replaces container readings; isolated PostgreSQL only."""
import json
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assembly as assembly, climb_assessment as assessment, climb_work as work
from rockingest_engine import fact_revisions, guide_outline as outline
from rockingest_engine.db import connect, uid
from psycopg.types.json import Jsonb
from test_climb_delivery import ClimbDeliveryTests


def _data(legacy):
    return {'textPages': [{'pageNumber': 1}], 'imageDocuments': [], 'legacyPlaces': legacy,
            'mapInventory': {'results': []}}


def _node(id, kind, parent, name=None, maps='ABSENT'):
    return {'id': id, 'kind': kind, 'name': name or id.title(), 'aliases': [], 'parentId': parent,
            'evidence': [{'pageNumber': 1, 'quote': (name or id) + ' printed in the guide'}],
            'whereabouts': None,
            'guideMaps': {'status': maps, 'pageNumbers': [1] if maps == 'PRESENT' else [],
                          'reason': 'The guide prints no map of this place'}}


def _fixture_containers(f, node_ids=('region', 'area', 'sector')):
    """Assign the ancestry now supplied by the shared climb fixture too."""
    return [{'subjectId': f[kind], 'disposition': 'SAME_PLACE', 'nodeId': node,
             'reason': 'Synthetic fixture container'}
            for kind, node in zip(('region', 'area', 'sector'), node_ids)]


class ARuleFixNeverUndoesTheReview(unittest.TestCase):
    """Penoita, 2026-11-20: round 0 put the sectors under the region ("a SECTOR must be inside a AREA"); round 1 added an
    AREA "Zona de Escalada"; the review: that AREA is the region itself; round 3 removed it and failed the rule again. Each
    correction saw only one side. A round failing the rules now carries the review findings it was answering."""
    def commit(self, findings, errors):
        added = []

        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return {'id': 'v', 'source_id': 's'}
                return R()
        read = {'id': 'u3', 'version_id': 'v', 'kind': outline.READ, 'input': {
            'policy': outline.POLICY, 'round': 3, 'outlineInput': {'legacyPlaces': []}, 'inputSha256': 'sha',
            'previous': {'nodes': [], 'legacy': [], 'summary': ''}, 'findings': findings}}
        with patch.object(outline, 'add_unit', side_effect=lambda db, v, kind, key, data: added.append((kind, key, data))), \
                patch.object(outline, 'audit'), patch.object(outline, 'requirement'), \
                patch.object(outline, 'merge', return_value={'nodes': [], 'legacy': [], 'summary': ''}), \
                patch.object(outline, 'structural_errors', return_value=errors), \
                patch('rockingest_engine.climb_assembly.request'):
            outline.commit(Db(), read, {'changedNodes': [], 'removedNodeIds': [], 'changedLegacy': [], 'summary': '', 'provider': {}})
        return added

    def test_the_next_round_must_satisfy_the_rule_and_the_review_together(self):
        review = {'target': 'node:zona', 'problem': 'That AREA is the region itself.', 'correction': 'Do not add it.',
                  'resolution': 'CORRECT'}
        old_rule = {'target': 'outline', 'problem': 'node:x: old rule', 'correction': 'Satisfy this rule.'}
        ((kind, key, data),) = self.commit([old_rule, review], ['node:anti-social: a SECTOR must be inside a AREA'])
        self.assertEqual((kind, key), (outline.READ, 'sha:4'))
        self.assertEqual([f['problem'] for f in data['findings']],
                         ['node:anti-social: a SECTOR must be inside a AREA', 'That AREA is the region itself.'],
                         'the new rule errors, then the review it was answering; a rule error it fixed is not repeated')

    def test_the_rules_state_the_one_area_levels(self):
        self.assertIn('ONE climbing area', outline.RULES)
        self.assertIn('never invent a different name for the AREA', outline.RULES)

    def test_a_map_label_over_rocks_is_never_a_container(self):
        # W1 / W3 (2026-11-21/22): Pedra Amarela's "Boulder Caos" (a rock-mass landmark, pp. 135, 143), Vivendas' "Visão
        # Distorcida" / "H2O", Vale's "Bombástico" / "Iludências", Capuchos' "Spetsnaz" and Monte Rodel's "Mar de Graça" were
        # read as sectors and held 112 climbs; Vale's "6.2 VIETCONG" heading is a real sector whose map also labels a rock.
        for phrase in ('never a SECTOR, AREA or REGION', 'landmark rock mass that holds no climbs of its own is no node',
                       'names a sector even when its map also labels one of its rocks with the same name'):
            self.assertIn(phrase, outline.RULES)
        self.assertLess(outline.RULES.index('grey spaced capitals'), outline.RULES.index('Earlier readings'))


class GuideOutlineOriginalEvidenceTests(unittest.TestCase):
    def test_opening_originals_provide_printed_hierarchy_past_the_old_excerpt(self):
        text = 'opening credits ' * 20 + 'FALÉSIAS da Zona de Sesimbra Nascente'
        pages = [{'number': number, 'image_blob': f'blob{number}', 'text': text} for number in range(1, 5)]
        selected = outline._structural_originals(pages, [])
        self.assertEqual([row['pageNumber'] for row in selected], [1, 2, 3])
        self.assertIn('Zona de Sesimbra Nascente', selected[1]['ocr'])
        maps = [{'pageNumber': number} for number in range(4, 10)]
        self.assertEqual([row['pageNumber'] for row in outline._structural_originals(pages, maps)], [1, 2])

    def test_originals_are_bound_to_one_version_and_old_units_still_get_maps(self):
        from unittest.mock import Mock

        db = Mock()
        rows = [{'number': 2, 'image_blob': 'cover'}, {'number': 4, 'image_blob': 'map'}]
        db.execute.return_value.fetchall.return_value = rows
        guide = {'mapInventory': {'results': [{'pageNumber': 4}]},
                 'structuralOriginals': [{'pageNumber': 2, 'imageBlob': 'cover'}]}
        self.assertEqual(outline._outline_images(db, 'version', guide), rows)
        self.assertEqual(db.execute.call_args.args[1], ('version', [2, 4]))
        guide['structuralOriginals'][0]['imageBlob'] = 'earlier-bytes'
        with self.assertRaisesRegex(ValueError, 'structural_original_changed'):
            outline._outline_images(db, 'version', guide)
        guide.pop('structuralOriginals')
        db.execute.return_value.fetchall.return_value = rows[1:]
        self.assertEqual(outline._outline_images(db, 'version', guide), rows[1:])
        self.assertEqual(db.execute.call_args.args[1], ('version', [4]))


class GuideOutlineRulesTests(unittest.TestCase):
    def test_correction_patch_replaces_adds_and_removes_without_touching_the_rest(self):
        previous = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a'), _node('x', 'SECTOR', 'a')],
                    'legacy': [{'subjectId': 'l1', 'disposition': 'SAME_PLACE', 'nodeId': 's', 'reason': 'x'},
                               {'subjectId': 'l2', 'disposition': 'SAME_PLACE', 'nodeId': 'x', 'reason': 'x'}], 'summary': 'old'}
        patch = {'changedNodes': [{**_node('s', 'SECTOR', 'a', 'Renamed')}, _node('c', 'CLIFF', 's')], 'removedNodeIds': ['x'],
                 'changedLegacy': [{'subjectId': 'l2', 'disposition': 'SAME_PLACE', 'nodeId': 'c', 'reason': 'a rock'}], 'summary': ''}
        merged = outline.merge(previous, patch)
        self.assertEqual([n['id'] for n in merged['nodes']], ['r', 'a', 's', 'c'])
        self.assertEqual(next(n for n in merged['nodes'] if n['id'] == 's')['name'], 'Renamed')
        self.assertEqual([a['nodeId'] for a in merged['legacy']], ['s', 'c'])
        self.assertEqual(merged['summary'], 'old')

    def test_correction_round_reviews_only_what_it_answered_and_changed(self):
        proposal = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a'),
                              _node('t', 'SECTOR', 'a'), _node('c', 'CLIFF', 's')],
                    'legacy': [{'subjectId': 'l1', 'disposition': 'SAME_PLACE', 'nodeId': 's', 'reason': 'x'},
                               {'subjectId': 'l2', 'disposition': 'SAME_PLACE', 'nodeId': 't', 'reason': 'x'},
                               {'subjectId': 'l3', 'disposition': 'UNRESOLVED', 'nodeId': None, 'reason': 'x'}], 'summary': ''}
        answered = {'answeredFindings': [{'target': 'legacy:l3', 'problem': 'p', 'correction': 'c'}],
                    'patch': {'changedNodes': [_node('s', 'SECTOR', 'a', 'Renamed')], 'removedNodeIds': [], 'changedLegacy': []}}
        scope = outline.scope(answered, proposal)
        # The changed sector, its parent and its rock; its readings and the answered reading.
        self.assertEqual(scope, {'nodes': ['a', 'c', 's'], 'legacy': ['l1', 'l3']})
        self.assertTrue(outline.in_scope({'target': 'node:c'}, scope))
        self.assertTrue(outline.in_scope({'target': 'outline'}, scope))
        self.assertFalse(outline.in_scope({'target': 'node:t'}, scope))
        self.assertFalse(outline.in_scope({'target': 'legacy:l2'}, scope))

    def test_only_unresolve_findings_apply_without_another_reading(self):
        proposal = {'nodes': [_node('r', 'REGION', None)],
                    'legacy': [{'subjectId': 'l1', 'disposition': 'SAME_PLACE', 'nodeId': 'r', 'reason': 'x'},
                               {'subjectId': 'l2', 'disposition': 'SAME_PLACE', 'nodeId': 'r', 'reason': 'x'}], 'summary': ''}
        leave = {'target': 'legacy:l1', 'problem': 'No page identifies this reading', 'correction': 'UNRESOLVED',
                 'resolution': 'UNRESOLVE_READING'}
        applied = outline.unresolve(proposal, [leave])
        self.assertEqual([(a['subjectId'], a['disposition'], a['nodeId']) for a in applied['legacy']],
                         [('l1', 'UNRESOLVED', None), ('l2', 'SAME_PLACE', 'r')])
        self.assertIsNone(outline.unresolve(proposal, [leave, {**leave, 'target': 'node:r', 'resolution': 'CORRECT'}]))
        self.assertIsNone(outline.unresolve(proposal, [{**leave, 'resolution': 'CORRECT'}]))
        self.assertIsNone(outline.unresolve(proposal, [{**leave, 'target': 'legacy:unknown'}]))
        self.assertIsNone(outline.unresolve(proposal, []))

    def test_structure_rules_reject_wrong_levels_empty_containers_and_unassigned_readings(self):
        legacy = [{'subjectId': uid(), 'kind': 'sector'}, {'subjectId': uid(), 'kind': 'boulder'}]
        good = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a')],
                'legacy': [{'subjectId': legacy[0]['subjectId'], 'disposition': 'SAME_PLACE', 'nodeId': 's', 'reason': 'x'},
                           {'subjectId': legacy[1]['subjectId'], 'disposition': 'INSIDE', 'nodeId': 's', 'reason': 'x'}],
                'summary': ''}
        self.assertEqual(outline.structural_errors(_data(legacy), good), [])
        wrong = {**good, 'nodes': [_node('r', 'REGION', None), _node('s', 'SECTOR', 'r')]}
        errors = outline.structural_errors(_data(legacy), {**wrong, 'legacy': good['legacy']})
        self.assertTrue(any('must be inside a AREA' in e for e in errors))
        empty = {**good, 'nodes': [*good['nodes'], _node('b', 'AREA', 'r')]}
        self.assertTrue(any('empty area' in e for e in outline.structural_errors(_data(legacy), empty)))
        missing = {**good, 'legacy': good['legacy'][:1]}
        self.assertTrue(any('assigned exactly once' in e for e in outline.structural_errors(_data(legacy), missing)))
        unresolved = {**good, 'legacy': [good['legacy'][0], {'subjectId': legacy[1]['subjectId'], 'disposition': 'UNRESOLVED',
                                                              'nodeId': None, 'reason': 'no provenance'}]}
        self.assertEqual(outline.structural_errors(_data(legacy), unresolved), [])
        guessed = {**good, 'legacy': [good['legacy'][0], {'subjectId': legacy[1]['subjectId'], 'disposition': 'UNRESOLVED',
                                                           'nodeId': 's', 'reason': 'guess'}]}
        self.assertTrue(outline.structural_errors(_data(legacy), guessed), 'an unresolved reading names no place')
        inside_sector = {**good, 'legacy': [good['legacy'][0], {**good['legacy'][1], 'subjectId': legacy[0]['subjectId']}]}
        self.assertTrue(outline.structural_errors(_data(legacy), inside_sector))
        foreign_page = {**good, 'nodes': [{**good['nodes'][0], 'evidence': [{'pageNumber': 99, 'quote': 'x'}]}, *good['nodes'][1:]]}
        self.assertTrue(any('not in this source' in e for e in outline.structural_errors(_data(legacy), foreign_page)))

    def test_overrides_place_rocks_and_climbs_without_choosing_between_competing_sectors(self):
        region, area, sector, other = uid(), uid(), uid(), uid()
        nodes = {region: {'parentSubjectId': None}, area: {'parentSubjectId': region},
                 sector: {'parentSubjectId': area}, other: {'parentSubjectId': area}}
        reading, twin, heading, rejected, rock, climb, lost = (uid() for _ in range(7))
        structure = {'nodes': nodes, 'legacy': {reading: sector, twin: sector, heading: area, rejected: None},
                     'legacyRocks': {rock: sector}}
        result = outline.parent_overrides(structure, {
            rock: {reading, heading},          # the rock the outline placed keeps its sector
            climb: {twin, heading, rejected},  # duplicate spelling and its area: the sector is more specific
            lost: {reading, other}})           # two different sectors stay unresolved
        self.assertEqual(result, {rock: sector, climb: sector})
        # A climb read both on an outline cliff and on an earlier rock reading keeps its explicit conflict.
        cliff, cliff_reading, on_both = uid(), uid(), uid()
        nodes[cliff] = {'parentSubjectId': sector, 'kind': 'CLIFF'}
        structure['legacy'][cliff_reading] = cliff
        self.assertNotIn(on_both, outline.parent_overrides(structure, {on_both: {cliff_reading, rock}}))
        self.assertEqual(outline.parent_overrides(structure, {on_both: {cliff_reading, heading}})[on_both], cliff)

    def test_container_map_statement_is_the_verified_outline_or_an_explicit_blocker(self):
        version = {'id': uid(), 'source_id': uid(), 'sha256': 'a' * 64}
        subject = uid()
        structure = {'nodes': {subject: {'nodeId': 's', 'guideMaps': {'status': 'ABSENT', 'pageNumbers': [], 'reason': 'No map'}}},
                     'verificationId': uid(), 'outlineSha256': 'b' * 64}
        record = {'id': 'sector-record', 'fields': {'sources': [{'sourceId': str(version['source_id']), 'subjectId': subject}], 'media': []}}
        absent = outline.container_maps(structure, record, version)
        self.assertEqual(absent['status'], 'ABSENT')
        self.assertEqual(absent['assessment']['assessmentId'], structure['verificationId'])
        structure['nodes'][subject]['guideMaps'] = {'status': 'PRESENT', 'pageNumbers': [3], 'reason': 'Map'}
        self.assertTrue(outline.container_maps(structure, record, version).startswith('container_outline_maps_pending:'))
        structure['nodes'][subject]['guideMaps'] = {'status': 'UNRESOLVED', 'pageNumbers': [], 'reason': '?'}
        self.assertTrue(outline.container_maps(structure, record, version).startswith('container_outline_maps_unresolved:'))
        self.assertIsNone(outline.container_maps(structure, {**record, 'fields': {**record['fields'], 'sources': []}}, version))


class GuideOutlineTests(ClimbDeliveryTests):
    def test_image_only_amn_shape_passes_originals_and_ocr_to_reader_and_verifier(self):
        """Nine identically titled scan pages with structural evidence after the old group excerpt."""
        import io
        import json
        from PIL import Image
        from rockingest_engine import blobs
        from rockingest_engine.db import add_unit

        f = self.fixture()
        contents = {1: 'Opening credits ' * 20, 2: 'FALÉSIAS da Zona de Sesimbra Nascente',
                    3: 'Admirável Mundo Novo: sectores novos e antigos'}
        images = {}
        with connect() as db:
            for number in range(1, 10):
                raster = io.BytesIO()
                Image.new('RGB', (8, 8), (number, 0, 0)).save(raster, 'PNG')
                image = blobs.put(raster.getvalue())
                images[number] = image
                unit = f['unit'] if number == 1 else add_unit(db, f['version'], 'page', str(number), {})
                if number == 1:
                    db.execute("UPDATE pages SET title='AMN 2025', text=%s, image_blob=%s WHERE id=%s",
                               (contents[number], image, f['page']))
                else:
                    db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                        VALUES(%s,%s,%s,%s,'AMN 2025',%s,%s,%s,%s)""",
                        (uid(), f['version'], unit, number, contents.get(number, ''), f['sha'], f['sha'], image))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            original = outline.inputs(db, version)
            for number in (2, 6):
                db.execute("""INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail)
                    SELECT id,version_id,unit_id,'{}','fitted','{}' FROM pages WHERE version_id=%s AND number=%s""",
                    (f['version'], number))
            with_maps = outline.inputs(db, version)
            map_inventory = with_maps['mapInventory']

        self.assertEqual(original['pageCount'], 9)
        self.assertEqual(original['textPages'], [])
        self.assertEqual(original['imageDocuments'][0]['pages'], '1-9')
        self.assertNotIn('Sesimbra', original['imageDocuments'][0]['firstText'])
        self.assertEqual([entry['pageNumber'] for entry in map_inventory['results']], [2, 6])

        for guide, numbers in ((original, [1, 2, 3]), (with_maps, [1, 2, 3, 6])):
            proposal = {'nodes': [_node('sample', 'REGION', None)], 'legacy': [], 'summary': 'fixture only'}
            for kind, output in ((outline.READ, proposal),
                                 (outline.VERIFY, {'verified': False, 'findings': [], 'summary': 'fixture only'})):
                with self.subTest(kind=kind, pages=numbers), patch('rockingest_engine.provider.invoke',
                        return_value={'output': output, 'provider': {'fixture': True}}) as invoke:
                    unit = {'id': uid(), 'kind': kind, 'attempt': 0, 'version_id': f['version'],
                            'input': {'outlineInput': guide, 'proposal': proposal, 'round': 0}}
                    outline.perform(unit)
                    invoke.assert_called_once()
                    args, kwargs = invoke.call_args
                    self.assertEqual(args[0], 'topo_verification')
                    self.assertEqual(kwargs.get('image_blobs'), [images[n] for n in numbers])
                    payload = json.loads(args[1].rsplit('\n', 1)[1])
                    self.assertEqual(payload['guide']['suppliedOriginalImagePageOrder'], numbers)
                    self.assertEqual(payload['guide']['mapInventory'], guide['mapInventory'])
                    self.assertEqual([row['ocr'] for row in payload['guide']['structuralOriginals']],
                                     [contents[n] for n in (1, 2, 3)])
                    self.assertTrue(all('imageBlob' not in row for row in payload['guide']['structuralOriginals']))
                    if kind == outline.VERIFY:
                        self.assertEqual(payload['proposal'], proposal)


    def test_map_proof_is_stable_across_completion_and_seal_dependency_order(self):
        import io
        from PIL import Image
        from rockingest_engine import blobs,climb_assets
        from rockingest_engine.db import stable_id
        f=self.fixture();buffer=io.BytesIO()
        Image.new('RGB',(16,16),(30,60,90)).save(buffer,format='JPEG')
        data=buffer.getvalue();sha=blobs.put(data)
        subjects=sorted([uid(),uid()])
        structure={'nodes':{subject:{'nodeId':str(index),
            'guideMaps':{'status':'PRESENT','pageNumbers':[1]}} for index,subject in enumerate(subjects)}}
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            db.execute('UPDATE pages SET image_blob=%s,width=16,height=16 WHERE id=%s',(sha,f['page']))
            asset=climb_assets.remember(db,f['version'],{'imageSha256':sha,'width':16,'height':16},sha)
            db.execute('UPDATE climb_media_assets SET receipt=%s WHERE asset_id=%s',
                (Jsonb({'sha256':sha,'byteSize':len(data),'mimeType':'image/jpeg'}),asset))
            for subject,node in structure['nodes'].items():
                map_id=stable_id(outline.POLICY,f['version'],node['nodeId'],'1')
                db.execute('INSERT INTO guide_outline_map_assets(map_id,asset_id) VALUES(%s,%s)',(map_id,asset))
            # Without a direct source-map assignment, the verified outline's own
            # staged PAGE originals stand for a PRESENT place (#364: Cabo da Roca has
            # no source_maps rows for its outline places, and they waited forever),
            # identically in completion and seal order.
            first,pending=work.media(db,version,subjects,structure)
            again,again_pending=work.media(db,version,list(reversed(subjects)),structure)
            self.assertEqual((pending,again_pending),([],[]))
            self.assertEqual({m['subjectId'] for m in first},set(subjects))
            self.assertTrue(all(m['media']['source']['role']=='PAGE' for m in first))
            self.assertEqual(fact_revisions.wire_digest(first),fact_revisions.wire_digest(again))
            # Bind each source map set, then compare the two readers.
            for subject,node in structure['nodes'].items():
                map_id=stable_id(outline.POLICY,f['version'],node['nodeId'],'1')
                meta={'mapId':map_id,'page':1,'crop':None,'citation':'page 1','full':{'imageSha256':sha},'cropped':None}
                payload={'sourceId':f['source'],'sourceSubjectId':subject,'maps':[meta]}
                db.execute("""INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                    VALUES(%s,%s,%s,1,%s,%s,%s)""",(uid(),f['version'],subject,fact_revisions.wire_digest(payload),
                    Jsonb(payload),Jsonb([{'full':sha,'cropped':None}])))
            # Completion sorts subjects; the seal receives dependency/ancestry
            # order. Both must bind the same exact, already staged source maps.
            assembled,pending=work.media(db,version,subjects,structure)
            sealed,seal_pending=work.media(db,version,list(reversed(subjects)),structure)
            self.assertEqual(len(assembled),2)
            self.assertEqual((pending,seal_pending),([],[]))
            self.assertEqual(fact_revisions.wire_digest(assembled),fact_revisions.wire_digest(sealed))
            self.assertEqual({m['subjectId'] for m in sealed},set(subjects))
            # Missing receiver evidence remains pending, never equivalent to
            # the maps previously bound by assembly.
            db.execute('UPDATE climb_media_assets SET receipt=NULL WHERE asset_id=%s',(asset,))
            missing,waiting=work.media(db,version,subjects,structure)
            self.assertEqual((missing,waiting),([],subjects))
            self.assertNotEqual(fact_revisions.wire_digest(assembled),fact_revisions.wire_digest(missing))

    def legacy(self, f, kind, name):
        place = {**f, 'subject': uid(), 'subject_kind': kind}
        citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': name,
                    'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
        with connect() as db:
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (place['subject'], f['source']))
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,%s,%s,'','[]',%s)",
                       (place['subject'], f['version'], kind, name, Jsonb(citation)))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)', (place['subject'], place['subject']))
            place['observation'] = fact_revisions.observation_id(db, f['source'], place['subject'], 'name')
        self.add_fact(place, 'name', name)
        return place

    def relation(self, child, parent):
        self.add_fact(child, 'subject_relation', {'schemaVersion': 1, 'contract': 'source.subject-relation.v1',
                                                  'relation': 'parent', 'targetSourceSubjectId': parent['subject']})

    def complete(self, job, owner):
        with connect() as db:
            generation = db.execute('SELECT generation FROM climb_work WHERE id=%s', (job,)).fetchone()['generation']
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s', (job,))
        with patch.object(assembly, '_snapshot_text', return_value=json.dumps(owner)):
            work.complete(str(job), generation)
        with connect() as db:
            return db.execute("""SELECT w.*,a.candidate#>'{records,0,fields,climb}' AS climb,
                coalesce(a.candidate->'errors','[]'::jsonb) AS errors
                FROM climb_work w LEFT JOIN climb_assemblies a ON a.id=w.assembly_id WHERE w.id=%s""", (job,)).fetchone()

    def test_verified_outline_replaces_competing_container_readings_and_seals_one_climb(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        rock = {**f, 'subject': f['rock'], 'subject_kind': 'boulder'}
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        twin = self.legacy(f, 'sector', 'Praia Exemplo')
        heading = self.legacy(f, 'area', 'Cabo Exemplo')
        self.relation(rock, sector); self.relation(rock, heading); self.relation(twin, heading)
        # The outline replaces the reading's identity, not what the guide says about the place.
        self.add_fact(twin, 'description', 'Sector notes from the guide')
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=true WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        state = self.complete(job, owner)
        self.assertEqual(state['blocker'], ['guide_outline_pending'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_assemblies WHERE subject_id=%s', (f['subject'],)).fetchone()['n'], 0)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            listed = {p['subjectId'] for p in read['input']['outlineInput']['legacyPlaces']}
            self.assertEqual(listed, {sector['subject'], twin['subject'], heading['subject'], f['rock'],
                                     f['region'], f['area'], f['sector']})
            # The climb's current requirements make the outline units dispatchable.
            self.assertTrue(db.execute(f"SELECT {work.preparation_sql('u')} ok FROM units u WHERE u.id=%s", (read['id'],)).fetchone()['ok'])
            proposal = {'nodes': [_node('region', 'REGION', None, 'Cabo Exemplo'), _node('area', 'AREA', 'region', 'Praia Grande Exemplo'),
                                  _node('sector', 'SECTOR', 'area', 'Praia do Exemplo')],
                        'legacy': [{'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'same sector'},
                                   {'subjectId': twin['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'other spelling'},
                                   {'subjectId': heading['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'region',
                                    'reason': 'the guide title, read as an area'},
                                   {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'numbered boulder'},
                                   *_fixture_containers(f)],
                        'summary': 'One region, one area, one sector'}
            outline.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(read['id']))).fetchone()
            self.assertIsNotNone(verify)
            outline.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            adopted = outline.adopted(db, f['version'])
            self.assertEqual(str(adopted['verify_unit_id']), str(verify['id']))
            nodes = adopted['structure']['nodes']
            self.assertEqual(sorted(n['kind'] for n in nodes.values()), ['AREA', 'REGION', 'SECTOR'])
            # Outline facts are approved system derivations, not human approvals.
            unapproved = db.execute('''SELECT count(*) n FROM facts f WHERE f.version_id=%s AND f.recipe=%s
                AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)''', (f['version'], outline.POLICY)).fetchone()['n']
            self.assertEqual(unapproved, 0)
        state = self.complete(job, owner)
        with connect() as db:
            units = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'", (f['version'],)).fetchall()
            self.assertTrue(units, state['blocker'])
            for unit in units:
                proposal = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, proposal)
                check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, check, proposal)
        state = self.complete(job, owner)
        with connect() as db:
            rows = db.execute('SELECT * FROM climb_outbox WHERE version_id=%s', (f['version'],)).fetchall()
            self.assertEqual(len(rows), 1, state['blocker'])
            payload = rows[0]['payload']
            records = {r['fields']['kind']: r for r in payload['records']}
            self.assertEqual(sorted(records), ['AREA', 'BOULDER', 'PROBLEM', 'REGION', 'SECTOR'])
            self.assertEqual(records['SECTOR']['fields']['name'], 'Praia do Exemplo')
            self.assertEqual(records['SECTOR']['fields']['parentId'], records['AREA']['id'])
            self.assertEqual(records['AREA']['fields']['parentId'], records['REGION']['id'])
            self.assertEqual(records['BOULDER']['fields']['parentId'], records['SECTOR']['id'])
            for kind in ('SECTOR', 'AREA', 'REGION'):
                maps = records[kind]['fields']['container']['guideMaps']
                self.assertEqual(maps['status'], 'ABSENT')
                self.assertEqual(maps['assessment']['assessmentId'], str(verify['id']))
                self.assertIn(str(verify['id']), payload['assembly']['assessmentIds'])
            # Neither competing legacy container reading was delivered: their evidence is the outline sector's.
            names = {r['fields']['name'] for r in payload['records']}
            self.assertNotIn('Praia Exemplo', names)
            self.assertIn('Sector notes from the guide', records['SECTOR']['fields']['description'])
            # A reading with only a name and parent contributes nothing; the one with notes is cited, never aliased.
            sources = {s['subjectId'] for s in records['SECTOR']['fields']['sources']}
            self.assertIn(twin['subject'], sources)
            self.assertNotIn(sector['subject'], sources)
            for reading in (sector, twin, heading):
                self.assertFalse(any(a.endswith(':' + reading['subject']) for r in payload['records'] for a in r['aliases']))
            candidate = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s', (rows[0]['assembly_id'],)).fetchone()['candidate']
            self.assertEqual(set(candidate['outlineSubjects']),
                             {twin['subject'], f['region'], f['area'], f['sector']})
            before = db.execute('SELECT count(*) n FROM units').fetchone()['n']
            db.commit(); db.execute('SET TRANSACTION READ ONLY')
            with patch.object(assembly, 'snapshot', return_value=owner):
                proof = assembly.proof(db, {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                                            'idempotencyKey': str(rows[0]['id']), 'payloadSha256': rows[0]['payload_sha256']})
            self.assertEqual(proof['payloadSha256'], rows[0]['payload_sha256'])
            self.assertEqual(db.execute('SELECT count(*) n FROM units').fetchone()['n'], before)
        body = {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                'idempotencyKey': str(rows[0]['id']), 'payloadSha256': rows[0]['payload_sha256']}
        with connect() as db:
            # The delivery's own full check, just before it posts, answers the owner's seal request at once.
            dependency = db.execute('SELECT dependency_sha256 FROM climb_assemblies WHERE id=%s', (rows[0]['assembly_id'],)).fetchone()
            db.execute('INSERT INTO climb_seal_checks(outbox_id,payload_sha256,dependency_sha256) VALUES(%s,%s,%s)',
                       (rows[0]['id'], rows[0]['payload_sha256'], dependency['dependency_sha256']))
            with patch.object(assembly, 'snapshot', side_effect=AssertionError('the owner is not asked again')):
                self.assertEqual(assembly.proof(db, body)['payloadSha256'], rows[0]['payload_sha256'])
            db.execute("UPDATE climb_seal_checks SET checked_at=now()-interval '10 minutes' WHERE outbox_id=%s", (rows[0]['id'],))
            with patch.object(assembly, 'snapshot', return_value=owner) as asked:
                self.assertEqual(assembly.proof(db, body)['payloadSha256'], rows[0]['payload_sha256'])
            self.assertTrue(asked.called, 'an old check is verified again in full')
            db.rollback()

    def adopt_single_sector(self, f, legacy_assignments, sector_maps='ABSENT'):
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            proposal = {'nodes': [_node('region', 'REGION', None, 'Cabo Exemplo'), _node('area', 'AREA', 'region', 'Praia Grande Exemplo'),
                                  _node('sector', 'SECTOR', 'area', 'Praia do Exemplo', maps=sector_maps)],
                        'legacy': [*legacy_assignments, *[a for a in _fixture_containers(f)
                            if a['subjectId'] not in {r['subjectId'] for r in legacy_assignments}]], 'summary': ''}
            outline.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(read['id']))).fetchone()
            outline.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})

    def test_positioned_rocks_need_no_container_or_location_omission_question(self):
        f = self.fixture()
        neighbour = self.fixture(f)
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        for climb in (f, neighbour):
            self.relation({**f, 'subject': climb['rock'], 'subject_kind': 'boulder'}, sector)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=true WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            jobs = [db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (c['subject'],)).fetchone()['id'] for c in (f, neighbour)]
        self.complete(jobs[0], owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'},
            {'subjectId': neighbour['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        for job in jobs:
            self.complete(job, owner)
        with connect() as db:
            units = db.execute('''SELECT input_key,input FROM units WHERE version_id=%s AND kind='climb_assess'
                AND input->'elements'->>0='location' ''', (f['version'],)).fetchall()
            self.assertEqual(units, [], 'The physical rocks are positioned; containers need no coordinates')
            per_climb = db.execute('''SELECT count(DISTINCT input->'climb'->>'id') n FROM units WHERE version_id=%s
                AND kind='climb_assess' AND input->'elements'->>0<>'location' ''', (f['version'],)).fetchone()['n']
            self.assertEqual(per_climb, 2, 'photograph/line questions stay per climb')
            for unit in db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'", (f['version'],)).fetchall():
                proposal = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, proposal)
                check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, check, proposal)
        for job in jobs:
            self.complete(job, owner)
        with connect() as db:
            rows = db.execute('SELECT payload FROM climb_outbox WHERE version_id=%s', (f['version'],)).fetchall()
            self.assertEqual(len(rows), 2)
            for row in rows:
                records = row['payload']['records']
                self.assertFalse([o for o in records[0]['fields']['climb']['omissions'] if o['element'] == 'location'])
                rock = next(r for r in records if r['fields']['kind'] == 'BOULDER')
                self.assertIsNotNone(rock['fields']['spatial'].get('point'))

    def test_unresolved_outline_maps_ask_the_targeted_question_instead_of_blocking(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        self.relation({**f, 'subject': f['rock'], 'subject_kind': 'boulder'}, sector)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=true WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}], sector_maps='UNRESOLVED')
        state = self.complete(job, owner)
        self.assertFalse([b for b in state['blocker'] if b.startswith('container_outline_maps_unresolved:')])
        # Rules 5: owed map work keeps the climb pending; it is never delivered as processing.
        self.assertNotIn('processing', state['climb'])
        self.assertTrue(any(e.startswith('container_map_assessment_pending:') for e in state['errors']))
        with connect() as db:
            unit = db.execute('''SELECT input FROM units WHERE version_id=%s AND kind='climb_assess'
                AND input->'elements'->>0='guidebook_map' ''', (f['version'],)).fetchone()
            self.assertIsNotNone(unit)
            self.assertIn(f['rock'], unit['input']['subjectIds'], 'the sector question covers the places it holds')

    def test_correction_round_adopts_when_only_unchanged_statements_are_disputed(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s WHERE id=%s', (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            legacy = [*_fixture_containers(f, ('r', 'a', 's')),
                      *[{'subjectId': p['subjectId'], 'disposition': 'INSIDE', 'nodeId': 's', 'reason': 'rock'}
                        for p in read['input']['outlineInput']['legacyPlaces'] if p['kind'] in ('cliff', 'boulder')]]
            proposal = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a'), _node('t', 'SECTOR', 'a')],
                        'legacy': legacy, 'summary': ''}
            outline.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.VERIFY)).fetchone()
            finding = {'target': 'node:a', 'problem': 'The guide names this area differently', 'correction': 'Use the printed name',
                       'resolution': 'CORRECT'}
            outline.commit(db, verify, {'verified': False, 'findings': [finding], 'summary': 'Rejected', 'provider': {}})
            second = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                                (f['version'], outline.READ, '%:1')).fetchone()
            outline.commit(db, second, {'changedNodes': [_node('a', 'AREA', 'r', 'Printed Area')], 'removedNodeIds': [],
                                        'changedLegacy': [], 'summary': 'Renamed', 'provider': {}})
            recheck = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                 (f['version'], outline.VERIFY, str(second['id']))).fetchone()
            answered = outline.correction(db, recheck['input'])
            self.assertEqual(answered['answeredFindings'], [finding])
            # A new reviewer disputes a reading the correction never touched: recorded, not another round.
            self.assertTrue(legacy)
            fresh = {'target': 'legacy:' + legacy[0]['subjectId'], 'problem': 'This could be another rock',
                     'correction': 'Keep it as its own rock', 'resolution': 'CORRECT'}
            outline.commit(db, recheck, {'verified': False, 'findings': [fresh], 'summary': 'One doubt', 'provider': {}})
            adopted = outline.adopted(db, f['version'])
            self.assertIsNotNone(adopted)
            # With one workflow left, an adopted outline goes on to list each sector's climbs.
            self.assertEqual(db.execute('SELECT climb_inventory_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()
                             ['climb_inventory_policy'], 'climb-inventory-v1')
            self.assertEqual(adopted['structure']['review']['advisory'], [fresh])
            self.assertIn('Printed Area', [n['name'] for n in adopted['outline']['nodes']])
            self.assertIsNone(db.execute('SELECT 1 FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                                         (f['version'], outline.READ, '%:2')).fetchone())

    def test_rejected_or_invalid_outline_is_corrected_not_adopted(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s WHERE id=%s', (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            legacy = [*_fixture_containers(f, ('r', 'a', 's')),
                      *[{'subjectId': p['subjectId'], 'disposition': 'INSIDE', 'nodeId': 's', 'reason': 'rock'}
                        for p in read['input']['outlineInput']['legacyPlaces'] if p['kind'] in ('cliff', 'boulder')]]
            invalid = {'nodes': [_node('r', 'REGION', None), _node('s', 'SECTOR', 'r')], 'legacy': legacy, 'summary': ''}
            outline.commit(db, read, {**invalid, 'provider': {}})
            self.assertIsNone(db.execute('SELECT 1 FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.VERIFY)).fetchone(),
                              'A proposal failing deterministic rules is not sent for review')
            second = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                                (f['version'], outline.READ, '%:1')).fetchone()
            self.assertTrue(any('must be inside a AREA' in x['problem'] for x in second['input']['findings']))
            # A correction is a patch: replace the sector, add its area, keep the rest.
            patch = {'changedNodes': [_node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a')], 'removedNodeIds': [],
                     'changedLegacy': [], 'summary': 'Added the area'}
            outline.commit(db, second, {**patch, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(second['id']))).fetchone()
            finding = {'target': 'node:a', 'problem': 'The guide names this area differently', 'correction': 'Use the printed name'}
            outline.commit(db, verify, {'verified': False, 'findings': [finding], 'summary': 'Rejected', 'provider': {}})
            self.assertIsNone(outline.adopted(db, f['version']))
            third = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                               (f['version'], outline.READ, '%:2')).fetchone()
            self.assertEqual(third['input']['findings'], [finding])
            merged = third['input']['previous']
            self.assertEqual([n['id'] for n in merged['nodes']], ['r', 's', 'a'])
            self.assertEqual({n['id']: n['parentId'] for n in merged['nodes']}, {'r': None, 'a': 'r', 's': 'a'})
            self.assertEqual(merged['legacy'], legacy)

    def test_opt_in_is_read_only_until_applied_and_authors_nothing(self):
        f = self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY, f['source']))
            work.discover(db, f['version'])
            before = db.execute('SELECT generation FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['generation']
            counts = lambda: [db.execute(f'SELECT count(*) n FROM {t}').fetchone()['n'] for t in ('facts', 'decisions', 'units')]
            facts = counts()
            proposal = outline.change(db, f['source'], f['version'], uid())
            self.assertFalse(proposal['applied'])
            self.assertIsNone(db.execute('SELECT structure_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()['structure_policy'])
            applied = outline.change(db, f['source'], f['version'], uid(), apply=True)
            self.assertTrue(applied['applied'])
            self.assertEqual(db.execute('SELECT structure_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()['structure_policy'], outline.POLICY)
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['generation'], before + 1)
            self.assertEqual(counts(), facts)

    def test_a_reading_made_after_adoption_is_assigned_by_a_verified_follow_up_never_orphaned(self):
        """Cabo, 2026-11-19: 74 readings made after the outline's adoption were never assigned; their climbs waited
        for good in generated containers. A follow-up round assigns them, verified, dark until switched on."""
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s WHERE id=%s', (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        self.adopt_single_sector(f, [{'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            self.assertIsNone(outline.followup(db, version), 'nothing unassigned: no round')
        late = self.legacy(f, 'cliff', 'Placa Tardia')
        with connect() as db:
            planned = outline.followup(db, version)
            self.assertIsNotNone(planned)
            self.assertIsNone(outline.followup(db, version), 'one round at a time')
            read = db.execute('SELECT * FROM units WHERE id=%s', (planned,)).fetchone()
            self.assertEqual([p['subjectId'] for p in read['input']['outlineInput']['legacyPlaces']], [late['subject']])
            work_ids = db.execute("SELECT work_ids FROM climb_requirements WHERE kind=%s AND version_id=%s",
                                  (outline.REQUIREMENT, f['version'])).fetchone()['work_ids']
            self.assertIn(planned, [str(w) for w in work_ids], "admitted as the outline requirement's work")
            proposed = {'changedNodes': [_node('placa', 'CLIFF', 'sector', 'Placa Tardia')], 'removedNodeIds': [],
                        'changedLegacy': [{'subjectId': late['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'placa',
                                           'reason': 'its own cliff in the sector'}], 'summary': 'One late cliff'}
            outline.commit(db, read, {**proposed, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(read['id']))).fetchone()
            self.assertEqual(verify['input']['patch']['changedLegacy'], proposed['changedLegacy'])
            outline.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            row = outline.adopted(db, f['version'])
            self.assertNotIn(late['subject'], row['structure']['legacy'], 'dark: verified, not applied')
            self.assertIsNone(outline.followup(db, version), 'the same set is never read again')
            preview = outline.followup_change(db, f['source'], uid())
            self.assertFalse(preview['applied'])
            self.assertEqual([(a['subjectId'], a['disposition']) for a in preview['verified']['assignments']],
                             [(late['subject'], 'SAME_PLACE')])
            self.assertEqual([r['subjectId'] for r in preview['unassigned']], [late['subject']])
            applied = outline.followup_change(db, f['source'], uid(), apply=True)
            self.assertEqual(applied['result']['nodes'], 1)
            row = outline.adopted(db, f['version'])
            self.assertIn(late['subject'], row['structure']['legacy'])
            self.assertIn('placa', [n['id'] for n in row['outline']['nodes']])
            self.assertEqual(row['outline_sha256'], outline.adopted(db, f['version'])['outline_sha256'])
            self.assertEqual(len([n for n in row['outline']['nodes'] if n['id'] in ('region', 'area', 'sector')]), 3,
                             'the settled outline is unchanged')
            self.assertIsNone(outline.followup(db, version), 'nothing left unassigned')
            self.assertTrue(outline.followup_apply_enabled(db, f['source']))
            self.assertIsNone(outline.pending_followup(db, version), 'applied once')

    def test_a_follow_up_with_a_wrong_assignment_is_corrected_not_applied(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s WHERE id=%s', (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        self.adopt_single_sector(f, [{'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        late = self.legacy(f, 'sector', 'Cova Tardia')
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            read = db.execute('SELECT * FROM units WHERE id=%s', (outline.followup(db, version),)).fetchone()
            outline.commit(db, read, {'changedNodes': [], 'removedNodeIds': ['sector'], 'changedLegacy': [],
                                      'summary': '', 'provider': {}})
            second = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.READ, read['input']['inputSha256'] + ':1')).fetchone()
            self.assertTrue(any('never removes' in x['problem'] for x in second['input']['findings']),
                            'deterministic rules send it straight to correction')
            outline.commit(db, second, {'changedNodes': [], 'removedNodeIds': [], 'summary': '', 'provider': {},
                                        'changedLegacy': [{'subjectId': late['subject'], 'disposition': 'SAME_PLACE',
                                                           'nodeId': 'sector', 'reason': 'same sector'}]})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(second['id']))).fetchone()
            finding = {'target': 'legacy:' + late['subject'], 'problem': 'The originals cannot identify this reading',
                       'correction': 'Leave it unresolved', 'resolution': 'UNRESOLVE_READING'}
            outline.commit(db, verify, {'verified': False, 'findings': [finding], 'summary': '', 'provider': {}})
            unit, final = outline.pending_followup(db, version)
            self.assertEqual(final['changedLegacy'][0]['disposition'], 'UNRESOLVED', 'an unresolvable reading stays explicit')

if __name__ == '__main__':
    unittest.main()
