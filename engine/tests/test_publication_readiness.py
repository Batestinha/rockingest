import json
import os
import unittest
from unittest.mock import Mock,patch
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from rockingest_engine import linked_maps, map_access, place_positions
from rockingest_engine.publication_readiness import settled_subjects
from rockingest_engine.current_publications import active_sql


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class SubjectReadiness(unittest.TestCase):
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        # Minimal temporary relations exercise the actual recursive SQL without
        # workflow workers, source downloads or any production data.
        self.db.execute('''
            CREATE TEMP TABLE entities(key text,version_id uuid,parent_key text);
            CREATE TEMP TABLE interpretation_units(id uuid,version_id uuid,state text);
            CREATE TEMP TABLE interpretation_publications(fact_id uuid,interpretation_id uuid);
            CREATE TEMP TABLE interpretation_projection_heads(interpretation_id uuid,active_fact_ids jsonb);
            CREATE TEMP TABLE interpretation_reconciliations(interpretation_id uuid,version_id uuid,subject_key text);
            CREATE TEMP TABLE interpretation_findings(interpretation_id uuid,code text,state text,details jsonb);
            CREATE TEMP TABLE facts(id uuid,version_id uuid,subject_key text,page_id uuid,superseded boolean DEFAULT false,removed boolean DEFAULT false,ready boolean DEFAULT true);
            CREATE TEMP TABLE units(version_id uuid,kind text,receipt jsonb,input jsonb);
        ''')
        self.version, self.root, self.page = str(uuid4()), str(uuid4()), str(uuid4())
        self.ids = {name: str(uuid4()) for name in ('region','sector','cliff','route','neighbour','other-route')}
        for name, parent in (('region',None),('sector','region'),('cliff','sector'),('route','cliff'),('neighbour','sector'),('other-route','neighbour')):
            self.db.execute('INSERT INTO entities VALUES(%s,%s,%s)', (self.ids[name],self.version,self.ids.get(parent)))
        self.db.execute("INSERT INTO interpretation_units VALUES(%s,%s,'verifying')", (self.root,self.version))

    def ready(self):
        keys = settled_subjects(self.db,self.version)
        # The keyed absence probe must preserve the prior publication predicate
        # for every real projection/hold transition exercised below.
        with patch('rockingest_engine.current_publications.active_sql',
                   side_effect=lambda alias='f', **_kw: active_sql(alias)):
            self.assertEqual(keys, settled_subjects(self.db,self.version))
        return {name for name,key in self.ids.items() if key in keys}

    def test_unpublished_and_foreign_version_facts_keep_their_scope(self):
        other = str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id,ready) VALUES(%s,%s,%s,%s,false)',
                        (str(uuid4()),other,self.ids['region'],self.page))
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id,ready) VALUES(%s,%s,%s,%s,false)',
                        (str(uuid4()),self.version,self.ids['neighbour'],self.page))
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id,ready) VALUES(%s,%s,NULL,%s,false)',
                        (str(uuid4()),self.version,self.page))
        self.assertEqual(self.ready(), {'region','sector','cliff','route'})

    def test_unrelated_route_comparison_does_not_hold_either_cliff(self):
        self.db.execute('INSERT INTO interpretation_reconciliations VALUES(%s,%s,%s)', (self.root,self.version,self.ids['other-route']))
        self.assertEqual(self.ready(), {'region','sector','cliff','route','neighbour'})
        self.db.execute("UPDATE interpretation_units SET state='complete'")
        self.assertEqual(self.ready(), set(self.ids))

    def test_open_identity_holds_the_subject_and_its_descendants(self):
        self.db.execute("INSERT INTO interpretation_findings VALUES(%s,'identity','open',%s)",
                        (self.root,json.dumps({'subject': self.ids['cliff']})))
        self.assertEqual(self.ready(), {'region','sector','neighbour','other-route'})

    def test_unsettled_publication_and_ancestor_evidence_hold_the_branch(self):
        fact = str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id) VALUES(%s,%s,%s,%s)',
                        (fact,self.version,self.ids['sector'],self.page))
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)', (fact,self.root))
        self.assertEqual(self.ready(), {'region'})
        self.db.execute("UPDATE interpretation_units SET state='complete'")
        self.db.execute('UPDATE facts SET ready=false')
        self.assertEqual(self.ready(), {'region'})
        self.db.execute('UPDATE facts SET ready=true')
        self.assertEqual(self.ready(), set(self.ids))

    def test_pending_coordinate_reread_keeps_its_branch_out_of_positions(self):
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id) VALUES(%s,%s,%s,%s)',
                        (str(uuid4()),self.version,self.ids['cliff'],self.page))
        self.db.execute("INSERT INTO units VALUES(%s,'map_calibration',NULL,%s)",
                        (self.version,json.dumps({'pageId': self.page})))
        self.assertEqual(self.ready(), {'region','sector','neighbour','other-route'})

    def test_retired_native_fact_does_not_hold_its_former_branch(self):
        fact=str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,subject_key,page_id,ready) VALUES(%s,%s,%s,%s,false)',
                        (fact,self.version,self.ids['cliff'],self.page))
        self.db.execute('INSERT INTO interpretation_publications VALUES(%s,%s)',(fact,self.root))
        self.assertEqual(self.ready(),{'region','sector','neighbour','other-route'})
        self.db.execute("INSERT INTO interpretation_projection_heads VALUES(%s,'[]')",(self.root,))
        self.assertEqual(self.ready(),set(self.ids))
        self.assertFalse(self.db.execute('SELECT ready FROM facts WHERE id=%s',(fact,)).fetchone()['ready'])


