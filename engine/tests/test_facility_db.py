"""Facility reading, assembly and delivery end to end on an isolated PostgreSQL with synthetic sources.

The provider and the owner are stand-ins: the "model" answers are synthetic test readings and the owner answers
with receipts built from the posted envelope. No real gym data is used.
"""
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
from psycopg.types.json import Jsonb

from rockingest_engine import climb_assembly, climb_work, db as engine_db
from rockingest_engine import facility_assembly as assembly, facility_reading as reading, workflows
from rockingest_engine.db import add_unit, audit, connect, digest, stable_id, uid
import test_engine as fixtures

LISTING = 'https://rockclimbingportugal.com/gyms/gym/{slug}'
MAP = 'https://www.google.com/maps/search/?api=1&query=38.5,-9.1'


def blocks(name, website, *, status_line='Open every day, day pass for everyone'):
    return [{'kind': 'heading', 'text': name, 'sourceLinks': []},
            {'kind': 'text', 'text': 'Address 1 Example Street, Exampletown', 'sourceLinks': []},
            {'kind': 'text', 'text': 'Open in Google Maps', 'sourceLinks': [{'url': MAP, 'text': 'Open in Google Maps'}]},
            {'kind': 'text', 'text': 'Bouldering', 'sourceLinks': []},
            {'kind': 'text', 'text': status_line, 'sourceLinks': []},
            {'kind': 'text', 'text': 'Website', 'sourceLinks': [{'url': website, 'text': 'Website'}]}]


def proposal(name, evidence):
    links = {l['url']: l['id'] for l in evidence['links']}
    return {'venues': [{'key': 'v1', 'name': name, 'nameEvidence': {'page': 1, 'quote': name}, 'relation': 'DIRECTORY',
                        'subject': True,
                        'links': [{'role': 'MAP', 'link': links[MAP]},
                                  {'role': 'WEBSITE', 'link': next(i for u, i in links.items() if u != MAP)}],
                        'address': {'value': '1 Example Street, Exampletown', 'evidence': {'page': 1, 'quote': '1 Example Street'}},
                        'status': {'value': 'OPEN', 'plannedDate': None, 'evidence': {'page': 1, 'quote': 'Open every day'}},
                        'access': {'value': 'PUBLIC', 'note': 'Anyone may climb with a day pass.',
                                   'evidence': {'page': 1, 'quote': 'day pass for everyone'}},
                        'openingHours': None,
                        'capabilities': [{'capability': 'BOULDERING', 'offered': True, 'evidence': {'page': 1, 'quote': 'Bouldering'}}],
                        'boards': []}], 'summary': 'One synthetic venue'}


class Owner:
    """A stand-in for the owner behind the RockDB relay: receipts for every envelope it accepts."""

    def __init__(self, refuse=None):
        self.posts, self.refuse, self.receipts = [], refuse, {}

    def handler(self, request):
        if request.method == 'GET' and request.url.path.endswith('/receipt'):
            key = request.url.path.split('/')[-2]
            return httpx.Response(200, json=self.receipts[key]) if key in self.receipts else \
                httpx.Response(404, json={'error': 'facility_receipt_unavailable'})
        if request.method == 'POST' and request.url.path == '/v1/climbing/facility-deliveries':
            payload = json.loads(request.content)
            self.posts.append(payload)
            if self.refuse:
                return httpx.Response(409, json=self.refuse)
            receipt = {'schemaVersion': 1, 'contract': assembly.RECEIPT, 'id': stable_id('receipt', payload['idempotencyKey']),
                       'idempotencyKey': payload['idempotencyKey'], 'payloadSha256': assembly.wire_digest(payload),
                       'facilityId': payload['facilityId'], 'recordId': payload['record']['id'], 'revision': payload['revision'],
                       'revisionId': payload['revisionId'], 'operation': payload['operation'],
                       'outcome': 'CREATED' if payload['revision'] == 1 else 'WITHDRAWN' if payload['operation'] == 'WITHDRAW' else 'UPDATED',
                       'recordRevision': payload['revision'], 'published': True, 'receivedAt': '2026-11-19T12:00:00.000Z',
                       'through': '1'}
            self.receipts[payload['idempotencyKey']] = receipt
            return httpx.Response(200, json=receipt)
        return httpx.Response(404, json={'error': 'not_found'})

    def snapshot(self, records=()):
        heads, facilities = {}, []
        for payload in self.posts:
            if payload['idempotencyKey'] in self.receipts:
                heads[payload['facilityId']] = {'facilityId': payload['facilityId'], 'recordId': payload['record']['id'],
                                                'revision': payload['revision'], 'revisionId': payload['revisionId'],
                                                'operation': payload['operation']}
                facilities.append({'id': payload['record']['id'], 'aliases': payload['record']['aliases']})
        return {'schemaVersion': 1, 'contract': assembly.SNAPSHOT, 'rulesVersion': 1, 'through': '1',
                'facilities': [*facilities, *records], 'heads': list(heads.values())}


class FacilityFeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('ENGINE_DATABASE_URL', '') != 'postgres://postgres@127.0.0.1/rockingest_test':
            raise unittest.SkipTest('Requires the isolated producer database')
        # The owner's own rules run through the assembler bundle, as in the climb delivery tests.
        bundle = os.environ.get('ROCKINGEST_ASSEMBLY_TEST_BUNDLE')
        cls.bundle = patch.object(climb_assembly, 'BUNDLE', Path(bundle) if bundle else
                                  Path(__file__).parents[2] / 'packages/climb-assembly/dist/assembler.mjs')
        cls.bundle.start()
        fixtures.PersistenceTests.setUpClass.__func__(cls)
        cls.secret = tempfile.NamedTemporaryFile('w', delete=False)
        cls.secret.write('synthetic-token')
        cls.secret.close()

    @classmethod
    def tearDownClass(cls):
        Path(cls.secret.name).unlink(missing_ok=True)
        fixtures.PersistenceTests.tearDownClass.__func__(cls)
        cls.bundle.stop()

    def setUp(self):
        self.run = uid()[:8]
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration) VALUES(1,'{}') ON CONFLICT DO NOTHING")
            # Each test sees only its own facility sources, and no earlier test's queued unit (none of them runs here).
            db.execute("UPDATE sources SET reading_policy=NULL WHERE reading_policy IS NOT NULL")
            db.execute("""UPDATE dbos.workflow_status SET status='CANCELLED' WHERE name='unit'
                AND queue_name IN ('inference','capture') AND status IN ('ENQUEUED','PENDING')""")
            db.execute("DELETE FROM facility_work")
        environment = patch.dict(os.environ, {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://rockdb.invalid',
                                              'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE': self.secret.name})
        environment.start()
        self.addCleanup(environment.stop)

    # --- fixtures ---------------------------------------------------------------------------------------------

    def slug(self, name):
        return f'{name}-{self.run}'

    def source(self, slug, *, policy=True):
        source_id = uid()
        with connect() as db:
            db.execute('''INSERT INTO sources(id,identity,kind,display_name,url,scope,climb_workflow,reading_policy)
                VALUES(%s,%s,'web','Synthetic gym listing',%s,'page','requirements-v1',%s)''',
                       (source_id, 'web:' + LISTING.format(slug=slug) + ':' + source_id, LISTING.format(slug=slug),
                        reading.POLICY if policy else None))
        return source_id

    def capture(self, source_id, slug, name, *, status_line='Open every day, day pass for everyone'):
        """A closed, sealed capture of one synthetic listing page, as the web capture leaves it."""
        url = LISTING.format(slug=slug)
        with connect() as db:
            number = db.execute('SELECT coalesce(max(number),0)+1 n FROM versions WHERE source_id=%s', (source_id,)).fetchone()['n']
            db.execute('UPDATE versions SET current=false WHERE source_id=%s AND current', (source_id,))
            version_id, sha = uid(), digest([source_id, number])
            db.execute('''INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,web_recipe)
                VALUES(%s,%s,%s,%s,%s,'application/zip','website-guidebook-v4')''', (version_id, source_id, number, sha, sha))
            unit = add_unit(db, version_id, 'capture', url, {'url': url})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (unit,))
            seal = add_unit(db, version_id, 'seal_source', 'original-v1', {})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (seal,))
            page = uid()
            content = blocks(name, f'https://www.{slug}.example/', status_line=status_line)
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256)
                VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s)''', (page, version_id, unit, url, name + ' - listing',
                                                      '\n'.join(b['text'] for b in content), sha, sha))
            db.execute('''INSERT INTO captured_documents(id,version_id,language,inventory_blob,coverage,metadata)
                VALUES(%s,%s,'en',%s,'{}',%s)''', (page, version_id, sha, Jsonb({'url': url, 'title': name, 'canonicalUrl': url,
                                                                               'contentSha256': digest(content)})))
            for ordinal, block in enumerate(content, 1):
                db.execute('INSERT INTO web_blocks(id,document_id,ordinal,block) VALUES(%s,%s,%s,%s)',
                           (uid(), page, ordinal, Jsonb({**block, 'key': str(ordinal), 'ordinal': ordinal})))
            # A source copy already exists for every version, as RockDB would hold it.
            db.execute("INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,'{}') ON CONFLICT DO NOTHING", (version_id,))
        return version_id

    def run_unit(self, version_id, kind, answer):
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND receipt IS NULL', (version_id, kind)).fetchone()
        self.assertIsNotNone(unit, kind)
        output = answer(unit) if callable(answer) else answer
        with patch('rockingest_engine.provider.invoke', return_value={'output': output, 'provider': {'synthetic': True}}) as call:
            workflows.attempt_unit(str(unit['id']), unit['attempt'])
        self.assertEqual(call.call_args.args[0], reading.TASK)
        with connect() as db:  # Its workflow finished, as DBOS would record it.
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s", (unit['workflow_id'],))
        return unit

    def map_links(self, version_id):
        """Where the shared map-links reading is installed, the facility read waits for it: run it as its worker would
        (after the positions pass schedules it, where that pass reads captures without an interpretation run)."""
        try:
            from rockingest_engine import place_positions, source_map_links
        except ImportError:
            source_map_links = None
        with connect() as db:
            engine_db.schedule_next(db, version_id)
            if source_map_links is not None and hasattr(place_positions, 'schedule_unread_map_links'):
                place_positions.schedule_unread_map_links(db)
            units = db.execute("""SELECT id,attempt FROM units WHERE version_id=%s AND kind='map_calibration'
                AND input->>'stage' IN ('map_links','map_qr') AND receipt IS NULL ORDER BY ordinal""", (version_id,)).fetchall()
        if units:
            self.assertFalse(self.planned(version_id), 'the read waits for the map-links reading')
            for unit in units:
                workflows.attempt_unit(str(unit['id']), unit['attempt'])
            with connect() as db:
                if hasattr(place_positions, 'schedule_unread_map_links'):
                    place_positions.schedule_unread_map_links(db)
                for unit in db.execute("""SELECT id,attempt FROM units WHERE version_id=%s AND kind='map_calibration'
                        AND input->>'stage' IN ('map_links','map_qr') AND receipt IS NULL""", (version_id,)).fetchall():
                    workflows.attempt_unit(str(unit['id']), unit['attempt'])
                engine_db.schedule_next(db, version_id)

    def planned(self, version_id):
        with connect() as db:
            return db.execute('SELECT input FROM units WHERE version_id=%s AND kind=%s', (version_id, reading.READ)).fetchone()

    def read(self, version_id, name, *, findings=()):
        self.map_links(version_id)
        self.run_unit(version_id, reading.READ, lambda unit: proposal(name, unit['input']['evidence']))
        self.run_unit(version_id, reading.VERIFY, {'verified': not findings, 'findings': list(findings), 'summary': 'checked'})
        with connect() as db:
            engine_db.schedule_next(db, version_id)
            return reading.reading(db, version_id)

    @contextmanager
    def owner(self, owner):
        transport = httpx.MockTransport(owner.handler)
        real = httpx.Client
        with patch.object(assembly.httpx, 'Client', lambda **kwargs: real(transport=transport, **kwargs)):
            yield owner

    def deliver(self, owner):
        with connect() as db:
            rows = db.execute("SELECT id FROM facility_outbox WHERE state IN ('pending','waiting') ORDER BY created_at").fetchall()
        with self.owner(owner):
            for row in rows:
                assembly.deliver_once(str(row['id']), 0)
        return [str(r['id']) for r in rows]

    # --- tests ------------------------------------------------------------------------------------------------

    def test_migration_selects_gym_sources_by_rule_never_by_name(self):
        audited, filed, other = self.source(self.slug('audited-wall'), policy=False), self.source(self.slug('filed-wall'), policy=False), \
            self.source(self.slug('other-wall'), policy=False)
        with connect() as db:
            audit(db, None, 'facility.monitoring.configured', audited, {'minutes': 10080})
            category = db.execute("SELECT id FROM source_categories WHERE lower(name)='gyms'").fetchone()
            category_id = category['id'] if category else uid()
            if not category:
                db.execute("INSERT INTO source_categories(id,name,description,position,archived) VALUES(%s,'Gyms','',0,false)", (category_id,))
            db.execute('INSERT INTO source_category_assignments(source_id,category_id) VALUES(%s,%s)', (filed, category_id))
            db.execute(Path(engine_db.__file__).with_name('migration_061.sql').read_text())
            policies = {r['id']: r['reading_policy'] for r in db.execute(
                'SELECT id::text,reading_policy FROM sources WHERE id=ANY(%s::uuid[])', ([audited, filed, other],)).fetchall()}
        self.assertEqual(policies, {audited: reading.POLICY, filed: reading.POLICY, other: None})

    def test_a_facility_source_is_never_planned_as_a_guidebook_or_climbs(self):
        source = self.source(self.slug('gate-wall'))
        version = self.capture(source, self.slug('gate-wall'), 'Gate Wall')
        with connect() as db:
            plan = add_unit(db, version, 'plan_web', 'synthetic', {'captureId': 'x'})
            with patch('rockingest_engine.web_documents.prepare', side_effect=AssertionError('guidebook planning')), \
                    patch('rockingest_engine.interpretation.prepare', side_effect=AssertionError('natural-rock reading')):
                engine_db.schedule_next(db, version)
            closed = db.execute('SELECT receipt FROM units WHERE id=%s', (plan,)).fetchone()['receipt']
            self.assertEqual(closed['replacedByPolicy'], reading.POLICY)
            self.assertFalse(climb_work.enabled(db, version))
            generation = db.execute('SELECT generation FROM facility_assembly_state WHERE id=1').fetchone()['generation']
            climb_assembly.request(db, version)
            self.assertFalse(db.execute('SELECT 1 FROM climb_assembly_requests WHERE version_id=%s', (version,)).fetchone())
            self.assertEqual(db.execute('SELECT generation FROM facility_assembly_state WHERE id=1').fetchone()['generation'], generation)
        self.map_links(version)
        read = self.planned(version)
        self.assertEqual(read['input']['evidence']['documents'][0]['url'], LISTING.format(slug=self.slug('gate-wall')))
        self.assertTrue(any(l.get('mapPoint') == [-9.1, 38.5] for l in read['input']['evidence']['links']))

    def test_a_listing_is_read_verified_assembled_delivered_and_sealed(self):
        source = self.source(self.slug('first-wall'))
        version = self.capture(source, self.slug('first-wall'), 'First Wall')
        settled = self.read(version, 'First Wall')
        self.assertEqual(settled['state'], 'verified')
        [statement] = settled['venues']
        self.assertEqual([(i['source'], i['id']) for i in statement['ids']],
                         [('ROCK_CLIMBING_PORTUGAL', self.slug('first-wall')), ('OPERATOR', self.slug('first-wall') + '.example')])
        with connect() as db:
            self.assertIsNotNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (version,)).fetchone()['complete_at'])
        owner = Owner()
        with connect() as db:
            assembly.assemble(db, owner.snapshot())
            row = db.execute("SELECT * FROM facility_outbox WHERE facility_id=%s", (stable_id('rocksuite-facility',
                             assembly.alias('ROCK_CLIMBING_PORTUGAL', self.slug('first-wall'))),)).fetchone()
        payload = row['payload']
        self.assertEqual(assembly.rules_errors(payload), [])
        self.assertEqual(assembly.bundle_errors(payload), [])
        broken = json.loads(json.dumps(payload))
        broken['record']['factEvidence']['status'] = [stable_id('not-a-reading')]
        self.assertEqual(assembly.bundle_errors(broken), ['facility_rules_refused:facility_evidence_unbound'])
        facility = payload['record']['fields']['facility']
        self.assertEqual((facility['status'], facility['access'], facility['bouldering']), ('OPEN', 'PUBLIC', True))
        self.assertEqual(facility['verifiedAt'], facility['references'][0]['checkedAt'])
        self.assertEqual(payload['record']['fields']['spatial']['point']['coordinates'], [-9.1, 38.5])
        self.assertEqual(payload['sources'], [{'sourceId': source, 'sourceDocumentId': version,
                                               'sha256': digest([source, 1])}])
        self.deliver(owner)
        with connect() as db:
            delivered = db.execute('SELECT * FROM facility_outbox WHERE id=%s', (row['id'],)).fetchone()
            self.assertEqual((delivered['state'], delivered['receipt']['outcome']), ('delivered', 'CREATED'))
            seal = assembly.proof(db, {'schemaVersion': 1, 'contract': assembly.SEAL_REQUEST,
                                       'idempotencyKey': str(row['id']), 'payloadSha256': row['payload_sha256']})
        unsigned = {k: v for k, v in seal.items() if k != 'evidenceSha256'}
        self.assertEqual(seal['evidenceSha256'], assembly.wire_digest(unsigned))
        self.assertEqual(assembly.schema_errors('rocksuite_facility_seal_v1', seal), [])
        self.assertEqual((seal['contract'], seal['assemblyId'], seal['dependencySha256']),
                         (assembly.SEAL, payload['assembly']['id'], payload['assembly']['dependencySha256']))
        # The same producer seal route answers both contracts.
        from rockingest_engine import api
        with patch.object(assembly, 'proof', return_value={'sealed': True}) as facility_proof:
            self.assertEqual(api._climb_seal({'contract': assembly.SEAL_REQUEST}), {'sealed': True})
        facility_proof.assert_called_once()

        # An identical weekly capture re-confirms the reading without a call and is not delivered again.
        second = self.capture(source, self.slug('first-wall'), 'First Wall')
        self.map_links(second)
        with connect() as db:
            engine_db.schedule_next(db, second)
            again = reading.reading(db, second)
            self.assertFalse(db.execute('SELECT 1 FROM units WHERE version_id=%s AND kind=%s', (second, reading.READ)).fetchone())
            self.assertEqual(str(again['reused_reading_id']), str(settled['id']))
            assembly.assemble(db, owner.snapshot())
            self.assertFalse(db.execute("SELECT 1 FROM facility_outbox WHERE state='pending'").fetchone())
            # Thirty days on, the re-confirmed capture becomes the basis: one refresh delivery.
            assembly.assemble(db, owner.snapshot(), at=reading.now() + timedelta(days=31))
            refresh = db.execute("SELECT payload FROM facility_outbox WHERE state='pending'").fetchone()['payload']
        self.assertEqual((refresh['revision'], refresh['previousRevisionId']), (2, payload['revisionId']))
        self.assertEqual(refresh['sources'][0]['sourceDocumentId'], second)
        self.deliver(owner)

        # Retiring the venue's only source withdraws it, resending the accepted record.
        with connect() as db:
            db.execute('UPDATE sources SET retired_at=now() WHERE id=%s', (source,))
            db.execute("INSERT INTO climb_withdrawal_requests(source_id,id,actor_id,reason) VALUES(%s,%s,%s,'Retired by a reviewer')",
                       (source, uid(), fixtures.ACTOR))
            assembly.assemble(db, owner.snapshot())
            withdrawal = db.execute("SELECT payload FROM facility_outbox WHERE state='pending'").fetchone()['payload']
        self.assertEqual((withdrawal['operation'], withdrawal['revision'], withdrawal['withdrawal']['kind']),
                         ('WITHDRAW', 3, 'SOURCE_RETIRED'))
        self.assertEqual(withdrawal['record']['fields'], refresh['record']['fields'])
        self.assertEqual(assembly.rules_errors(withdrawal), [])
        self.deliver(owner)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM facility_work WHERE facility_id=%s',
                                        (payload['facilityId'],)).fetchone()['state'], 'withdrawn')

    def test_a_seeded_venue_is_attached_and_an_owner_refusal_holds_with_a_blocker(self):
        source = self.source(self.slug('seeded-wall'))
        version = self.capture(source, self.slug('seeded-wall'), 'Seeded Wall', status_line='Open every day, day pass for everyone')
        self.read(version, 'Seeded Wall', findings=[{'target': 'venue:v1:access', 'problem': 'not stated', 'correction': 'unknown'}])
        seed = {'id': 'seed-record-' + self.run, 'aliases': [assembly.alias('ROCK_CLIMBING_PORTUGAL', self.slug('seeded-wall'))]}
        owner = Owner(refuse={'error': 'facility_identity_conflict', 'detail': {'reason': 'aliases_span_venues'}})
        with connect() as db:
            self.assertEqual(reading.reading(db, version)['state'], 'partial')
            assembly.assemble(db, owner.snapshot([seed]))
            row = db.execute('SELECT * FROM facility_outbox WHERE record_id=%s', (seed['id'],)).fetchone()
        facility = row['payload']['record']['fields']['facility']
        self.assertEqual((facility['access'], facility['verifiedAt']), ('UNKNOWN', None))
        self.deliver(owner)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state,error_code FROM facility_outbox WHERE id=%s', (row['id'],)).fetchone(),
                             {'state': 'superseded', 'error_code': 'facility_identity_conflict'})
            work = db.execute('SELECT * FROM facility_work WHERE facility_id=%s', (row['facility_id'],)).fetchone()
            self.assertEqual((work['state'], work['blocker'][0]['code']), ('held', 'facility_identity_conflict'))
            self.assertIn('Rockdev', work['next_step'])
            # The same content is not sent again while the conflict stands.
            assembly.assemble(db, owner.snapshot([seed]))
            self.assertFalse(db.execute("SELECT 1 FROM facility_outbox WHERE facility_id=%s AND state='pending'",
                                        (row['facility_id'],)).fetchone())

    def test_people_merging_two_delivered_venues_withdraws_one_facility_and_keeps_the_other(self):
        slugs = [self.slug('merge-a'), self.slug('merge-b')]
        for slug, name in zip(slugs, ('Merge A', 'Merge B')):
            version = self.capture(self.source(slug), slug, name)
            self.read(version, name)
        owner = Owner()
        with connect() as db:
            assembly.assemble(db, owner.snapshot())
        self.deliver(owner)
        facilities = [stable_id('rocksuite-facility', assembly.alias('ROCK_CLIMBING_PORTUGAL', slug)) for slug in slugs]
        keeper, duplicate = sorted(facilities)

        def merged():
            # People merged the duplicate's venue into the keeper's in Rockdev: one venue, both facilities' heads.
            snapshot = owner.snapshot()
            records = {h['facilityId']: h['recordId'] for h in snapshot['heads']}
            aliases = sorted({a for f in snapshot['facilities'] for a in f['aliases']} | {records[duplicate]})
            snapshot['facilities'] = [{'id': records[keeper], 'aliases': aliases}]
            for head in snapshot['heads']:
                head['recordId'] = records[keeper]
            return snapshot
        with connect() as db:
            assembly.assemble(db, merged())
            [withdrawal] = [r['payload'] for r in db.execute("SELECT payload FROM facility_outbox WHERE state='pending'").fetchall()]
            work = db.execute('SELECT state,blocker FROM facility_work WHERE facility_id=%s', (keeper,)).fetchone()
        self.assertEqual((withdrawal['facilityId'], withdrawal['operation'], withdrawal['withdrawal']['kind']),
                         (duplicate, 'WITHDRAW', 'IDENTITY_ERROR'))
        self.assertEqual(withdrawal['withdrawal']['actorId'], assembly.SYSTEM_ACTOR)
        # Sent for the surviving venue, which the snapshot's heads name, never the merged-away one.
        self.assertEqual(withdrawal['record']['id'], merged()['heads'][0]['recordId'])
        self.assertEqual(assembly.rules_errors(withdrawal), [])
        self.assertEqual((work['state'], work['blocker'][0]['code']), ('waiting', 'facility_merge_withdrawal_pending'))
        self.deliver(owner)
        with connect() as db:
            assembly.assemble(db, merged())
            upsert = db.execute("SELECT payload FROM facility_outbox WHERE state='pending'").fetchone()['payload']
        self.assertEqual((upsert['facilityId'], upsert['revision']), (keeper, 2))
        self.assertTrue({assembly.alias('ROCK_CLIMBING_PORTUGAL', slug) for slug in slugs} <= set(upsert['record']['aliases']))
        self.assertEqual(assembly.rules_errors(upsert), [])

    def test_a_gym_people_created_is_held_and_never_sent(self):
        slug = self.slug('person-wall')
        self.read(self.capture(self.source(slug), slug, 'Person Wall'), 'Person Wall')
        person = {'id': 'person-' + self.run, 'aliases': [assembly.alias('ROCK_CLIMBING_PORTUGAL', slug)], 'createdByHuman': True}
        with connect() as db:
            assembly.assemble(db, Owner().snapshot([person]))
            work = db.execute('SELECT state,blocker,record_id FROM facility_work WHERE record_id=%s', (person['id'],)).fetchone()
            self.assertFalse(db.execute('SELECT 1 FROM facility_outbox WHERE record_id=%s', (person['id'],)).fetchone())
        self.assertEqual((work['state'], work['blocker'][0]['code']), ('held', 'facility_person_owned'))

    def test_a_late_map_links_reading_never_holds_the_facility_read(self):
        try:
            from rockingest_engine import source_map_links  # noqa: F401
        except ImportError:
            self.skipTest('No shared map-links reading in this tree')
        slug = self.slug('late-wall')
        version = self.capture(self.source(slug), slug, 'Late Wall')
        with connect() as db:
            db.execute("UPDATE units SET completed_at=now()-interval '7 hours' WHERE version_id=%s", (version,))
            db.execute("DELETE FROM units WHERE version_id=%s AND kind='map_calibration'", (version,))
            engine_db.schedule_next(db, version)
        self.assertIsNotNone(self.planned(version))

    def test_a_venue_without_a_map_link_is_placed_by_its_geocoded_address(self):
        with connect() as db:  # Every synthetic listing prints the same address: forget earlier runs' lookups of it.
            db.execute("DELETE FROM facility_geocodes WHERE query='1 Example Street, Exampletown'")
        slug = self.slug('lost-wall')
        version = self.capture(self.source(slug), slug, 'Lost Wall')
        self.read(version, 'Lost Wall', findings=[{'target': 'venue:v1:link:L1', 'problem': 'not the venue', 'correction': 'omit'}])
        facility = stable_id('rocksuite-facility', assembly.alias('ROCK_CLIMBING_PORTUGAL', slug))
        with connect() as db:
            assembly.assemble(db, Owner().snapshot())
            work = db.execute('SELECT * FROM facility_work WHERE facility_id=%s', (facility,)).fetchone()
            unit = db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s', (version, reading.GEOCODE_KEY)).fetchone()
        self.assertEqual((work['state'], work['blocker'][0]['code']), ('waiting', 'facility_geocode_pending'))
        self.assertTrue(work['next_step'])
        self.assertEqual(unit['input'], {'stage': reading.GEOCODE_STAGE, 'queries': ['1 Example Street, Exampletown']})
        with connect() as db:
            # A lookup calls no model: it is queued on the capture worker, never on the two inference slots.
            queued = db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s', (unit['workflow_id'],)).fetchone()
            self.assertEqual(queued['queue_name'], 'capture')
            db.execute("UPDATE settings SET paused=true WHERE id=1")
        answer = [{'place_rank': 30, 'lon': '-9.105', 'lat': '38.505'}]
        try:
            # It runs while the AI lane is paused: no administrative pause, host admission or source-order fence.
            with patch('rockingest_engine.sketch_inference.search', return_value=answer) as search, \
                    patch('rockingest_engine.inference_admission.admission', side_effect=AssertionError('AI admission')):
                workflows.attempt_unit(str(unit['id']), unit['attempt'])
        finally:
            with connect() as db:
                db.execute("UPDATE settings SET paused=false WHERE id=1")
        search.assert_called_once_with('1 Example Street, Exampletown')
        with connect() as db:
            assembly.assemble(db, Owner().snapshot())
            payload = db.execute("SELECT payload FROM facility_outbox WHERE facility_id=%s AND state='pending'", (facility,)).fetchone()['payload']
        spatial = payload['record']['fields']['spatial']
        self.assertEqual((spatial['point']['coordinates'], spatial['horizontalUncertaintyMetres']), ([-9.105, 38.505], 50.0))
        self.assertEqual(assembly.rules_errors(payload), [])

    def test_a_venue_without_a_position_or_strong_identity_waits_with_its_next_step(self):
        slug = self.slug('nowhere-wall')
        version = self.capture(self.source(slug), slug, 'Nowhere Wall')
        self.read(version, 'Nowhere Wall', findings=[{'target': 'venue:v1:link:L1', 'problem': 'not the venue', 'correction': 'omit'},
                                                     {'target': 'venue:v1:address', 'problem': 'not printed', 'correction': 'omit'}])
        with connect() as db:
            assembly.assemble(db, Owner().snapshot())
            work = db.execute('SELECT * FROM facility_work WHERE facility_id=%s', (stable_id('rocksuite-facility',
                              assembly.alias('ROCK_CLIMBING_PORTUGAL', slug)),)).fetchone()
        self.assertEqual((work['state'], work['blocker'][0]['code']), ('waiting', 'facility_position_unknown'))
        self.assertTrue(work['next_step'])
        with connect() as db:
            view = assembly.work_view(db)
        item = next(i for i in view['items'] if i['facilityId'] == str(work['facility_id']))
        self.assertEqual((item['name'], item['blocker'][0]['code'], item['lastDelivery']), ('Nowhere Wall', 'facility_position_unknown', None))

    def test_facility_calls_hold_at_most_one_inference_slot_across_sources(self):
        from rockingest_engine import source_inference_order
        from rockingest_engine.inference_admission import Deferred
        versions = []
        for name in ('first-slot', 'second-slot'):
            slug = self.slug(name)
            versions.append(self.capture(self.source(slug), slug, name.title()))
            self.map_links(versions[-1])
        with connect() as db:
            units = [db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (v, reading.READ)).fetchone() for v in versions]
            dispatched = [u for u in units if u['workflow_id']]
            self.assertEqual(len(dispatched), 1, 'only one facility unit is dispatched while another is in flight')
            waiting = next(u for u in units if not u['workflow_id'])
            self.assertTrue(source_inference_order.blocked(db, waiting))
            engine_db.schedule_next(db, waiting['version_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (waiting['id'],)).fetchone()['workflow_id'])
            # Of two units that were both queued (an older release, a recovery), only the older one may call.
            workflow = f"unit:{waiting['id']}:0"
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, waiting['id']))
            engine_db.enqueue(db, 'unit', workflow, [str(waiting['id']), 0], queue='inference')
            older, newer = sorted([dispatched[0], waiting], key=lambda u: u['ordinal'])
            self.assertFalse(source_inference_order.blocked(db, {**older, 'workflow_id': 'unit:x'}))
            self.assertTrue(source_inference_order.blocked(db, {**newer, 'workflow_id': 'unit:x'}))
        with patch('rockingest_engine.provider.invoke', side_effect=AssertionError('no call while another facility unit is in flight')):
            workflows.attempt_unit(str(newer['id']), newer['attempt'])
        with connect() as db:
            held = db.execute('SELECT error_code,receipt FROM units WHERE id=%s', (newer['id'],)).fetchone()
            db.execute("UPDATE dbos.workflow_status SET status='CANCELLED' WHERE workflow_uuid=ANY(%s)",
                       ([f"unit:{older['id']}:0", workflow],))
        self.assertEqual((held['error_code'], held['receipt']), ('inference_source_order', None))

    def test_address_lookups_run_one_at_a_time_on_the_capture_worker(self):
        from rockingest_engine import place_positions
        units = []
        with connect() as db:
            for name in ('first-lookup', 'second-lookup'):
                slug = self.slug(name)
                version = self.capture(self.source(slug), slug, name.title())
                units.append(add_unit(db, version, 'map_calibration', reading.GEOCODE_KEY,
                                      {'stage': reading.GEOCODE_STAGE, 'queries': [name + ' address']}))
            db.execute("""UPDATE dbos.workflow_status SET status='CANCELLED' WHERE queue_name='capture'
                AND status IN ('ENQUEUED','PENDING') AND workflow_uuid LIKE 'map-calibration:%%'""")
            self.assertTrue(place_positions.dispatch_calibration(db, units[0]))
            self.assertFalse(place_positions.dispatch_calibration(db, units[1]), 'one lookup in flight at a time')
            first = db.execute('SELECT workflow_id FROM units WHERE id=%s', (units[0],)).fetchone()['workflow_id']
            self.assertEqual(db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                        (first,)).fetchone()['queue_name'], 'capture')
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s", (first,))
            self.assertTrue(place_positions.dispatch_calibration(db, units[1]))

    def test_maintenance_asks_for_one_pass_and_defers_while_the_owner_is_away(self):
        self.source(self.slug('maintained-wall'))
        with connect() as db:
            db.execute("UPDATE facility_assembly_state SET generation=queued_generation+1,checked_at=now() WHERE id=1")
            assembly.maintain(db)
            state = db.execute('SELECT * FROM facility_assembly_state WHERE id=1').fetchone()
            self.assertEqual(state['generation'], state['queued_generation'])
            self.assertTrue(db.execute("""SELECT 1 FROM dbos.workflow_status WHERE name='assemble_facilities'
                AND status='ENQUEUED'""").fetchone())
        with patch.object(assembly, 'snapshot', side_effect=RuntimeError('facility_snapshot_unavailable')):
            assembly.assemble_once(state['generation'])
        with connect() as db:
            state = db.execute('SELECT * FROM facility_assembly_state WHERE id=1').fetchone()
            db.execute("DELETE FROM dbos.workflow_status WHERE name='assemble_facilities'")
        self.assertEqual(state['failure'], 'facility_snapshot_unavailable')
        self.assertIsNotNone(state['retry_at'])


if __name__ == '__main__':
    unittest.main()
