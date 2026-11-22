"""Positions people gave this source's records, read back from the owner as page anchors.

A boulder the pipeline could only place by a sketch is corrected in Rockdev; the owner
keeps the corrected point. The next fit of the page that draws it is anchored on that
point, so the other boulders on the page land right and the pipeline stops contradicting
the person. The engine supplies no coordinate of its own here: it only consumes what the
owner reports a person set. The owner is reached the way deliveries are, through RockDB.
"""
import logging
import math
import os
import time

import httpx

LOG = logging.getLogger(__name__)
TIMEOUT_SECONDS = 30
# One maintenance pass asks the owner once per source; a person's move shows up on the next pass.
CACHE_SECONDS = 120
# The owner unreachable for a moment (RockDB recreated for a release, 2026-11-22 09:38:46-09:39:18) is a wait, never a fit
# without the people's corrections: a fit's positions are stored and delivered (place_positions.derive), so one made
# blind would publish positions that ignore a person's correction until the next fit with them. One line, no traceback.
OWNER_PASSING_STATUS = frozenset({429, 502, 503, 504})


class Unreachable(RuntimeError):
    """The owner's corrected positions could not be read for a passing reason: the positions pass waits."""
# Only a point whose precision is known anchors a map: PRECISE (≤ 10 m) or APPROXIMATE with a stated uncertainty up
# to this. A point placed with no stated precision (UNKNOWN: "added at home from memory") never bends a map, and a
# rougher one would loosen the fit more than it steadies it (user decision 2026-11-10).
ACCEPTED_METRES = 25.0
RESPONSE_LIMIT = 8 * 1024 * 1024
_cache = {}


def _point(value):
    if type(value) is not list or len(value) != 2 or not all(type(v) in (int, float) and math.isfinite(v) for v in value):
        raise RuntimeError('corrected_positions_invalid_point')
    if not (-180 <= value[0] <= 180 and -90 <= value[1] <= 90):
        raise RuntimeError('corrected_positions_invalid_point')
    return (float(value[0]), float(value[1]))


def fetch(source_id):
    """The owner's human-corrected points for one source, by its subject id. Raises when they cannot be had."""
    from .delivery import token
    origin = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        response = client.get(f'{origin}/v2/catalog/sources/{source_id}/corrected-positions',
                              headers={'authorization': 'Bearer ' + token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')})
    if response.status_code in OWNER_PASSING_STATUS:
        raise Unreachable(f'corrected_positions_unreachable:{response.status_code}')
    if not response.is_success:
        raise RuntimeError(f'corrected_positions_unavailable:{response.status_code}')
    if len(response.content) > RESPONSE_LIMIT:
        raise RuntimeError('corrected_positions_response_too_large')
    body = response.json()
    if body.get('sourceId') != str(source_id) or type(body.get('positions')) is not list:
        raise RuntimeError('corrected_positions_source_mismatch')
    found = {}
    for item in body['positions']:
        uncertainty = item.get('uncertaintyMetres')
        if uncertainty is not None and not (type(uncertainty) in (int, float) and math.isfinite(uncertainty) and uncertainty >= 0):
            raise RuntimeError('corrected_positions_invalid_uncertainty')
        found[str(item['subjectId'])] = {'point': _point(item['point']), 'uncertainty': None if uncertainty is None else float(uncertainty),
                                         'correctedAt': item.get('correctedAt')}
    return found


def corrected(db, version_id):
    """Human-corrected points for the source of this version, cached for a short while.

    The owner unreachable for a passing reason raises Unreachable (nothing cached): the positions pass waits for it
    instead of fitting without people's corrections. Any other trouble is logged and means no human anchors this pass.
    """
    key, now = str(version_id), time.monotonic()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    found = {}
    try:
        row = db.execute('SELECT source_id FROM versions WHERE id=%s', (version_id,)).fetchone()
        if row:
            found = fetch(str(row['source_id']))
    except httpx.TransportError as error:
        LOG.warning('owner unreachable for human-corrected positions of source version %s (%s); its positions wait',
                    key, type(error).__name__)
        raise Unreachable('corrected_positions_unreachable') from error
    except Unreachable as error:
        LOG.warning('owner unreachable for human-corrected positions of source version %s (%s); its positions wait', key, error)
        raise
    except Exception:
        LOG.warning('human-corrected positions unavailable for source version %s; fitting its pages without them', key, exc_info=True)
    _cache[key] = (now + CACHE_SECONDS, found)
    return found


def forget(version_id=None):
    """Drop what was read, for the next pass or a test."""
    if version_id is None:
        _cache.clear()
    else:
        _cache.pop(str(version_id), None)


def usable(human):
    """A person's point anchors only with a stated uncertainty within ACCEPTED_METRES."""
    return bool(human) and human['uncertainty'] is not None and human['uncertainty'] <= ACCEPTED_METRES


def anchors_on_page(db, version_id, page_id, positions=None, metres=False):
    """Boulders this page marks whose owner record a person placed: {entity key: ((x, y), (lon, lat))} in page fractions,
    with the point's stated uncertainty as a third item when `metres`."""
    positions = corrected(db, version_id) if positions is None else positions
    if not positions:
        return {}
    rows = db.execute("""SELECT DISTINCT ON(m.subject_key) m.subject_key,m.value#>'{geometry,points}' AS points,b.source_subject_id::text AS subject_id
        FROM facts m JOIN entities e ON e.key=m.subject_key JOIN source_entity_bindings b ON b.entity_key=m.subject_key
        WHERE m.version_id=%s AND m.page_id=%s AND m.field='map_position' AND m.subject_kind='boulder' AND NOT m.superseded AND NOT m.removed
            AND m.value->>'label'=e.source_label ORDER BY m.subject_key,m.id""", (version_id, page_id)).fetchall()
    anchors = {}
    for row in rows:
        human, points = positions.get(row['subject_id']), row['points'] or []
        if not usable(human) or not points:
            continue
        page = (sum(p['x'] for p in points) / len(points), sum(p['y'] for p in points) / len(points))
        anchors[row['subject_key']] = (page, human['point'], human['uncertainty']) if metres else (page, human['point'])
    return anchors
