import unittest

from rockingest_engine.name_notes import split_name_notes


class NameNotes(unittest.TestCase):
    """Penoita, 2026-11-10: the problem table prints notes after names; the map copies print the bare names."""
    def check(self, printed, name, notes):
        clean, found = split_name_notes(printed)
        self.assertEqual((clean, [(n['printed'], n['characteristic']) for n in found]), (name, notes))

    def test_a_sit_start_note_leaves_the_name(self):
        self.check('Tou a ver CS', 'Tou a ver', [('CS', 'SIT_START')])
        self.check('Desequilíbrio Mitrado CS', 'Desequilíbrio Mitrado', [('CS', 'SIT_START')])
        self.check('Passagem (SS)', 'Passagem', [('SS', 'SIT_START')])

    def test_several_notes_split_in_printed_order(self):
        self.check('Atrasado eu Desc. CS', 'Atrasado eu', [('Desc.', None), ('CS', 'SIT_START')])
        self.check('Sai da Toca (trav)', 'Sai da Toca', [('trav', 'TRAVERSE')])

    def test_desc_is_an_unknown_placeholder_not_a_descent(self):
        _, found = split_name_notes('Atrasado eu Desc. CS')
        self.assertEqual(found[0]['meaning'], 'unknown (desconhecido)')
        self.assertIsNone(found[0]['characteristic'])
        _, found = split_name_notes('Passagem (descida)')
        self.assertEqual(found[0]['meaning'], 'descent')

    def test_a_trailing_full_stop_is_punctuation(self):
        self.check('Liga dos Últimos.', 'Liga dos Últimos', [])
        self.check('N.A.T.O.', 'N.A.T.O.', [])                       # an acronym keeps its dots
        self.check('V.N.S.', 'V.N.S.', [])
        self.check('Camaron está vivo … ooouuu….', 'Camaron está vivo … ooouuu….', [])
        self.check('CAMARON ESTÁ VIVO...00OUUU...', 'CAMARON ESTÁ VIVO...00OUUU...', [])

    def test_names_that_only_look_like_notes_stay_whole(self):
        self.check('Abre as portas meu amor', 'Abre as portas meu amor', [])
        self.check('Os verdes', 'Os verdes', [])
        self.check('Extrema direita', 'Extrema direita', [])   # "direita" is the name, not a variant note
        self.check('Sentado', 'Sentado', [])                   # a name is never only notes
        self.check('Ficou sentado', 'Ficou sentado', [])       # a name word, unless bracketed
        self.check('Ficou (sentado)', 'Ficou', [('sentado', 'SIT_START')])
        self.check('CS', 'CS', [])
        self.check('Bloco de esquerda CS', 'Bloco de esquerda', [('CS', 'SIT_START')])
        self.check('Problem 11', 'Problem 11', [])
        self.check(None, None, [])
