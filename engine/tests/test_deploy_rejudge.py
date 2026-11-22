"""A deploy that changes how climbs are judged asks its guard-held climbs again, once and paced (sidecar-e7, 2026-11-21:
pdurso's 63 stale holds after 16h, the 99 woken by hand, ~929 climbs on book-region map statements train 18 no longer asks)."""
import datetime
import inspect
import unittest
from unittest import mock

from rockingest_engine import climb_work, deploy_rejudge as dr

T0 = datetime.datetime(2026, 11, 22, 8, 0, tzinfo=datetime.timezone.utc)


class Store:
    """The audit rows and climb_work rows the module reads, answered by query shape."""

    def __init__(self, climbs):
        self.audits = []
        self.climbs = climbs  # work -> dict(state, generation, completed_generation, updated_at, reasons, climb, version)

    def audit(self, _db, _actor, action, resource, details):
        self.audits.append({'id': len(self.audits) + 1, 'action': action, 'resource': resource, 'details': details})

    def execute(self, sql, params=()):
        rows = self.rows(sql, params)
        return type('Result', (), {'fetchone': lambda self: rows[0] if rows else None, 'fetchall': lambda self: rows})()

    def rows(self, sql, params):
        import json
        if 'SELECT now()' in sql:
            return [{'t': T0}]
        if 'FROM audit' in sql and 'action=ANY' in sql:
            mark = json.loads(params[2])
            return [{'action': a['action'], 'details': a['details']} for a in self.audits
                    if a['action'] in params[1] and a['details'].get('marker') == mark]
        if 'FROM audit' in sql:
            found = [a for a in self.audits if a['action'] == params[1]]
            return [{'details': found[-1]['details']}] if found else []
        guard = set(dr.GUARD_REASONS)
        if 'ORDER BY w.id LIMIT' in sql and 'w.id=ANY' not in sql:  # the wave
            return [{'work': w, 'climb': c['climb'], 'version': c['version'], 'reasons': sorted(set(c['reasons']) & guard)}
                    for w, c in sorted(self.climbs.items())
                    if c['state'] == 'blocked' and c['completed_generation'] >= c['generation'] and set(c['reasons']) & guard]
        if 'w.updated_at<' in sql:  # due
            ids, before, _reasons, limit = params
            return [{'work': w, 'climb': c['climb'], 'version': c['version']} for w, c in sorted(self.climbs.items())
                    if w in ids and c['state'] == 'blocked' and c['completed_generation'] >= c['generation']
                    and c['updated_at'] < datetime.datetime.fromisoformat(before) and set(c['reasons']) & guard][:limit]
        if 'w.updated_at>=' in sql:  # finish
            before, ids = params
            return [{'work': w, 'state': c['state'], 'generation': c['generation'], 'completed_generation': c['completed_generation'],
                     'judged': c['updated_at'] >= datetime.datetime.fromisoformat(before), 'reasons': c['reasons']}
                    for w, c in sorted(self.climbs.items()) if w in ids]
        raise AssertionError('unexpected query: ' + sql[:80])


def climb(state='blocked', reasons=('container_map_assessment_pending',), judged=T0 - datetime.timedelta(hours=1)):
    return {'state': state, 'generation': 3, 'completed_generation': 3, 'updated_at': judged, 'reasons': list(reasons),
            'climb': 'climb', 'version': 'version'}


