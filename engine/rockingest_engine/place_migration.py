"""One-off move away from private facts, for every current source.

Unapproved facts get a new draft revision. Approved facts get a successor revision
delivered automatically, carrying the same value apart from any newly readable
coordinates. Earlier revisions and decisions stay as history.

Usage: python -m rockingest_engine.place_migration
"""
import sys

from psycopg.types.json import Jsonb

from . import fact_revisions, spatial
from .db import connect
from .place_positions import BATCH, deliver


def raw_input(value):
    raw = value['raw']
    return {'basis': raw['basis'], 'coordinateText': raw.get('coordinateText'), 'sourceCrs': raw.get('crs'), 'sourceDatum': raw.get('datum'),
            'sourceAxisOrder': raw.get('axisOrder'), 'role': value['role'],
            **{key: raw.get(key) for key in ('geometryText', 'precisionText', 'uncertaintyText', 'extentText', 'relativeLocation')}}


def upgraded(value):
    """The same observation with coordinates read under the current rules, or None."""
    if value.get('normalized') or value['raw']['basis'] not in ('printed_coordinates', 'map_link'):
        return None
    subject = value['subject']
    result = spatial.observation(raw_input(value), subject['sourceSubjectId'], subject['kind'], subject['parentSourceSubjectId'])
    return result if result['normalized'] else None


def migrate_version(db, version):
    source = str(version['source_id'])
    db.execute("UPDATE sources SET fact_visibility='MEMBERS' WHERE id=%s AND fact_visibility NOT IN ('MEMBERS','PUBLIC')", (source,))
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (source,)).fetchone()['fact_visibility']
    rows = db.execute('''SELECT f.*,r.observation_id,r.payload,
        EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.decision='approved' AND d.fact_sha256=f.fact_sha256) AS approved
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND NOT f.superseded AND f.inherited_decision_id IS NULL
        AND (r.payload->>'visibility'='PRIVATE' OR (f.field='spatial_observation' AND f.value->'normalized'='null'::jsonb))''',
        (version['id'],)).fetchall()
    counts = {'drafts': 0, 'approved': 0, 'located': 0, 'deliveries': 0}
    # Every revision takes a lock until commit, so large sources commit in batches.
    # A second run continues from what is left.
    for start in range(0, len(rows), BATCH):
        successors = []
        for fact in rows[start:start + BATCH]:
            value = upgraded(fact['value']) if fact['field'] == 'spatial_observation' and not fact['removed'] else None
            if value is None and fact['payload'].get('visibility') != 'PRIVATE':
                continue
            if value is not None:
                db.execute('UPDATE facts SET value=%s WHERE id=%s', (Jsonb(value), fact['id']))
                fact = {**fact, 'value': value}
                counts['located'] += 1
            fact_revisions.materialize(db, fact, subject_id=fact['payload']['sourceSubjectId'], observation=str(fact['observation_id']),
                                       visibility=visibility, successor=fact['approved'])
            counts['approved' if fact['approved'] else 'drafts'] += 1
            if fact['approved']:
                successors.append(str(fact['id']))
        if successors:
            facts = db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', (successors,)).fetchall()
            deliver(db, version, facts, 'private facts removed')
            counts['deliveries'] += 1
        db.commit()
    return counts


def main():
    with connect() as db:
        for version in db.execute('''SELECT v.*,s.display_name FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.current AND s.retired_at IS NULL ORDER BY s.created_at''').fetchall():
            print(version['display_name'][:40], migrate_version(db, version), flush=True)


if __name__ == '__main__':
    main()
