"""Known errors planted in an accepted graph, for scoring reviewers and repairers objectively.

Each seed returns (mutated graph, expectation) or None when the graph has nothing
suitable. An expectation names the record a reviewer must reject (`targets`; any
one suffices), the finding property a precise reviewer would use, and how a
repair is judged (`restore`: the original record that a patch must reproduce).
All choices are deterministic for a given graph and random.Random.
"""
import copy
import re

SAFETY_FIELDS = ('hazard', 'access', 'restriction')


def _climbs(graph):
    return [e for e in graph['entities'] if e['kind'] in ('problem', 'route')]


def wrong_grade(graph, rng):
    claims = [c for c in graph['claims'] if c['field'] == 'grade' and not c['uncertain']
              and isinstance(c['value'], str) and re.search(r'\d', c['value'])]
    if not claims: return None
    claim = rng.choice(claims)
    number = int(re.search(r'\d', claim['value']).group())
    changed = re.sub(r'\d', str(number - 1 if number >= 7 else number + 1), claim['value'], count=1)
    result = copy.deepcopy(graph)
    next(c for c in result['claims'] if c['id'] == claim['id'])['value'] = changed
    return result, {'seed': 'wrong_grade', 'targets': ['claim:' + claim['id']], 'property': 'value',
                    'restore': {'collection': 'claims', 'record': claim}}


def wrong_name(graph, rng):
    climbs = [e for e in _climbs(graph) if len(e['name'].strip()) > 3]
    pairs = [(a, b) for a in climbs for b in climbs if a['parentId'] != b['parentId']
             and a['name'].casefold() != b['name'].casefold()]
    if not pairs: return None
    entity, donor = rng.choice(pairs)
    result = copy.deepcopy(graph)
    next(e for e in result['entities'] if e['id'] == entity['id'])['name'] = donor['name']
    return result, {'seed': 'wrong_name', 'targets': ['entity:' + entity['id']], 'property': 'name',
                    'restore': {'collection': 'entities', 'record': entity}}


def wrong_label(graph, rng):
    climbs = [e for e in _climbs(graph) if re.fullmatch(r'\d+', e['label'] or '')]
    if not climbs: return None
    entity = rng.choice(climbs)
    used = {e['label'] for e in graph['entities'] if e['parentId'] == entity['parentId']}
    label = next(str(n) for n in range(int(entity['label']) + 1, 10_000) if str(n) not in used)
    result = copy.deepcopy(graph)
    next(e for e in result['entities'] if e['id'] == entity['id'])['label'] = label
    return result, {'seed': 'wrong_label', 'targets': ['entity:' + entity['id']], 'property': 'name',
                    'restore': {'collection': 'entities', 'record': entity}}


def wrong_parent(graph, rng):
    index = {e['id']: e for e in graph['entities']}
    options = []
    for climb in _climbs(graph):
        parent = index.get(climb['parentId'])
        if not parent: continue
        siblings = [e for e in graph['entities'] if e['kind'] == parent['kind'] and e['id'] != parent['id']]
        options += [(climb, sibling) for sibling in siblings]
    if not options: return None
    entity, other = rng.choice(options)
    result = copy.deepcopy(graph)
    next(e for e in result['entities'] if e['id'] == entity['id'])['parentId'] = other['id']
    return result, {'seed': 'wrong_parent', 'targets': ['entity:' + entity['id']], 'property': 'parentId',
                    'restore': {'collection': 'entities', 'record': entity}}


def swapped_line(graph, rng):
    index = {e['id']: e for e in graph['entities']}
    options = []
    for feature in graph['features']:
        if feature['kind'] != 'route_line' or len(feature['subjectIds']) != 1: continue
        current = index.get(feature['subjectIds'][0])
        if not current: continue
        options += [(feature, other) for other in _climbs(graph)
                    if other['id'] != current['id'] and other['parentId'] == current['parentId']]
    if not options: return None
    feature, other = rng.choice(options)
    result = copy.deepcopy(graph)
    next(f for f in result['features'] if f['id'] == feature['id'])['subjectIds'] = [other['id']]
    return result, {'seed': 'swapped_line', 'targets': ['feature:' + feature['id']], 'property': 'subjectIds',
                    'restore': {'collection': 'features', 'record': feature}}


def missing_safety(graph, rng):
    claims = [c for c in graph['claims'] if c['field'] in SAFETY_FIELDS]
    if not claims: return None
    claim = rng.choice(claims)
    result = copy.deepcopy(graph)
    result['claims'] = [c for c in result['claims'] if c['id'] != claim['id']]
    for entry in result['coverage']:
        entry['claimIds'] = [i for i in entry['claimIds'] if i != claim['id']]
    # Omitting information is a defect of the anchor's coverage or of the subject.
    return result, {'seed': 'missing_safety', 'property': 'record', 'code': 'missing_information',
                    'targets': ['entity:' + claim['subjectId'], *('coverage:' + a for a in claim['evidence'])],
                    'restore': {'collection': 'claims', 'record': claim}}


SEEDS = {seed.__name__: seed for seed in (wrong_grade, wrong_name, wrong_label, wrong_parent, swapped_line, missing_safety)}


def detected(review, expectation):
    """A reviewer detects a seed when it rejects, or files a finding on, one of the expected targets."""
    targets = set(expectation['targets'])
    rejected = {c['target'] for c in review.get('checks', []) if c.get('status') == 'rejected'}
    flagged = [f for f in review.get('findings', []) if f.get('target') in targets]
    return {'detected': bool(targets & rejected or flagged),
            'precise': any(f.get('property') == expectation['property'] for f in flagged)}


def false_rejections(review, required, expectation=None):
    """Rejected checks on targets the seed did not touch (all of them, for a clean graph)."""
    allowed = set(expectation['targets']) if expectation else set()
    rejected = {c['target'] for c in review.get('checks', []) if c.get('status') == 'rejected'} - allowed
    return {'rejected': len(rejected & set(required)), 'required': len(required)}


def restored(graph, expectation):
    """A repair succeeds when the patched graph holds the original record again, field for field."""
    restore = expectation['restore']
    current = next((r for r in graph[restore['collection']] if r.get('id') == restore['record']['id']), None)
    if current is None: return False
    keys = ('subjectIds',) if restore['collection'] == 'features' else \
        ('name', 'label', 'parentId') if restore['collection'] == 'entities' else ('field', 'value', 'subjectId')
    return all(current.get(key) == restore['record'].get(key) for key in keys)


def collateral(before, after, seeded_id):
    """Records a patch changed or removed beyond the seeded one (lower is better)."""
    changed = 0
    for collection in ('entities', 'claims', 'features'):
        old = {r['id']: r for r in before[collection]}
        new = {r['id']: r for r in after[collection]}
        changed += sum(1 for key in old if key != seeded_id and (key not in new or new[key] != old[key]))
    return changed
