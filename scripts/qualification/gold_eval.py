"""Score current ready facts against a hand-checked reference set.

Runs inside an engine container against ENGINE_DATABASE_URL, read-only.
Reads reference rows (JSONL) on stdin; prints one JSON report.

Subjects are matched by the last two segments of their source path, ignoring
segment kinds (a sector may be modelled as a boulder or an area) and names of
numbered climbs (names are checked as separate facts). A `parent` row also
requires the subject to sit under the reference root. Per field class it reports
recall (reference facts found), precision (engine facts on referenced subjects
that agree rather than contradict), placeholder violations, extra subjects
(paths the reference marks complete but the engine invented), fragmentation
(distinct engine paths per reference subject; 1.0 is ideal) and safety recall.

Descriptions may be paraphrased. For each referenced description the closest
engine description is compared: `wording` reports verbatim, paraphrased and
unsupported counts with mean similarity (order-sensitive, 1.0 is verbatim) and
mean support (share of the fact's words the reference contains; added claims
lower it). Description precision is the supported share.
"""
import difflib
import json
import re
import sys
import unicodedata


FIELD_ALIASES = {
    'quality': {'quality', 'source_quality', 'source_stars', 'source_rating_stars'},
    'access': {'access'}, 'hazard': {'hazard'}, 'restriction': {'restriction', 'access', 'hazard', 'status', 'ethics'},
    'landing': {'landing', 'hazard', 'description'}, 'location': {'spatial_observation', 'location', 'map_position'},
}
VERBATIM = 0.9   # similarity at or above this is the reference wording
SUPPORTED = 0.6  # support below this means the fact says things the reference does not
PLACEHOLDERS = {'?', '??', '???', 'x', 'xx', 'xxx', 'xxxx', 'proj', 'proj.', 'ddfdfsdfsd'}


