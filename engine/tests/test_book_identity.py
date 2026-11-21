"""A part of a declared book takes the book's places any other part already holds (sidecar-e7, 2026-11-21, Pedra do
Urso: sectubaraog and sectdesertos each read their own "Serra da Estrela" › "Pedra do Urso" beside pdurso's live
records). climb_assembly.book_records hands the assembler those other parts' live containers."""
import inspect
import unittest
from unittest import mock

from rockingest_engine import climb_assembly, climb_work

ME, PDURSO, DESERTOS = 'dbd77284-0000-5000-8000-000000000001', '69f772ee-0000-5000-8000-000000000002', 'f80840d3-0000-5000-8000-000000000003'


class Parts:
    def __init__(self, parts):
        self.parts = parts

    def execute(self, sql, params):
        assert 'source_guide_parts' in sql and params == (ME,)
        rows = [{'source_id': p} for p in self.parts]
        return type('Result', (), {'fetchall': lambda self: rows})()


def state(record_id, kind, name, parent, source, *, stage='DEVELOPMENT_ADVANCED', withdrawn=False, contribution=True):
    return {'record': {'id': record_id, 'kind': kind, 'name': name, 'parentId': parent, 'stage': stage, 'sources': []},
            'contributions': [{'key': f'rocksuite:{source}:{record_id}', 'withdrawn': withdrawn}] if contribution else []}


SNAPSHOTS = {
    PDURSO: {'records': [state('f5a4f7b1', 'REGION', 'Serra da Estrela', None, PDURSO),
                         state('233739f0', 'AREA', 'Pedra do Urso', 'f5a4f7b1', PDURSO),
                         state('climb-1', 'PROBLEM', 'Missanga', 'rock', PDURSO),
                         state('archived', 'SECTOR', 'Velho', '233739f0', PDURSO, stage='ARCHIVED'),
                         state('withdrawn', 'SECTOR', 'Retirado', '233739f0', PDURSO, withdrawn=True),
                         state('context-only', 'AREA', 'Outra', None, PDURSO, contribution=False)]},
    DESERTOS: {'records': [state('233739f0', 'AREA', 'Pedra do Urso', 'f5a4f7b1', DESERTOS),
                           state('s-desertos', 'SECTOR', 'Desertos', '233739f0', DESERTOS)]}}


class TheBooksOtherPartsLiveContainers(unittest.TestCase):
    def records(self, parts):
        with mock.patch.object(climb_assembly, 'cached_snapshot', side_effect=lambda source, db=None: SNAPSHOTS[source]):
            return climb_assembly.book_records(ME, db=Parts(parts))

    def test_the_containers_other_parts_hold_live_once_each(self):
        found = self.records([PDURSO, DESERTOS])
        self.assertEqual([r['id'] for r in found], ['233739f0', 'f5a4f7b1', 's-desertos'])
        self.assertEqual(next(r for r in found if r['id'] == '233739f0'),
                         {'id': '233739f0', 'kind': 'AREA', 'name': 'Pedra do Urso', 'parentId': 'f5a4f7b1', 'stage': 'DEVELOPMENT_ADVANCED'})

    def test_no_climbs_archived_withdrawn_or_merely_shown_records(self):
        ids = {r['id'] for r in self.records([PDURSO])}
        self.assertEqual(ids, {'f5a4f7b1', '233739f0'})

    def test_a_source_in_no_book_has_none(self):
        self.assertEqual(self.records([]), [])

    def test_both_assembly_paths_pass_them(self):
        self.assertIn("**({'bookRecords':book} if book else {})", inspect.getsource(climb_work._complete))
        self.assertIn("**({'bookRecords': book} if book else {})", inspect.getsource(climb_assembly))


if __name__ == '__main__':
    unittest.main()
