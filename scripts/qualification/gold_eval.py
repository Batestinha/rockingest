"""Score current ready facts against a hand-checked reference set.

Runs inside an engine container against ENGINE_DATABASE_URL, read-only.
Reads reference rows (JSONL) on stdin; prints one JSON report.

Subjects are matched by their source path of kind:label segments (names are
checked as separate facts). Per field class it reports recall (reference facts
found), precision (engine facts on referenced subjects that agree rather than
contradict), placeholder violations, extra subjects (paths the reference marks
complete but the engine invented) and safety recall.
"""
import json
import re
import sys
import unicodedata

from rockingest_engine.db import connect

FIELD_ALIASES = {
    'access': {'access'}, 'hazard': {'hazard'}, 'restriction': {'restriction', 'access', 'hazard', 'status', 'ethics'},
    'landing': {'landing', 'hazard', 'description'}, 'location': {'spatial_observation', 'location', 'map_position'},
}
PLACEHOLDERS = {'?', '??', '???', 'x', 'xx', 'xxx', 'xxxx', 'proj', 'proj.', 'ddfdfsdfsd'}


def norm(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = unicodedata.normalize('NFC', text).replace('’', "'").replace('–', '-').replace('—', '-')
    return re.sub(r'\s+', ' ', text).strip().casefold()


def tokens(value):
    return set(re.findall(r"[\w']+", norm(value)))


def segment(raw):
    kind, _, rest = raw.partition(':')
    if kind in ('area', 'sector', 'place'):
        return f'{kind}:{norm(rest)}'
    return f'{kind}:{norm(rest.split(":")[0])}'


def fact_text(value):
    if isinstance(value, dict):
        return ' '.join(str(item) for item in value.values() if isinstance(item, (str, int, float)))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def stars(value):
    text = fact_text(value)
    return text.count('*') or (int(text) if text.strip().isdigit() else None)


def agrees(row, fact):
    field, expected, value = row['field'], row['value'], fact['value']
    if field == 'quality':
        return stars(value) == stars(expected)
    if field == 'name':
        # "Boulder T - Dragon Balls" names the same boulder as "Dragon Balls".
        strip = lambda text: re.sub(r"^boulder \S+ - ", '', norm(text))
        return strip(fact_text(value)) == strip(expected)
    if field == 'grade':
        return norm(fact_text(value)) == norm(expected)
    if row.get('match') == 'contains' or field == 'description':
        wanted = tokens(expected)
        return bool(wanted) and len(wanted & tokens(fact_text(value))) / len(wanted) >= 0.85
    return norm(fact_text(value)) == norm(expected)


def same_field(field, engine_field):
    return engine_field in (field, 'source_' + field)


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
        return bool(facts)
    if match == 'mentions':
        return any(norm(row['value']) in norm(fact_text(f['value'])) for f in facts)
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
        if fact['field'] != row['field']:
            continue
        text = norm(fact_text(fact['value']))
        if text and (text in PLACEHOLDERS or row['field'] != 'name'):
            return True
    return False


def main():
    rows = [json.loads(line) for line in sys.stdin if line.strip()]
    report = {'sources': {}}
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for source in sorted({row['source'] for row in rows}):
            wanted = [row for row in rows if row['source'] == source]
            facts = db.execute('''SELECT f.field, f.value, f.citation->'locator'->'subject'->'path' AS path
                FROM facts f JOIN versions v ON v.id=f.version_id AND v.current JOIN sources s ON s.id=v.source_id
                WHERE s.display_name=%s AND f.ready AND NOT f.superseded AND NOT f.removed''', (source,)).fetchall()
            by_path = {}
            for fact in facts:
                if isinstance(fact['path'], list):
                    by_path.setdefault(tuple(segment(item) for item in fact['path']), []).append(fact)
            classes = {}
            failures = []
            for row in wanted:
                key = tuple(row['path'])
                subject_facts = by_path.get(key, [])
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
                        if fact['field'] == row['field']:
                            if agrees(row, fact):
                                cls['agree'] += 1
                            else:
                                cls['contradict'] += 1
                                failures.append({'id': row['id'], 'kind': 'contradicted', 'path': row['path'],
                                                 'field': row['field'], 'expected': row['value'],
                                                 'got': fact_text(fact['value'])[:120]})
            for cls in classes.values():
                cls['recall'] = round(cls['found'] / cls['reference'], 3) if cls['reference'] else None
                judged = cls['agree'] + cls['contradict']
                cls['precision'] = round(cls['agree'] / judged, 3) if judged else None
            safety = [row for row in wanted if row.get('safety') and row.get('expect') != 'absent']
            safety_found = sum(satisfied(row, by_path.get(tuple(row['path']), []), facts) for row in safety)
            reference_paths = {tuple(row['path']) for row in wanted}
            complete_prefixes = {tuple(row['path'][:2]) for row in wanted if len(row['path']) >= 2}
            # A documented variant may be modelled as its own subject.
            variants = {norm(row['value']) for row in wanted if row['field'] == 'variant'}
            extra = sorted({' > '.join(path) for path in by_path if len(path) >= 2 and path not in reference_paths
                            and (len(path) == 2 or tuple(path[:2]) in complete_prefixes)
                            and path[-1].partition(':')[2] not in variants})
            report['sources'][source] = {
                'readyFacts': len(facts), 'classes': classes,
                'safety': {'reference': len(safety), 'found': safety_found,
                           'recall': round(safety_found / len(safety), 3) if safety else None},
                'extraSubjects': {'count': len(extra), 'examples': extra[:20]},
                'failures': failures[:200], 'failureCount': len(failures)}
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))


main()