def norm(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = unicodedata.normalize('NFKC', text).replace('’', "'").replace('–', '-').replace('—', '-')
    return re.sub(r'\s+', ' ', text).strip().casefold()


def tokens(value):
    return set(re.findall(r"[\w']+", norm(value)))


def segment(raw):
    kind, _, rest = raw.partition(':')
    if kind in ('area', 'sector', 'place', 'boulder', 'wall', 'crag'):
        return re.sub(r'^(sub[- ]?sector|sector|boulder) ', '', norm(rest))
    return '#' + norm(rest.split(':')[0])


def key(path):
    return tuple(segment(item) for item in path[-2:])


def name_key(path, name=None):
    """(container, climb name) for a numbered climb, so a topo numbering that differs from the table still matches."""
    if len(path) < 2:
        return None
    kind, _, rest = path[-1].partition(':')
    name = name if name is not None else rest.partition(':')[2]
    return (segment(path[-2]), 'name:' + plain_name(name)) if segment(path[-1]).startswith('#') and name else None


def plain_name(text):
    text = re.sub(r'\s*\((?:proj\.?|project)\)$', '', re.sub(r'^boulder \S+ - ', '', norm(text)))
    return re.sub(r'[\W_]+', '', text)  # "Turbo escalador" and "TURBOESCALADOR" are one printed name


def fact_text(value):
    if isinstance(value, dict):
        return ' '.join(str(item) for item in value.values() if isinstance(item, (str, int, float)))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def similarity(expected, value):
    return difflib.SequenceMatcher(None, norm(fact_text(expected)), norm(fact_text(value)), autojunk=False).ratio()


def support(expected, value):
    words = tokens(fact_text(value))
    return len(words & tokens(fact_text(expected))) / len(words) if words else 0.0


def grade_tokens(text):
    return sorted(re.findall(r'\d[a-c]?\+?|\b[ivx]+\+?\b', norm(text)))


MONTHS = {name: index + 1 for index, names in enumerate([
    'jan january janeiro', 'feb february fev fevereiro', 'mar march março marco', 'apr april abr abril',
    'may maio mai', 'jun june junho', 'jul july julho', 'aug august ago agosto', 'sep sept september set setembro',
    'oct october out outubro', 'nov november novembro', 'dec december dez dezembro']) for name in names.split()}


def dates(text):
    """(month, day) pairs written as 'Jan 1', '1 de janeiro', '1 January' or '01/01' (day first)."""
    text = norm(text)
    found = [(MONTHS[m], int(d)) for m, d in re.findall(r'\b([a-zç]+)\.? (\d{1,2})(?:st|nd|rd|th)?\b', text) if m in MONTHS]
    found += [(MONTHS[m], int(d)) for d, m in re.findall(r'\b(\d{1,2})(?:st|nd|rd|th|º)?(?: de)? ([a-zç]+)', text) if m in MONTHS]
    found += [(int(m), int(d)) for d, m in re.findall(r'\b(\d{1,2})[/.](\d{1,2})\b', text) if 1 <= int(m) <= 12]
    return set(found)


def mentions(expected, text):
    text = norm(text)
    if isinstance(expected, str):
        return norm(expected) in text
    return all(any(norm(option) in text for option in group) for group in expected['all'])


def stars(value):
    text = fact_text(value)
    return text.count('*') or (int(text) if text.strip().isdigit() else None)


def agrees(row, fact):
    field, expected, value = row['field'], row['value'], fact['value']
    if field == 'quality':
        return stars(value) == stars(expected)
    if field == 'name':
        # "Boulder T - Dragon Balls" names the same boulder as "Dragon Balls".
        return plain_name(fact_text(value)) == plain_name(expected)
    if field == 'grade' and row.get('match') == 'tokens':
        return set(grade_tokens(fact_text(value))) <= set(grade_tokens(expected))
    if field == 'grade':
        return norm(fact_text(value)) == norm(expected)
    if row.get('match') == 'contains' or field == 'description':
        wanted = tokens(expected)
        return bool(wanted) and len(wanted & tokens(fact_text(value))) / len(wanted) >= 0.85
    return norm(fact_text(value)) == norm(expected)


def same_field(field, engine_field):
    return engine_field in (field, 'source_' + field) or engine_field in FIELD_ALIASES.get(field, ())


def candidates(row, facts):
    field = row['field']
    if field in ('name', 'grade', 'quality', 'description', 'topo_line'):
        return [f for f in facts if same_field(field, f['field'])]
    if not row.get('safety') and row.get('match') == 'contains':
        return facts  # descriptive area facts may sit under any field name
    aliases = FIELD_ALIASES.get(field)
    return [f for f in facts if aliases is None or same_field(field, f['field']) or f['field'] in aliases]


def coordinates(value):
    """Decimal degrees and degree-minute-second text found anywhere in a value."""
    text = json.dumps(value, ensure_ascii=False)
    found = [float(n) for n in re.findall(r'-?\d+\.\d{3,}', text)]
    for degrees, minutes, seconds, hemisphere in re.findall(r'(\d+)°\s*(\d+)[\'’′]\s*([\d.]+)(?:\\"|″|")?\s*([NSEW])', text):
        decimal = int(degrees) + int(minutes) / 60 + float(seconds) / 3600
        found.append(-decimal if hemisphere in 'SW' else decimal)
    return found


def near(point, end, tolerance):
    return abs(point['x'] - end['x']) <= tolerance and abs(point['y'] - end['y']) <= tolerance


def satisfied(row, facts, all_facts):
    match = row.get('match')
    if row['field'] == 'parent':
        roots = {segment(item) for item in row.get('roots', row['path'][:1])}
        # Citations preserve the local reading's path. Another verified source
        # reading can supply its ancestry later without rewriting that citation.
        return any(roots & {segment(item) for item in (fact.get('parentPath') or fact['path'])[:-1]}
                   for fact in facts)
    if match == 'tokens':
        found = set()
        for fact in candidates(row, facts):
            found.update(grade_tokens(fact_text(fact['value'])))
        return set(grade_tokens(row['value'])) <= found
    if match == 'mentions':
        pool = all_facts if row.get('anySubject') else facts
        return any(mentions(row['value'], json.dumps(f['value'], ensure_ascii=False)) for f in pool)
    if match == 'period':
        expected = row['value']
        for fact in (all_facts if row.get('anySubject') else candidates(row, facts)):
            text = json.dumps(fact['value'], ensure_ascii=False)
            found = dates(text)
            if tuple(expected['from']) in found and tuple(expected['to']) in found and \
                    ('all' not in expected or mentions(expected, text)) and \
                    ('number' not in expected or re.search(rf'\b{expected["number"]}\b', text)):
                return True
        return False
    if match == 'coordinates':
        lat, lon = row['value']
        for fact in (all_facts if row.get('anySubject') else candidates(row, facts)):
            numbers = coordinates(fact['value'])
            if any(abs(a - lat) < 0.001 for a in numbers) and any(abs(b - lon) < 0.001 for b in numbers):
                return True
        return False
    if match == 'line_end':
        expected = row['value']
        for fact in candidates(row, facts):
            value = fact['value'] if isinstance(fact['value'], dict) else {}
            points = (value.get('geometry') or {}).get('points') or []
            if value.get('imageSha256') == expected['imageSha256'] and points and \
                    any(near(p, expected['end'], row.get('tolerance', 0.04)) for p in (points[0], points[-1])):
                return True
        return False
    if match == 'present':
        return bool(candidates(row, facts))
    return any(agrees(row, fact) for fact in candidates(row, facts))


def violates_absence(row, facts):
    for fact in facts:
        if not same_field(row['field'], fact['field']):
            continue
        value = fact['value']
        if isinstance(value, dict) and value.get('type') == 'source_alternatives' and \
                (value.get('value') is None or norm(fact_text(value.get('value'))) in PLACEHOLDERS):
            continue  # an explicit "the source prints ?" is honest, not a published placeholder
        text = norm(fact_text(value))
        # placeholderOnly: another page (a topo) may print the value this one leaves as "?".
        if text and (text in PLACEHOLDERS or (row['field'] != 'name' and not row.get('placeholderOnly'))):
            return True
    return False


def ready_facts(db, source):
    return db.execute('''SELECT f.field, f.value, f.subject_key,
        f.citation->'locator'->'subject'->'path' AS path, e.identity_path AS "parentPath"
        FROM facts f JOIN versions v ON v.id=f.version_id AND v.current
        JOIN sources s ON s.id=v.source_id
        LEFT JOIN entities e ON e.version_id=f.version_id AND e.key=f.subject_key
        WHERE s.display_name=%s AND f.ready AND NOT f.superseded AND NOT f.removed''', (source,)).fetchall()


def main():
    from rockingest_engine.db import connect
    rows = [json.loads(line) for line in sys.stdin if line.strip()]
    report = {'sources': {}}
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for source in sorted({row['source'] for row in rows}):
            wanted = [row for row in rows if row['source'] == source]
            facts = ready_facts(db, source)
            report['sources'][source] = score(wanted, facts)
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))


