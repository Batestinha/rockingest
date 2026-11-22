"""The structural contract check knows the version's identities the graph reuses, as the response checks do (Penoita
b1ccd3a3, 2026-11-22: a person's binding p9/p10/p11 → eec1bb5e/2eff9258/39700960 was refused as an unknown existing
identity because the root's stored packet did not select them; a repair cleared the keys to satisfy that, and the review
asked for them again)."""
import json
import unittest
from unittest import mock

from rockingest_engine import interpretation, knowledge as k

VERSION = 'bc1cef47-0000-5000-8000-000000000001'
ROOT = {'id': 'b1ccd3a3-0ba4-5b8a-bbf9-cc094c4841e1', 'version_id': VERSION, 'revision_id': 'bf087724-0000-5000-8000-000000000002',
        'evidence_blob': 'blob', 'state': 'complete'}
BOUND = {'eec1bb5e-0000-5000-8000-000000000009': 'Chicken Wings', '2eff9258-0000-5000-8000-000000000010': 'Ovos de Pato'}
GRAPH = {'entities': [{'id': 'p9', 'existingKey': 'eec1bb5e-0000-5000-8000-000000000009'},
                      {'id': 'p10', 'existingKey': '2eff9258-0000-5000-8000-000000000010'}, {'id': 'p1', 'existingKey': None}]}
STORED = {'identities': [], 'anchors': [], 'targets': []}


class Db:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        rows = []
        if 'FROM interpretation_units i WHERE i.version_id' in sql:
            rows = [ROOT]
        elif 'FROM entities' in sql and 'key=ANY' in sql:
            rows = [{'key': key, 'kind': 'problem', 'name': name, 'label': '', 'parent_key': None, 'path': ['problem:' + name.lower()],
                     'citation': {'pageId': 'p40', 'pageNumber': 40}} for key, name in BOUND.items() if key in params[1]]
        return type('R', (), {'fetchall': lambda s: rows, 'fetchone': lambda s: rows[0] if rows else None})()


class TheContractCheckKnowsTheReusedIdentities(unittest.TestCase):
    def test_bound_keys_outside_the_stored_selection_are_supplied_to_the_validator(self):
        seen = {}

        def validate(graph, bundle):
            seen['keys'] = sorted(i['key'] for i in bundle.get('identities', []))
            return []
        with mock.patch.object(interpretation, 'graph_for', return_value=GRAPH), \
                mock.patch.object(interpretation.blobs, 'read', return_value=json.dumps(STORED).encode()), \
                mock.patch.object(k, 'validate', side_effect=validate), \
                mock.patch.object(interpretation, 'audit'):
            interpretation.refresh_contract(Db(), VERSION)
        self.assertEqual(seen['keys'], sorted(BOUND))

    def test_a_key_the_version_does_not_hold_is_still_not_supplied(self):
        graph = {'entities': [{'id': 'p9', 'existingKey': 'ffffffff-0000-5000-8000-00000000dead'}]}
        packet = interpretation.resolve_existing_references(Db(), VERSION, STORED, graph)
        self.assertEqual(packet['identities'], [], 'an invented key stays unknown, and the validator still refuses it')

    def test_the_review_preflight_judges_keys_against_the_version_and_shows_the_handoff_selection(self):
        import inspect
        from rockingest_engine import review_preflight
        source = inspect.getsource(interpretation.refresh_pending_handoffs)
        resolved = source.index("validation=resolve_existing_references(db,row['version_id'],refreshed,graph)")
        self.assertLess(resolved, source.index('mechanical=preflight_findings(unit,graph,validation)'))
        self.assertIn('repair_before_review(db,row,refreshed,graph,mechanical,unit,validation=validation)', source)
        start = inspect.getsource(review_preflight.start)
        self.assertIn('k.validate(graph,validation)', start)
        self.assertIn("findings(previous,json.loads(blobs.read(native['parent_graph'])),validation)", start)
        self.assertIn('queue_repair(db,row,packet,graph', start, 'the repair is still shown the handoff selection')

    def test_a_completed_review_validates_existing_keys_against_the_version(self):
        # The third path (b1ccd3a3, 2026-11-22 03:51, after 19a″): commit re-validated the reviewed graph against the
        # stored packet and re-raised the bound p9/p10/p11 as unknown, so the next repair could clear them again.
        import inspect, re
        source = inspect.getsource(interpretation.commit)
        self.assertIn("structural=k.validate(previous,resolve_existing_references(db,row['version_id'],canonical_packet,previous))", source)
        self.assertIn("k.validate(previous,resolve_existing_references(db,row['version_id'],live,previous))", source)
        self.assertIsNone(re.search(r"k\.validate\(previous,(canonical_packet|live)\)", source), 'no completion validates against the stored packet alone')

    def test_resolved_before_it_is_validated(self):
        import inspect
        source = inspect.getsource(interpretation.refresh_contract)
        self.assertLess(source.index('resolve_existing_references(db'), source.index('issues=k.validate('))


if __name__ == '__main__':
    unittest.main()
