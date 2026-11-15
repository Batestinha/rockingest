"""Original-map discovery must not require a successful coordinate calibration."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from rockingest_engine.source_map_figures import inputs


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'),'isolated PostgreSQL required')
class MapInventoryInputs(unittest.TestCase):
    def setUp(self):
        url=urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname,('localhost','127.0.0.1','database-test'))
        self.assertEqual(url.path,'/rockingest_test')
        self.db=psycopg.connect(os.environ['ENGINE_DATABASE_URL'],row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
            CREATE TEMP TABLE pages(id uuid,version_id uuid,number int,sha256 text,image_blob text,width int,height int);
            CREATE TEMP TABLE versions(id uuid,original_blob text,media_type text);
            CREATE TEMP TABLE source_map_calibrations(page_id uuid,calibration jsonb);
            CREATE TEMP TABLE facts(id uuid,version_id uuid,page_id uuid,subject_key text,field text,fact_sha256 text,
                superseded boolean DEFAULT false,removed boolean DEFAULT false);
            CREATE TEMP TABLE interpretation_publications(interpretation_id uuid,fact_id uuid);
            CREATE TEMP TABLE interpretation_projection_heads(interpretation_id uuid,active_fact_ids jsonb);
            CREATE TEMP TABLE entities(key text,version_id uuid,kind text,name text,parent_key text,source_label text);
            CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
            CREATE TEMP TABLE decisions(fact_id uuid,fact_sha256 text,decision text);
        ''')
        self.version,self.page,self.fact=[str(uuid4()) for _ in range(3)]
        self.db.execute("INSERT INTO versions VALUES(%s,'source','text/html')",(self.version,))
        self.db.execute("INSERT INTO pages VALUES(%s,%s,7,'original-sha','original-image',1000,800)",(self.page,self.version))
        self.db.execute("INSERT INTO facts(id,version_id,page_id,subject_key,field) VALUES(%s,%s,%s,'region','map_position')",
                        (self.fact,self.version,self.page))

    def test_regional_marker_discovers_original_without_coordinate_calibration(self):
        wanted=inputs(self.db,self.version)
        self.assertEqual([w['input']['targetPdfPage'] for w in wanted],[7])
        self.assertEqual(wanted[0]['input']['pages'][0]['image_blob'],'original-image')
        self.assertEqual(wanted[0]['input']['sourceKind'],'web')
        # Discovery confers no owner, calibration, reading or publication.
        self.assertEqual(wanted[0]['input']['owners'],[])
        self.assertNotIn('reading',wanted[0])

    def test_coordinate_reader_rejection_still_allows_independent_map_inspection(self):
        self.db.execute('INSERT INTO source_map_calibrations VALUES(%s,\'{"isMap":false}\')',(self.page,))
        self.assertEqual(len(inputs(self.db,self.version)),1)

    def test_retired_removed_and_superseded_markers_cannot_discover_maps(self):
        for field in ('removed','superseded'):
            self.db.execute('UPDATE facts SET '+field+'=true')
            self.assertEqual(inputs(self.db,self.version),[])
            self.db.execute('UPDATE facts SET '+field+'=false')
        root=str(uuid4())
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(root,self.fact))
        self.db.execute("INSERT INTO interpretation_projection_heads VALUES(%s,'[]')",(root,))
        self.assertEqual(inputs(self.db,self.version),[])

    def test_known_map_remains_inspectable_without_a_current_marker(self):
        self.db.execute('DELETE FROM facts')
        self.db.execute('INSERT INTO source_map_calibrations VALUES(%s,\'{"isMap":true}\')',(self.page,))
        self.assertEqual(len(inputs(self.db,self.version)),1)