def score(wanted, facts):
    """Score one source's reference rows against its facts (dicts with field, value, subject_key, path)."""
    by_key, by_name, by_leaf = {}, {}, {}
    for fact in facts:
        if isinstance(fact['path'], list) and fact['path']:
            by_key.setdefault(key(fact['path']), []).append(fact)
            by_leaf.setdefault(segment(fact['path'][-1]), []).append(fact)
            if name_key(fact['path']):
                by_name.setdefault(name_key(fact['path']), []).append(fact)
    names = {key(row['path']): row['value'] for row in wanted if row['field'] == 'name' and isinstance(row['value'], str)}

    aliases = {}
    for row in wanted:
        for alias in row.get('containerAliases', []):
            aliases.setdefault(segment(row['path'][-2] if len(row['path']) >= 2 else row['path'][-1]), set()).add(norm(alias))
    alias_roots = {segment(item) for row in wanted for item in row.get('aliasRoots', [])}

    def subject(path):
        found, seen = [], set()

        named = name_key(path, names.get(key(path), ''))

        def take(items, rooted=False):
            for fact in items:
                other = name_key(fact['path'])
                # Same number but a different printed name is another climb (topo and table numberings differ).
                if named and other and not (other[1].startswith(named[1]) or named[1].startswith(other[1])):
                    continue
                if id(fact) not in seen and (not rooted or alias_roots & {segment(item) for item in fact['path']}):
                    seen.add(id(fact)); found.append(fact)
        take(by_key.get(key(path), []))
        take(by_name.get(named, []))
        if not segment(path[-1]).startswith('#'):
            take(by_leaf.get(segment(path[-1]), []))  # a named place, however deep the engine nested it
        # A printed letter label ("C / ESPINHAÇO") may name the container, but only under the reference root.
        for alias in aliases.get(segment(path[-2]) if len(path) >= 2 else None, ()):
            take(by_key.get((alias, segment(path[-1])), []), rooted=True)
            if named:
                take(by_name.get((alias, named[1]), []), rooted=True)
        return found
    classes = {}
    failures = []
    for row in wanted:
        subject_facts = subject(row['path'])
        cls = classes.setdefault(row['field'], {'reference': 0, 'found': 0, 'absentExpected': 0,
                                                'placeholderViolations': 0, 'agree': 0, 'contradict': 0})
        if row.get('expect') == 'absent':
            cls['absentExpected'] += 1
            if violates_absence(row, subject_facts):
                cls['placeholderViolations'] += 1
                failures.append({'id': row['id'], 'kind': 'placeholder_published', 'path': row['path'], 'field': row['field']})
            continue
        if row.get('optional'):
            cls.setdefault('optionalFound', 0)
            cls['optionalFound'] += satisfied(row, subject_facts, facts)
            continue
        cls['reference'] += 1
        if satisfied(row, subject_facts, facts):
            cls['found'] += 1
        else:
            failures.append({'id': row['id'], 'kind': 'missing', 'path': row['path'], 'field': row['field'],
                             'expected': row['value'], 'got': [fact_text(f['value'])[:120] for f in candidates(row, subject_facts)][:3]})
        if row['field'] in ('name', 'grade', 'quality') and row.get('expect') != 'absent':
            for fact in subject_facts:
                if same_field(row['field'], fact['field']):
                    if agrees(row, fact):
                        cls['agree'] += 1
                    else:
                        cls['contradict'] += 1
                        failures.append({'id': row['id'], 'kind': 'contradicted', 'path': row['path'],
                                         'field': row['field'], 'expected': row['value'],
                                         'got': fact_text(fact['value'])[:120]})
        if row['field'] == 'description':
            compared = [f for f in subject_facts if same_field('description', f['field'])]
            if compared:
                best = max(compared, key=lambda f: similarity(row['value'], f['value']))
                similar, supported = similarity(row['value'], best['value']), support(row['value'], best['value'])
                wording = cls.setdefault('wording', {'compared': 0, 'verbatim': 0, 'paraphrased': 0, 'unsupported': 0,
                                                     'similarity': 0.0, 'support': 0.0})
                wording['compared'] += 1; wording['similarity'] += similar; wording['support'] += supported
                if supported < SUPPORTED:
                    wording['unsupported'] += 1; cls['contradict'] += 1
                    failures.append({'id': row['id'], 'kind': 'description_unsupported', 'path': row['path'],
                                     'field': row['field'], 'similarity': round(similar, 3), 'support': round(supported, 3)})
                else:
                    wording['verbatim' if similar >= VERBATIM else 'paraphrased'] += 1; cls['agree'] += 1
    for cls in classes.values():
        if 'wording' in cls:
            wording = cls['wording']
            wording['similarity'] = round(wording['similarity'] / wording['compared'], 3)
            wording['support'] = round(wording['support'] / wording['compared'], 3)
            wording['verbatimRate'] = round(wording['verbatim'] / wording['compared'], 3)
        cls['recall'] = round(cls['found'] / cls['reference'], 3) if cls['reference'] else None
        judged = cls['agree'] + cls['contradict']
        cls['precision'] = round(cls['agree'] / judged, 3) if judged else None
    safety = [row for row in wanted if row.get('safety') and row.get('expect') != 'absent']
    safety_found = sum(satisfied(row, subject(row['path']), facts) for row in safety)
    reference_keys = {key(row['path']) for row in wanted}
    paths = {key(row['path']): row['path'] for row in wanted}
    reference_names = {name_key(row['path'], names.get(key(row['path']), '')) for row in wanted}
    # Containers whose numbered climbs the reference lists completely.
    complete = {key(row['path'][:-1]) for row in wanted if len(row['path']) >= 2 and segment(row['path'][-1]).startswith('#')}
    # A documented variant may be modelled as its own subject.
    variants = {norm(row['value']) for row in wanted if row['field'] == 'variant'}
    containers = {c[-1] for c in complete}
    extra = sorted({' > '.join(k) for k, items in by_key.items() if len(k) == 2 and k not in reference_keys
                    and k[-1].startswith('#') and k[0] in containers and k[-1][1:] not in variants
                    and not any(name_key(f['path']) in reference_names for f in items)})
    routes = {k: sorted({' > '.join(f['path']) for f in subject(list(paths[k]))}) for k in sorted(reference_keys)}
    spread = [len(found) for found in routes.values() if found]
    # Paths can differ only in placement detail (area vs area > sector) for one subject key;
    # separate keys for one reference subject are duplicate identities a reviewer would see twice.
    keys = {k: sorted({f['subject_key'] for f in subject(list(paths[k]))}) for k in sorted(reference_keys)}
    duplicated = [routes[k] for k, found in keys.items() if len(found) > 1]
    return {
        'readyFacts': len(facts), 'classes': classes,
        'safety': {'reference': len(safety), 'found': safety_found,
                   'recall': round(safety_found / len(safety), 3) if safety else None},
        'extraSubjects': {'count': len(extra), 'examples': extra[:20]},
        'fragmentation': {'subjects': len(spread), 'meanPaths': round(sum(spread) / len(spread), 2) if spread else None,
                          'maxPaths': max(spread, default=0), 'split': sum(n > 1 for n in spread),
                          'examples': [found for found in routes.values() if len(found) > 1][:20],
                          'duplicateIdentities': len(duplicated), 'duplicateExamples': duplicated[:20]},
        'failures': failures[:200], 'failureCount': len(failures)}


if __name__ == '__main__':
    main()
