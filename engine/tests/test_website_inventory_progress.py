"""Scope-safe website preview transitions; no owner or observer authorization changes."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import json,sqlite3
from rockingest_engine.db import digest
import website_inventory_progress as progress


class WebsiteSourceEvidenceBasisTests(TestCase):
    def fixture(self):
        source='https://publisher.test/sector'
        docs=[(1,{'url':source,'originalSha256':'a'*64,'assembledHtmlSha256':'b'*64}),
              (2,{'url':'https://publisher.test/en/sector','originalSha256':'c'*64})]
        records=[(n,{'url':d['url'],'inventory':str(n)*64}) for n,d in docs]
        overview=[(3,{'url':'https://publisher.test/overview','originalSha256':'d'*64})]
        overview_records=[(3,{'url':overview[0][1]['url'],'inventory':'3'*64})]
        return dict(archive_sha='e'*64,manifest_sha='f'*64,section=source,gallery_sha='4'*64,
                    linked_map_sha='5'*64,records=records,pages=docs,overview_records=overview_records,
                    overview_pages=overview,capture_closed=True,capture_scope=None,map_capture=None,map_hold=None,
                    sector_overviews=[],sector_overview_holds=[])

    def test_exact_scope_same_order_insensitive_and_reader_independent(self):
        v=self.fixture();first=progress.evidence_basis(**v);self.assertTrue(progress.sha(first))
        reordered=deepcopy(v);reordered['records'].reverse();reordered['pages'].reverse()
        self.assertEqual(progress.evidence_basis(**reordered),first)
        # Reader basis is deliberately not accepted as source-evidence input.
        for field in ('archive_sha','manifest_sha','gallery_sha','linked_map_sha','linked_pitch_supplement_sha'):
            changed={**v,field:'0'*64};self.assertNotEqual(progress.evidence_basis(**changed),first)
        changed=deepcopy(v);changed['pages'][0][1]['originalSha256']='9'*64
        self.assertNotEqual(progress.evidence_basis(**changed),first)
        changed=deepcopy(v);changed['overview_records'][0][1]['inventory']='9'*64
        self.assertNotEqual(progress.evidence_basis(**changed),first)
        self.assertNotEqual(progress.evidence_basis(**{**v,'capture_closed':False,'capture_scope':{'evidenceSha256':'7'*64}}),first)
        self.assertNotEqual(progress.evidence_basis(**{**v,'sector_overviews':[{'originalSha256':'7'*64}]}),first)

    def test_incomplete_or_wrong_bound_pages_never_preserve(self):
        v=self.fixture()
        for changed in ({**v,'pages':v['pages'][:1]},{**v,'overview_pages':[]},
                        {**v,'section':'https://publisher.test/other'},
                        {**v,'capture_scope':{'evidenceSha256':'invalid'}},
                        {**v,'pages':[v['pages'][0],v['pages'][0]]}):
            self.assertIsNone(progress.evidence_basis(**changed))


class SqliteTransitionFixture:
    """Execute the real atomic predicate with SQLite JSON operators and temp rows.

    Only PostgreSQL's parameter placeholder and integer cast syntax are
    translated. This fixture is deliberately not a PostgreSQL integration test.
    """
    def __init__(self):
        self.db=sqlite3.connect(':memory:')
        self.db.create_function('now',0,lambda:'one')
        self.db.executescript('''
          CREATE TABLE units(ordinal INTEGER PRIMARY KEY AUTOINCREMENT,id text UNIQUE,version_id text,kind text,input text NOT NULL);
          CREATE TABLE source_import_sections(version_id text,section text,inventory_id text,updated_at text,
                                              UNIQUE(version_id,section));
        ''')
    def execute(self,sql,params):
        sql=sql.replace("(previous.input->>'stage')::int","CAST(previous.input->>'stage' AS INTEGER)") \
            .replace('%s::text','?').replace('%s','?')
        return self.db.execute(sql,params)
    def retained(self,db,version,kind,key,data):
        identifier=digest([version,kind,key])
        self.db.execute('INSERT OR IGNORE INTO units(id,version_id,kind,input) VALUES(?,?,?,?)',(identifier,version,kind,json.dumps(data)))
        return identifier
    def write(self,reader,stage,source,section='sector'):
        with patch.object(progress,'foreground_unit',side_effect=self.retained):
            progress.inventory(self,'edition',section,[{'number':'1'}],[],basis=reader,stage=stage,source_evidence_basis=source)
        return self.current(section)
    def current(self,section):
        r=self.db.execute('SELECT u.input FROM source_import_sections s JOIN units u ON u.id=s.inventory_id WHERE s.section=?',(section,)).fetchone()
        return json.loads(r[0]) if r else None


class WebsiteInventoryTransitionTests(TestCase):
    def test_changed_reader_preview_is_current_then_stage_one_advances(self):
        f=SqliteTransitionFixture();source='a'*64
        original=f.write('old',3,source);sibling=f.write('sibling',3,'b'*64,'other')
        self.assertEqual(f.write('new',0,source)['stage'],0)
        self.assertEqual(f.db.execute('SELECT count(*) FROM units').fetchone()[0],3)
        new=f.write('new',1,source)
        self.assertEqual((new['basis'],new['stage'],new['sourceEvidenceBasis']),('new',1,source))
        self.assertEqual(f.write('new',0,source),new)
        self.assertEqual(f.write('old',3,source),new) # duplicate stale original cannot replace the new head
        self.assertEqual(f.current('other'),sibling)
        f.db.close()

    def test_changed_source_and_unproved_legacy_stay_truthfully_current(self):
        f=SqliteTransitionFixture();source='a'*64
        old=f.write('legacy',3,None);self.assertNotIn('sourceEvidenceBasis',old)
        preview=f.write('new',0,source)
        self.assertEqual((preview['basis'],preview['stage']),('new',0))
        f.write('new',3,source)
        changed=f.write('changed',0,'b'*64)
        self.assertEqual((changed['basis'],changed['stage']),('changed',0))
        f.write('changed',3,'b'*64)
        unknown=f.write('unbound',0,'invalid')
        self.assertEqual((unknown['basis'],unknown['stage']),('unbound',0))
        self.assertNotIn('sourceEvidenceBasis',unknown)
        f.db.close()
