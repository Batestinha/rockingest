"""Place guides whose maps print no coordinates, using landmarks both maps share.

Run once per source from a mounted checkout. Positions stay approximate and a
person can correct them in Rockdev.
"""
import json
import sys

from psycopg.types.json import Jsonb

from .db import audit, connect

# The sector map on page 4 of Guia_Bloco_Penoita_MAR26.pdf, in page fractions.
PENOITA = {
    'isMap': True, 'controls': [], 'scaleBar': None, 'scaleBarMetres': None, 'north': None, 'uncertaintyMetres': 400,
    'notes': 'The guide prints no coordinates or scale, and the sketch is not to scale. Fitting with a different '
             'third landmark moved sectors by up to about 300 m.',
    'landmarks': [
        {'name': 'T (Torre): Posto de Vigia Penoita', 'x': 0.5229, 'y': 0.3946, 'longitude': -8.12357, 'latitude': 40.68994},
        {'name': 'Tower road leaving the old IP5', 'x': 0.7124, 'y': 0.3283, 'longitude': -8.11353, 'latitude': 40.69388},
        {'name': 'Western end of the old IP5 arc', 'x': 0.3840, 'y': 0.1654, 'longitude': -8.12627, 'latitude': 40.69929},
    ],
}


def seed(db, version_id, page_number, calibration):
    page = db.execute('SELECT id FROM pages WHERE version_id=%s AND number=%s', (version_id, page_number)).fetchone()
    unit = db.execute('''SELECT unit_id FROM facts WHERE version_id=%s AND page_id=%s AND field='map_position'
        AND subject_kind='sector' AND NOT superseded AND NOT removed LIMIT 1''', (version_id, page['id'])).fetchone()
    if not unit:
        raise ValueError('source_landmarks_page_has_no_sector_markers')
    inserted = db.execute('''INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail)
        VALUES(%s,%s,%s,%s,'fitted',%s) ON CONFLICT (page_id) DO NOTHING''',
        (page['id'], version_id, unit['unit_id'], Jsonb(calibration), Jsonb({'method': 'landmarks'}))).rowcount
    if inserted:
        audit(db, None, 'source.landmarks_placed', str(page['id']), {'versionId': str(version_id), 'landmarks': calibration['landmarks']})
    return bool(inserted)


if __name__ == '__main__':
    with connect() as database:
        print(json.dumps({'placed': seed(database, sys.argv[1], 4, PENOITA)}))
