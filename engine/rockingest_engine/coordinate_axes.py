"""Bare decimal coordinates, read in the axis order the source itself establishes.

A guide may print a place as "(38.758312, -9.433285)": no hemisphere letters and
no stated axis order. The engine never guesses which number is the latitude. But
the same guide often prints both forms side by side, such as
"38°45'23.5"N 9°25'38.4"W | 38.756532, -9.427338", and those pairs state its
convention: the decimal pair agrees with the hemisphere-marked form in exactly
one order. When every such pair in the source (or the guide it is a part of)
agrees on one order, the source's bare pairs are read in it; the result keeps
the original text and says how the order was established.

Unapproved observations get a new draft revision, approved ones a successor
delivered automatically, as place_migration does for newly readable coordinates.
"""
import math
import re

from psycopg.types.json import Jsonb

from . import fact_revisions, spatial

WARNING = 'axis_order_from_source_pairs'
# Two printed forms of one place agree to within a guide's own care (Sintra part 3 differs by ~32 m);
# read in the other order the same numbers land thousands of kilometres away, so this cannot mistake the order.
AGREE_METRES = 200
ORDERS = ('latitude_longitude', 'longitude_latitude')


def _metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110540)


def stated_axis_order(texts):
    """The one axis order the source's paired forms agree on, or None."""
    from climbing_ingest_worker.source_coordinates import DECIMAL_PAIR, parse_printed_coordinates
    votes = set()
    for text in texts:
        if '|' not in (text or ''):
            continue
        marked, decimal = spatial.first_printed_coordinates(text), spatial.decimal_pair_text(text)
        if not marked or not decimal:
            continue
        parsed = parse_printed_coordinates(marked, datum='WGS84')
        if parsed['status'] != 'coordinate_candidate':
            continue
        first, second = (float(value) for value in DECIMAL_PAIR.fullmatch(decimal).groups())
        agreeing = [order for order, point in zip(ORDERS, ([second, first], [first, second]))
                    if -90 <= point[1] <= 90 and _metres(parsed['coordinates'], point) <= AGREE_METRES]
        if len(agreeing) != 1:
            return None  # A pair that agrees in neither order, or both, settles nothing.
        votes.add(agreeing[0])
    return votes.pop() if len(votes) == 1 else None


def _guide_versions(db, version_id):
    return [row['id'] for row in db.execute("""SELECT v.id FROM versions own LEFT JOIN source_guide_parts me ON me.source_id=own.source_id
        LEFT JOIN source_guide_parts others ON others.guide_id=me.guide_id
        JOIN versions v ON v.source_id=coalesce(others.source_id,own.source_id) AND v.current WHERE own.id=%s""", (version_id,)).fetchall()]


def upgraded(value, order):
    """The same observation read under the current rules, bare decimal pairs in the established order (if any), or None."""
    from .place_migration import raw_input
    raw = raw_input(value)
    # An order the reading already recorded for this text stands; the source's pairs only fill a missing one.
    by_pair = (order is not None and not raw.get('sourceAxisOrder') and not spatial.first_printed_coordinates(raw.get('coordinateText'))
               and bool(spatial.decimal_pair_text(raw.get('coordinateText'))))
    raw = {**raw, 'sourceAxisOrder': order if by_pair else raw.get('sourceAxisOrder')}
    subject = value['subject']
    result = spatial.observation(raw, subject['sourceSubjectId'], subject['kind'], subject['parentSourceSubjectId'])
    if not result['normalized']:
        return None
    if by_pair:
        result['normalization']['warnings'] = [*result['normalization']['warnings'], WARNING]
    return result


def apply(db, version):
    """Read this version's unread printed coordinates that the current rules can read; returns how many."""
    rows = db.execute('''SELECT f.*,r.observation_id,r.payload,
        EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.decision='approved' AND d.fact_sha256=f.fact_sha256) AS approved
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND f.field='spatial_observation' AND NOT f.superseded AND NOT f.removed AND f.inherited_decision_id IS NULL
        AND f.value->'normalized'='null'::jsonb AND f.value#>>'{raw,basis}'='printed_coordinates\'''',
        (version['id'],)).fetchall()
    if not rows:
        return 0
    order = None
    if any(spatial.decimal_pair_text(row['value']['raw'].get('coordinateText')) for row in rows):
        texts = [row['text'] for row in db.execute("""SELECT f.value#>>'{raw,coordinateText}' AS text FROM facts f
            WHERE f.version_id=ANY(%s) AND f.field='spatial_observation' AND NOT f.superseded AND NOT f.removed
            AND f.value#>>'{raw,coordinateText}' LIKE '%%|%%'""", (_guide_versions(db, version['id']) or [version['id']],)).fetchall()]
        order = stated_axis_order(texts)
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    successors, count = [], 0
    for fact in rows:
        value = upgraded(fact['value'], order)
        if value is None:
            continue
        db.execute('UPDATE facts SET value=%s WHERE id=%s', (Jsonb(value), fact['id']))
        fact = {**fact, 'value': value}
        fact_revisions.materialize(db, fact, subject_id=fact['payload']['sourceSubjectId'], observation=str(fact['observation_id']),
                                   visibility=visibility, successor=fact['approved'])
        count += 1
        if fact['approved']:
            successors.append(str(fact['id']))
    if successors:
        from .place_positions import deliver
        facts = db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', (successors,)).fetchall()
        deliver(db, version, facts, 'coordinates read in the source\'s axis order')
    return count