class SettledMapEvidence(unittest.TestCase):
    def setUp(self):
        # The printed-coordinate check (printed_coordinates) is planned in the same pass; these tests are about the maps.
        for name in ('due', 'apply'):
            patcher = patch(f'rockingest_engine.printed_coordinates.{name}', return_value=[])
            patcher.start(); self.addCleanup(patcher.stop)

    def test_unsettled_route_name_cannot_supply_its_parents_position(self):
        names={'climb': {'route': {'route': {'key':'route','parent_key':'cliff','parent_kind':'cliff'}}}}
        marker={'name':'Climb','kind':'place'}
        self.assertEqual(linked_maps.resolve(marker,names), 'cliff')
        self.assertIsNone(linked_maps.resolve(marker,names,eligible_subjects={'cliff'}))
        self.assertEqual(linked_maps.resolve(marker,names,eligible_subjects={'cliff','route'}), 'cliff')

    def test_unsettled_duplicate_does_not_make_the_settled_name_unique(self):
        names={'rock': {'cliff': {key:{'key':key,'parent_key':'sector'} for key in ('ready','held')}}}
        self.assertIsNone(linked_maps.resolve({'name':'Rock','kind':'place'},names,eligible_subjects={'ready'}))

    def test_branch_pass_uses_native_delivery_and_does_not_run_whole_source_repairs(self):
        version={'id':'v','source_id':'s'};eligible=frozenset({'cliff','sector'})
        with patch('rockingest_engine.publication_readiness.settled_subjects',return_value=eligible), \
             patch('rockingest_engine.source_map_figures.due',return_value=[]), \
             patch.object(linked_maps,'due',return_value=None), \
             patch.object(linked_maps,'apply',return_value=['linked']) as linked, \
             patch.object(place_positions,'dispatch_ready_calibrations'), \
             patch.object(place_positions,'derive',return_value=[]) as derive, \
             patch.object(place_positions,'retract_replaced',return_value=[]) as retract, \
             patch.object(place_positions,'pending_system_facts',return_value=[{'id':'position'}]) as pending, \
             patch.object(place_positions,'deliver') as deliver, \
             patch.object(place_positions,'withdraw_empty_sectors',side_effect=AssertionError('unfinished source')), \
             patch.object(map_access,'due',return_value=[]), \
             patch('rockingest_engine.sector_access.due',return_value=[]), \
             patch('rockingest_engine.sector_access.apply',return_value=[]), \
             patch('rockingest_engine.guide_outline.maintain_followup',return_value=None), \
             patch('rockingest_engine.book_reading.maintain_outline_regions',return_value=None) as regions, \
             patch.object(map_access,'apply',return_value=[]) as access:
            place_positions._schedule_settled_version(None,version,False)
        regions.assert_called_once_with(None,version)
        linked.assert_called_once_with(None,version,eligible_subjects=eligible)
        access.assert_called_once_with(None,version,eligible_subjects=eligible)
        derive.assert_called_once_with(None,version,preferred=['linked'],eligible_subjects=eligible)
        retract.assert_called_once_with(None,version,['linked'],eligible_subjects=eligible)
        pending.assert_called_once_with(None,'v',eligible_subjects=eligible)
        deliver.assert_called_once_with(None,version,[{'id':'position'}],'calculated map positions')

    def test_original_maps_start_before_any_climb_branch_settles(self):
        version={'id':'v','source_id':'s'};db=Mock()
        wanted={'key':'bounded-original-inventory','input':{'stage':'source_map_inventory',
                'targetPdfPage':8,'executionScope':{'configured':'retained'}}}
        with patch('rockingest_engine.publication_readiness.settled_subjects',return_value=frozenset()), \
             patch('rockingest_engine.source_map_figures.due',return_value=[wanted]), \
             patch.object(linked_maps,'due',return_value=None), \
             patch.object(map_access,'due',return_value=[]), \
             patch.object(place_positions,'dispatch_ready_calibrations'), \
             patch.object(place_positions,'add_unit',return_value='map-work') as add, \
             patch.object(place_positions,'dispatch_calibration') as dispatch, \
             patch.object(place_positions,'derive') as derive:
            place_positions._schedule_settled_version(db,version,False)
        add.assert_called_once_with(db,'v','map_calibration',wanted['key'],wanted['input'])
        dispatch.assert_called_once_with(db,'map-work')
        derive.assert_not_called()

    def test_paused_source_does_not_admit_original_map_work(self):
        with patch('rockingest_engine.publication_readiness.settled_subjects',return_value=frozenset()), \
             patch('rockingest_engine.source_map_figures.due') as due, \
             patch.object(place_positions,'dispatch_ready_calibrations'), \
             patch.object(place_positions,'add_unit') as add:
            place_positions._schedule_settled_version(Mock(),{'id':'v'},True)
        due.assert_not_called();add.assert_not_called()
