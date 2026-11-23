"""The Sources row says what a source gave and what is on its way, as climbs (user, 2026-11-21: Sources is organised around
climbs, facts are evidence). Counts only, grouped by the reason's code; the web words them."""
import inspect
import unittest

from rockingest_engine import climb_reporting, views


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeDb:
    """Answers each statement by what it reads, so the test does not depend on their order."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        for needle, rows in self.answers:
            if needle in sql:
                return Result(rows)
        raise AssertionError('unexpected statement: ' + sql[:80])


def db(owner):
    return FakeDb([
        ('FROM climb_reconciliation', owner),
        ('FROM climb_inventories', [{'n': 260}]),
        ("count(*) FILTER(WHERE state IN ('pending','running','waiting','blocked')) open", [{'open': 46, 'failed': 1}]),
        ('FROM climb_outbox', [{'n': 3, 'failed': 1}]),
        ('GROUP BY 1', [{'code': 'awaiting_unverified_marking', 'n': 20}, {'code': 'source_definition_pending', 'n': 18},
                        {'code': 'running', 'n': 8}]),
        ('FROM climb_proposals', [{'n': 0}]),
    ])


class ClimbRowSummary(unittest.TestCase):
    def test_rock_label_findings_are_a_separate_nonblocking_operator_projection(self):
        fake = FakeDb([('FROM climb_work_findings WHERE version_id', [{
            'climb_id': 'climb-1', 'record_id': 'rock-1', 'name': 'Pie Face',
            'code': 'rock_printed_label_conflict', 'labels': ['L', 'N']}, {
            'climb_id': 'climb-2', 'record_id': 'rock-1', 'name': 'Pie Face',
            'code': 'rock_printed_label_conflict', 'labels': ['L', 'N']}])])
        self.assertEqual(climb_reporting.rock_label_findings(fake, 'version-1'), [{
            'climbId': 'climb-1', 'recordId': 'rock-1', 'name': 'Pie Face',
            'code': 'rock_printed_label_conflict', 'labels': ['L', 'N']}])
        sql, params = fake.calls[0]
        self.assertIn('WHERE version_id=%s', sql)
        self.assertIn('DISTINCT ON (record_id)', sql)
        self.assertIn('LIMIT 25', sql)
        self.assertNotIn('climb_assemblies', sql)
        self.assertEqual(params, ('version-1',))
        self.assertIn("'findings':rock_label_findings(db,version_id)", inspect.getsource(climb_reporting.summary))

    def test_current_findings_write_only_on_change_and_clear_when_resolved(self):
        class FindingsDb:
            def __init__(self):self.rows=[];self.writes=[]
            def execute(self,sql,params):
                if sql.startswith('SELECT version_id,climb_id'):
                    return Result(self.rows)
                self.writes.append(sql.split()[0])
                if sql.startswith('DELETE'):self.rows=[]
                else:self.rows.append({'version_id':params[1],'climb_id':params[2],
                    'record_id':params[3],'code':params[4],'name':params[5],'labels':params[6].obj})
                return Result([])
        fake=FindingsDb();finding={'recordId':'rock-1','code':'rock_printed_label_conflict',
            'name':'Pie Face','labels':['L','N']}
        self.assertFalse(climb_reporting.sync_rock_label_findings(fake,'work-1','version-1','climb-1',[]))
        self.assertEqual(fake.writes,[])
        self.assertTrue(climb_reporting.sync_rock_label_findings(fake,'work-1','version-1','climb-1',[finding]))
        self.assertEqual(fake.writes,['INSERT'])
        self.assertFalse(climb_reporting.sync_rock_label_findings(fake,'work-1','version-1','climb-1',[finding]))
        self.assertEqual(fake.writes,['INSERT'])
        self.assertTrue(climb_reporting.sync_rock_label_findings(fake,'work-1','version-1','climb-1',[]))
        self.assertEqual(fake.writes,['INSERT','DELETE'])

    def test_a_row_counts_what_rockSuite_holds_what_is_on_its_way_and_why(self):
        fake = db([{'inventory': [{'id': 'a', 'complete': True}, {'id': 'b', 'complete': True}, {'id': 'c', 'complete': False}]}])
        self.assertEqual(climb_reporting.row_summary(fake, 'source', 'version'), {
            'listed': 260, 'imported': 3, 'complete': 2, 'open': 46, 'delivering': 3, 'failed': 2, 'awaitingReview': 0,
            'reasons': [{'code': 'awaiting_unverified_marking', 'count': 20}, {'code': 'source_definition_pending', 'count': 18},
                        {'code': 'running', 'count': 8}]})
        grouped = next(sql for sql, _ in fake.calls if 'GROUP BY 1' in sql)
        self.assertIn("split_part(coalesce(blocker->>0,'unfinished_requirements'),':',1)", grouped, 'the code, never its ids')

    def test_a_source_the_owner_has_not_reconciled_has_no_imported_count_yet(self):
        summary = climb_reporting.row_summary(db([]), 'source', 'version')
        self.assertEqual((summary['imported'], summary['complete']), (None, None))

    def test_the_row_reads_it_only_when_asked_and_the_warm_rows_ask(self):
        row = inspect.getsource(views.source_row)
        self.assertIn('if climb_details:', row)
        self.assertIn("progress['climbs'] = row_summary(db, source['id'], version['id'])", row)
        self.assertIn('climb_details=True', inspect.getsource(views.warm_overview))
        self.assertIn('FROM climb_work WHERE version_id=v.id', inspect.getsource(views.source_fingerprint_parts), 'climb work refreshes the row')
        self.assertIn("result['operationMode'] = operation_mode(db)", inspect.getsource(views.overview), 'the list knows the mode')


if __name__ == '__main__':
    unittest.main()