class ADeployAsksItsGuardHeldClimbsAgain(unittest.TestCase):
    def setUp(self):
        dr._STATE.update(bundle=None, last=None, paused=None, clear_since=None)
        self.clock = [1000.0]
        self.asked = []

    def run_pass(self, store, *, mark=None, pressure=(0.0, 0)):
        def request(db, version, climb_id=None):
            self.asked.append(climb_id)
            for w, c in store.climbs.items():
                if c['climb'] == climb_id and c['completed_generation'] >= c['generation'] and c['updated_at'] < T0:
                    c['generation'] += 1
                    c['updated_at'] = T0 + datetime.timedelta(seconds=1)
                    break
        with mock.patch.object(dr, 'audit', store.audit), mock.patch.object(dr, 'marker', return_value=mark or {'bundleSha256': 'b1', 'recipe': 'r', 'rulesVersion': None}), \
                mock.patch('rockingest_engine.climb_assembly.request', side_effect=request):
            return dr.maintain(store, clock=lambda: self.clock[0], pressure=lambda: pressure)

    def store(self, n=8):
        s = Store({f'w{i}': {**climb(), 'climb': f'c{i}'} for i in range(n)})
        s.climbs['other'] = {**climb(reasons=('unfinished_media',)), 'climb': 'cx'}
        return s

    def test_one_wave_per_marker_with_only_guard_held_climbs(self):
        s = self.store()
        self.run_pass(s)
        started = [a for a in s.audits if a['action'] == dr.STARTED]
        self.assertEqual(len(started), 1)
        self.assertEqual(sorted(started[0]['details']['climbs']), [f'w{i}' for i in range(8)])
        self.clock[0] += 3600
        self.run_pass(s)
        self.assertEqual(len([a for a in s.audits if a['action'] == dr.STARTED]), 1, 'the same marker opens no second wave')

    def test_paced_at_most_three_a_minute(self):
        s = self.store()
        self.run_pass(s)
        self.assertEqual(len(self.asked), dr.PER_MINUTE)
        self.clock[0] += 10
        self.run_pass(s)
        self.assertEqual(len(self.asked), dr.PER_MINUTE, '10 s later: none')
        self.clock[0] += 50
        self.run_pass(s)
        self.assertEqual(len(self.asked), 2 * dr.PER_MINUTE, 'a minute later: three more')

    def test_never_while_the_io_guard_holds(self):
        s = self.store()
        self.run_pass(s, pressure=(8.5, 0))
        self.assertEqual(self.asked, [])
        self.run_pass(s, pressure=(1.0, 2))
        self.assertEqual(self.asked, [], 'a streak still holds')

    def test_a_pause_is_audited_once_and_resumes_only_after_five_clear_minutes(self):
        s = self.store()
        self.run_pass(s, pressure=(8.5, 0))
        self.clock[0] += 60
        self.run_pass(s, pressure=(6.0, 1))
        self.assertEqual([a['action'] for a in s.audits if a['action'] in (dr.PAUSED, dr.RESUMED)], [dr.PAUSED])
        self.clock[0] += 60
        self.run_pass(s)
        self.clock[0] += dr.RESUME_CLEAR_SECONDS - 1
        self.run_pass(s)
        self.assertEqual(self.asked, [], 'not before five clear minutes')
        self.clock[0] += 1
        self.run_pass(s)
        self.assertEqual(len(self.asked), dr.PER_MINUTE)
        self.assertEqual([a['action'] for a in s.audits if a['action'] in (dr.PAUSED, dr.RESUMED)], [dr.PAUSED, dr.RESUMED])

    def test_pressure_during_the_clear_minutes_restarts_them(self):
        s = self.store()
        self.run_pass(s, pressure=(8.5, 0))
        self.clock[0] += 200
        self.run_pass(s)
        self.clock[0] += 10
        self.run_pass(s, pressure=(5.5, 0))
        self.clock[0] += dr.RESUME_CLEAR_SECONDS - 10
        self.run_pass(s)
        self.assertEqual(self.asked, [], 'the clear minutes start again after new pressure')

    def test_switched_off_does_nothing(self):
        s = self.store()
        s.audit(None, None, dr.SWITCH, dr.RESOURCE, {'enabled': False})
        self.assertIsNone(self.run_pass(s))
        self.assertEqual((self.asked, [a for a in s.audits if a['action'] == dr.STARTED]), ([], []))

    def test_closes_with_what_it_released_and_what_still_waits(self):
        s = self.store(3)
        for _ in range(3):
            self.run_pass(s)
            self.clock[0] += 60
        self.assertEqual(sorted(self.asked), ['c0', 'c1', 'c2'])
        # judged again: one released, one blocked by something else, one still on the same guard
        for w, state, reasons in (('w0', 'imported', []), ('w1', 'blocked', ['sector_access_incomplete']),
                                  ('w2', 'blocked', ['container_map_assessment_pending'])):
            s.climbs[w].update(completed_generation=s.climbs[w]['generation'], state=state, reasons=reasons)
        result = self.run_pass(s)
        self.assertEqual({k: result[k] for k in ('climbs', 'released', 'nextBlocker', 'stillSameReason')},
                         {'climbs': 3, 'released': 1, 'nextBlocker': 1, 'stillSameReason': 1})
        self.assertEqual(len([a for a in s.audits if a['action'] == dr.FINISHED]), 1)
        self.assertIsNone(self.run_pass(s), 'a finished wave does nothing more')

    def test_not_closed_while_asked_climbs_are_unjudged(self):
        s = self.store(2)
        self.run_pass(s)
        self.assertIsNone(dr.finish_if_done(s, next(a['details'] for a in s.audits if a['action'] == dr.STARTED)))

    def test_a_new_marker_opens_a_new_wave(self):
        s = self.store(2)
        self.run_pass(s)
        self.run_pass(s, mark={'bundleSha256': 'b2', 'recipe': 'r', 'rulesVersion': None})
        started = [a for a in s.audits if a['action'] == dr.STARTED]
        self.assertEqual(len(started), 2)
        self.assertEqual(started[1]['details']['previousMarker']['bundleSha256'], 'b1')

    def test_run_from_climb_maintenance(self):
        self.assertIn("guarded(db, 'deploy_rejudge', rejudge_after_deploy)", inspect.getsource(climb_work.maintain))


if __name__ == '__main__':
    unittest.main()
