"""Evidence-based task ordering; pure policy, with no provider/model allowlist.

Independent outcomes, not successful transport or a model's self-rating, earn
quality credit. A source case has one vote per exact configuration. Historical
evidence decays and new models get bounded exploration, never an invented score.
"""
from datetime import datetime, timezone
import math

from climbing_ingest_worker.task_routing import configurations, configuration_key, access_checked
from climbing_ingest_worker.native_reasoning import settings_error, profile
from .db import digest

DEFAULTS = {'enabled': False, 'explorationEvery': 10, 'maxDailyExplorations': 12,
            'minIndependentCases': 8, 'minSources': 3, 'halfLifeDays': 30,
            'discoverModels': True}
AUTHORITY = {'independent_review': 1, 'validator': 2, 'human_review': 3}


def policy(value):
    raw = value.get('adaptive') or {}
    result = {**DEFAULTS, **raw}
    if set(raw) - set(DEFAULTS) or any(type(result[k]) is not bool for k in ('enabled', 'discoverModels')):
        raise ValueError('invalid_adaptive_routing_policy')
    for key, low, high in [('explorationEvery', 5, 100), ('maxDailyExplorations', 0, 100),
                           ('minIndependentCases', 8, 1000), ('minSources', 3, 100), ('halfLifeDays', 7, 180)]:
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError('invalid_adaptive_routing_policy')
    return result


def key(choice):
    return configuration_key({'provider': choice['provider'], 'access_type': choice['accessType'],
                              'endpoint': choice.get('endpoint')}, choice['model'], choice.get('reasoningSettings', {}))


def candidate_pool(configuration, task, *, vision=True):
    """Saved choices plus commissioned exact configurations on connected accounts.

    Catalog suggestions alone cannot run a task. Native vision/JSON commissioning
    is required, including for text models newly promoted to an image task.
    """
    from .provider import configured_accounts
    task_policy = configuration['routing']['tasks'][task]
    choices = list(configurations(task_policy))
    if policy(task_policy)['discoverModels']:
        for account in configuration['connections']:
            if account['access_type'] != 'subscription' or not account.get('enabled') or not account.get('credential_file'):
                continue
            for checked in (account.get('capabilities') or {}).get('verifiedConfigurations', []):
                if checked.get('nativeContract') != '2026-10-06.1' or vision and checked.get('vision') is not True:
                    continue
                choices.append({'provider': account['provider'], 'accessType': account['access_type'],
                    'endpoint': account.get('endpoint'), 'model': checked['model'],
                    'reasoningSettings': checked.get('reasoningSettings', {}), 'accountPreferences': []})
    result = []; seen = set()
    for choice in choices:
        identity = key(choice)
        if identity in seen:
            continue
        for account in configured_accounts(configuration, choice):
            caps = account.get('capabilities') or {}
            # Require positive vision proof, not an old unspecified testedModels entry.
            checked = any(c.get('model') == choice['model'] and c.get('vision') is True
                          and c.get('nativeContract') == '2026-10-06.1'
                          and c.get('reasoningSettings', {}) == choice.get('reasoningSettings', {})
                          for c in caps.get('verifiedConfigurations', [])) if vision else access_checked(
                              account, choice['model'], choice.get('reasoningSettings', {}), False)
            entry = next((v for v in caps.get('modelCatalog', {}).get('entries', [])
                          if v['model'] == choice['model']), {})
            if not checked or settings_error(account['provider'], choice['model'], account['access_type'],
                                              entry, choice.get('reasoningSettings', {})):
                continue
            if vision and ('image' not in entry.get('inputModalities', ['image'])
                           or profile(account['provider'], choice['model']).get('vision') is False):
                continue
            result.append(choice); seen.add(identity); break
    return sorted(result, key=lambda c: c['accessType'] != 'subscription')


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value


def statistics(evidence, config, now=None):
    now = now or datetime.now(timezone.utc)
    facets = {}; operations = {}
    for row in evidence:
        k = row['configuration_key']; case = (k, row['case_key'])
        when = timestamp(row['observed_at'])
        if when > now:  # Broken/future clocks must not create extra weight.
            continue
        if row['kind'] == 'execution':
            operations.setdefault(k, []).append(row)
            continue
        if row['kind'] not in AUTHORITY or type(row.get('passed')) is not bool:
            continue
        rank = (AUTHORITY[row['kind']], when, not row['passed'])
        facet=(*case,row.get('details',{}).get('facetKey','answer'))
        if facet not in facets or rank > facets[facet][0]:
            facets[facet] = rank, row
    # Several fact decisions from one answer are one independent case. An
    # approval of one fact cannot erase a rejection of another fact in it.
    cases={}
    for (k,case,_),(_,row) in facets.items():
        cases.setdefault((k,case),[]).append(row)
    result = {}
    for (k, _), rows in cases.items():
        failed=[r for r in rows if not r['passed']]
        row=max(failed or rows,key=lambda r:timestamp(r['observed_at']))
        stats = result.setdefault(k, {'cases': 0, 'passed': 0, 'failed': 0, 'sources': set(),
                                     'weight': 0., 'successWeight': 0.})
        age = (now - timestamp(row['observed_at'])).total_seconds() / 86400
        weight = 2 ** (-age / config['halfLifeDays'])
        stats['cases'] += 1; stats['passed' if row['passed'] else 'failed'] += 1
        if row.get('source_key'):
            stats['sources'].add(row['source_key'])
        stats['weight'] += weight; stats['successWeight'] += weight * row['passed']
    for k in set(result) | set(operations):
        stats = result.setdefault(k, {'cases': 0, 'passed': 0, 'failed': 0, 'sources': set(),
                                     'weight': 0., 'successWeight': 0.})
        stats['sources'] = len(stats['sources'])
        a = 2 + stats['successWeight']; b = 2 + stats['weight'] - stats['successWeight']
        stats['mean'] = a / (a + b)
        stats['lower'] = max(0, stats['mean'] - 1.645 * math.sqrt(a*b/((a+b)**2*(a+b+1))))
        stats['qualified'] = (stats['weight'] >= config['minIndependentCases']
                              and stats['sources'] >= config['minSources'])
        rows = operations.get(k, [])
        stats['completedCalls'] = sum(r.get('passed') is True for r in rows)
        stats['otherCalls'] = sum(r.get('passed') is not True for r in rows)
        times = [r['details']['seconds'] for r in rows if r.get('passed') is True
                 and isinstance(r.get('details', {}).get('seconds'), (int, float))]
        stats['meanSeconds'] = sum(times)/len(times) if times else None
    return result


def experiment(order, stats, work_id, config, *, attempt=0, route_offset=0, used=0):
    if (len(order) < 2 or attempt or route_offset or used >= config['maxDailyExplorations']
            or int(digest(str(work_id))[:16], 16) % config['explorationEvery']):
        return None
    # Under-tested contenders get their turn. A stable work hash breaks ties;
    # replays cannot change their assigned experiment.
    return min(order[1:], key=lambda k: (stats.get(k, {}).get('weight', 0), digest([work_id, k])))
