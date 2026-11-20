"""A book is what a person declares it to be; the latest declaration standing for a source decides."""
import unittest
from unittest.mock import patch

from rockingest_engine import source_books as books

A, B, C, D = ('aaaaaaaa-0000-0000-0000-000000000001', 'bbbbbbbb-0000-0000-0000-000000000002',
              'cccccccc-0000-0000-0000-000000000003', 'dddddddd-0000-0000-0000-000000000004')


class Rows(list):
    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class Db:
    def __init__(self, declarations=(), sources=(A, B, C, D)):
        self.declarations, self.sources = list(declarations), list(sources)

    def execute(self, sql, params=None):
        if 'FROM audit' in sql:
            return Rows({'details': d, 'created_at': i} for i, d in enumerate(self.declarations))
        if 'starts_with' in sql:
            return Rows({'id': s} for s in self.sources if s.startswith(params[0]))
        if 'display_name' in sql:
            return Rows({'id': s, 'display_name': 'guide ' + s[0]} for s in params[0])
        return Rows([])


class Declared(unittest.TestCase):
    def test_siblings_are_the_other_sources_of_the_same_declared_book(self):
        db = Db([{'bookId': 'sintra', 'sourceIds': [A, B, C]}])
        self.assertEqual(books.siblings(db, A), [B, C])
        self.assertEqual(books.siblings(db, D), [], 'an undeclared source shares with none')

    def test_a_source_declared_again_belongs_to_its_latest_book_only(self):
        db = Db([{'bookId': 'sintra', 'sourceIds': [A, B, C]}, {'bookId': 'earlier-edition', 'sourceIds': [C, D]}])
        self.assertEqual(books.siblings(db, A), [B])
        self.assertEqual(books.siblings(db, C), [D])

    def test_a_declaration_is_previewed_resolved_and_audited_only_when_applied(self):
        with patch('rockingest_engine.db.audit') as audit:
            preview = books.declare(Db(), 'sintra', ['aaaaaaaa', 'bbbbbbbb'], 'user via e7', 'request-1')
            audit.assert_not_called()
            self.assertEqual([s['id'] for s in preview['sources']], [A, B])
            books.declare(Db(), 'sintra', ['aaaaaaaa', 'bbbbbbbb'], 'user via e7', 'request-1', apply=True)
        self.assertEqual(audit.call_args.args[2:4], (books.DECLARED, books.RESOURCE))
        self.assertEqual(audit.call_args.args[4]['sourceIds'], [A, B])

    def test_an_unknown_short_or_single_source_or_a_missing_requester_is_refused(self):
        for prefixes, error in ((['aaaa'], 'too_short'), (['eeeeeeee'], 'unknown'), (['aaaaaaaa'], 'needs_two')):
            with self.assertRaisesRegex(ValueError, error):
                books.declare(Db(), 'sintra', prefixes, 'user', 'r')
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            books.declare(Db(), 'sintra', ['aaaaaaaa', 'bbbbbbbb'], '', 'r')


if __name__ == '__main__':
    unittest.main()
