"""Defense in depth for existing keys: a revision that drops a key its base carried, unasked, is never written (19b′).

2026-11-22 census: 24 production repairs had re-emitted keyed problems without their existingKey (Dinossauros d19bac78
11, Vivendas 51389826 7, Obélix eb865742 4, Penoita e7fa296d 2), besides the supervised Penoita b1ccd3a3 (p9-p11).
knowledge.apply_patch now carries the keys; this guard catches any other path into the revision writer.
"""
import inspect
import unittest

from rockingest_engine import interpretation, knowledge as k


def graph(*entities):
    return {'entities': [{'id': i, 'kind': kind, 'parentId': parent, 'existingKey': key} for i, kind, parent, key in entities]}


BASE = graph(('s1', 'sector', 'a1', 'sector-key'), ('b1', 'boulder', None, 'boulder-key'), ('p9', 'problem', 'b1', 'eec1bb5e'),
             ('p10', 'problem', 'b1', '2eff9258'))


class DroppedKeys(unittest.TestCase):
    def test_the_re_parent_shape_that_cleared_p9_and_p10_is_caught(self):
        after = graph(('s1', 'sector', 'a1', 'sector-key'), ('b1', 'boulder', 's1', 'boulder-key'), ('p9', 'problem', 'b1', None),
                      ('p10', 'problem', 'b1', None))
        findings = [{'target': 'entity:b1', 'property': 'parentId', 'code': 'containment'}]
        self.assertEqual(k.dropped_keys(BASE, after, findings), ['p10', 'p9'])

    def test_an_identity_finding_on_the_entity_lets_its_key_change_or_clear(self):
        after = graph(('s1', 'sector', 'a1', 'sector-key'), ('b1', 'boulder', None, 'boulder-key'), ('p9', 'problem', 'b1', None),
                      ('p10', 'problem', 'b1', '2eff9258'))
        self.assertEqual(k.dropped_keys(BASE, after, [{'target': 'entity:p9', 'property': 'existingKey', 'code': 'identity'}]), [])

    def test_kept_keys_new_entities_and_removals_are_not_drops(self):
        after = graph(('s1', 'sector', 'a1', 'sector-key'), ('b1', 'boulder', 's1', 'boulder-key'), ('p9', 'problem', 'b1', 'eec1bb5e'),
                      ('p99', 'problem', 'b1', None))
        self.assertEqual(k.dropped_keys(BASE, after), [])

    def test_apply_patch_and_the_guard_agree_on_what_was_asked(self):
        source = inspect.getsource(k.dropped_keys)
        self.assertIn('identity_targets(findings)', source)


class TheRevisionWriter(unittest.TestCase):
    def test_the_guard_runs_before_any_revision_is_written_and_holds_the_root(self):
        source = inspect.getsource(interpretation.commit)
        guard = source.index("dropped=k.dropped_keys(previous,graph,data.get('findings',[]))")
        self.assertLess(guard, source.index("revision=stable_id(row['id'],unit['id'],'revision')"))
        self.assertIn("block(db,row,unit,'existing_key_dropped',{'entities':dropped,'baseRevision':data['revisionId']})", source)


if __name__ == '__main__':
    unittest.main()
