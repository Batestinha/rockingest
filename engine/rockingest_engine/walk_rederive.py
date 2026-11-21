"""Every delivered walk derived again and re-sent under the current rules (user 2026-11-21: "resend all imported walks. clear
out all invented trails from imports before resending").

A recipe change alone re-runs no delivered climb (11-19, TRACE v3), so a walk delivered under rules 6 kept its straight
connector (Altos Picos: 390 m, NO_ROUTE) after rules 7 could route it with stubs. This pass finds the climbs whose latest
delivered UPSERT carries walk records of their own (APPROACH, PATH_SEGMENT) under an older assembly.rulesVersion, and asks
each live one to be assembled again (climb_assembly.request), at most PER_RUN per run, each in one audit row.
prioritize_pending admits those tickets first, and the delivery pacer paces what they send. Walk records keep their ids,
so one re-delivery per sector updates them at the owner for every climb that lists them.

A climb that is not live (held, blocked, pending) is listed, never requested here: it is derived again whenever it is
judged, and delivers when its own work allows. Off until switched on; --preview reads only.

    python -m rockingest_engine.walk_rederive --preview [--source NAME] [--climb PREFIX]
    python -m rockingest_engine.walk_rederive --census
    python -m rockingest_engine.walk_rederive --switch on --by NAME --request ID
    python -m rockingest_engine.walk_rederive --apply --by NAME --request ID [--source NAME] [--climb PREFIX] [--limit N]
"""
import json
import uuid

ACTION = 'climbs.walk_rederive'
SWITCH = 'climbs.walk_rederive_switch'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + ACTION))
PER_RUN = 10
WALK_KINDS = ('APPROACH', 'PATH_SEGMENT')

CANDIDATES_SQL = '''WITH head AS (
    SELECT DISTINCT ON (o.climb_id) o.climb_id,o.source_id,o.version_id,o.revision,o.payload FROM climb_outbox o
    WHERE o.state='delivered' ORDER BY o.climb_id,o.revision DESC)
SELECT h.climb_id::text climb_id,h.source_id::text source_id,s.display_name source,w.id::text work_id,w.version_id::text version_id,
    w.state,(h.payload#>>'{assembly,rulesVersion}')::int rules,
    (SELECT x->>'id' FROM jsonb_array_elements(h.payload->'records') x WHERE x->'fields'->>'kind'='SECTOR' LIMIT 1) sector_id,
    (SELECT x->'fields'->>'name' FROM jsonb_array_elements(h.payload->'records') x WHERE x->'fields'->>'kind'='SECTOR' LIMIT 1) sector,
    (SELECT jsonb_agg(jsonb_build_object('id',x->>'id','kind',x->'fields'->>'kind','comparisons',
        (SELECT jsonb_agg(jsonb_build_object('mode',c->>'mode','outcome',c->>'outcome')) FROM jsonb_array_elements(x->'fields'->'traceComparisons') c)))
     FROM jsonb_array_elements(h.payload->'records') x WHERE x->'fields'->>'kind'=ANY(%(kinds)s) AND NOT (x ? 'referenceRevision')) walk,
    (SELECT max(a.created_at) FROM audit a WHERE a.resource_id=%(resource)s AND a.action=%(action)s
        AND a.details->>'climbId'=h.climb_id::text AND (a.details->>'rulesTo')::int>=%(rules)s) requested_at
FROM head h JOIN sources s ON s.id=h.source_id AND s.retired_at IS NULL
JOIN climb_work w ON w.climb_id=h.climb_id AND w.source_id=h.source_id
JOIN versions v ON v.id=w.version_id AND v.current
WHERE h.payload->>'operation'='UPSERT' AND coalesce((h.payload#>>'{assembly,rulesVersion}')::int,0)<%(rules)s
  AND EXISTS(SELECT 1 FROM jsonb_array_elements(h.payload->'records') x WHERE x->'fields'->>'kind'=ANY(%(kinds)s)
      AND NOT (x ? 'referenceRevision'))
ORDER BY s.display_name,sector,h.climb_id'''


def rules():
    from .climb_assembly import RULES_VERSION
    return RULES_VERSION


def candidates(db, *, source=None, climbs=()):
    rows = [dict(r) for r in db.execute(CANDIDATES_SQL, {'kinds': list(WALK_KINDS), 'resource': RESOURCE, 'action': ACTION,
                                                          'rules': rules()}).fetchall()]
    if source:
        rows = [r for r in rows if r['source'] == source]
    if climbs:
        rows = [r for r in rows if any(r['climb_id'].startswith(p) for p in climbs)]
    return rows


def plan(rows):
    """By sector: its candidates, what each walk record's comparisons were, and what the pass does with each climb."""
    sectors = {}
    for row in rows:
        entry = sectors.setdefault((row['source'], row['sector'] or '-'), {'source': row['source'], 'sector': row['sector'],
                                                                           'request': [], 'listed': [], 'walk': {}})
        live = row['state'] == 'imported'
        (entry['request'] if live and not row['requested_at'] else entry['listed']).append(
            {'climbId': row['climb_id'], 'state': row['state'], 'rules': row['rules'],
             **({'requestedAt': str(row['requested_at'])} if row['requested_at'] else {})})
        for record in row['walk'] or ():
            entry['walk'][record['id']] = {'kind': record['kind'], 'comparisons': sorted(
                {f"{c['mode']}:{c['outcome']}" for c in record['comparisons'] or ()})}
    return [{**e, 'walk': [{'id': k, **v} for k, v in sorted(e['walk'].items())]} for e in sectors.values()]


CENSUS_SQL = '''WITH head AS (
    SELECT DISTINCT ON (o.climb_id) o.climb_id,o.source_id,o.payload FROM climb_outbox o WHERE o.state='delivered'
    ORDER BY o.climb_id,o.revision DESC)
SELECT s.display_name source,(SELECT x->'fields'->>'name' FROM jsonb_array_elements(h.payload->'records') x
        WHERE x->'fields'->>'kind'='SECTOR' LIMIT 1) sector,h.climb_id::text climb_id,(h.payload#>>'{assembly,rulesVersion}')::int rules,
    (SELECT jsonb_agg(x) FROM jsonb_array_elements(h.payload->'records') x WHERE x->'fields'->>'kind'='PATH_SEGMENT'
        AND NOT (x ? 'referenceRevision')) segments
FROM head h JOIN sources s ON s.id=h.source_id AND s.retired_at IS NULL
WHERE h.payload->>'operation'='UPSERT' AND EXISTS(SELECT 1 FROM jsonb_array_elements(h.payload->'records') x
    WHERE x->'fields'->>'kind'=ANY(%(kinds)s) AND NOT (x ? 'referenceRevision'))
ORDER BY 1,2,3'''


def _metres(a, b):
    from math import cos, hypot, radians
    return hypot(radians(b[0] - a[0]) * cos(radians((a[1] + b[1]) / 2)), radians(b[1] - a[1])) * 6371008.8


# A FREE stretch this close to a walkable way of the proof's network lies along it (user 2026-11-21: "rockexplorer trails
# should not be created on top of roads. the roads are also foot navigable"): after the re-send it should be ~0 m.
ALONG_METRES = 10
SAMPLE_METRES = 2


def _local(origin):
    from math import cos, radians
    kx, ky = 111320 * cos(radians(origin[1])), 110540
    return lambda p: ((p[0] - origin[0]) * kx, (p[1] - origin[1]) * ky)


def _to_segment(p, a, b):
    from math import hypot
    dx, dy = b[0] - a[0], b[1] - a[1]
    if not dx and not dy:
        return hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def proof_edges(db, proof_hashes, cache):
    """The network edges ([(coordinates, highway)]) of the owner proofs behind these comparisons, read from their retained
    blobs (each proof holds the shards its request reached)."""
    from . import blobs
    edges = []
    for sha in sorted(set(proof_hashes)):
        if sha not in cache:
            row = db.execute("""SELECT receipt->>'proofBlob' blob FROM units WHERE kind='climb_approach_route'
                AND receipt->'result'->'comparison'->>'proofSha256'=%s AND receipt ? 'proofBlob' LIMIT 1""", (sha,)).fetchone()
            found = []
            if row and row['blob']:
                try:
                    proof = json.loads(blobs.read(row['blob']))
                    for shard in ((proof.get('network') or {}).get('shards') or ()):
                        for edge in shard.get('edges') or ():
                            found.append((edge.get('coordinates') or [], (edge.get('tags') or {}).get('highway')))
                    proof = None
                except (OSError, ValueError):
                    found = None
            cache[sha] = found
        edges += cache[sha] or []
    return edges


def along_ways(line, edges):
    """{highway: metres} of a FREE line lying within ALONG_METRES of a network edge, sampled every SAMPLE_METRES. Its first and
    last ALONG_METRES are its joins (a stub's network end, a drawn stretch meeting its FOLLOW sections), never counted."""
    from math import ceil, hypot
    if len(line) < 2 or not edges:
        return {}
    local = _local(line[0])
    pts = [local(p) for p in line]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    box = (min(xs) - 40, min(ys) - 40, max(xs) + 40, max(ys) + 40)
    near = []
    for coordinates, highway in edges:
        e = [local(p) for p in coordinates]
        if e and any(box[0] <= x <= box[2] and box[1] <= y <= box[3] for x, y in e):
            near.append((e, highway))
    found, travelled = {}, 0.0
    total = sum(hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
    for a, b in zip(pts, pts[1:]):
        length = hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, ceil(length / SAMPLE_METRES))
        for i in range(steps):
            t = (i + 0.5) / steps
            at = travelled + t * length
            if at < ALONG_METRES or total - at < ALONG_METRES:
                continue
            q = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            best, kind = ALONG_METRES + 1, None
            for e, highway in near:
                for c, d in zip(e, e[1:]):
                    distance = _to_segment(q, c, d)
                    if distance < best:
                        best, kind = distance, highway
            if best <= ALONG_METRES:
                found[kind or 'unknown'] = found.get(kind or 'unknown', 0) + length / steps
        travelled += length
    return {k: round(v) for k, v in found.items() if round(v)}


def census(db, *, along=False):
    """Every live walk as delivered, by sector (the re-send's verification): rules versions, each segment's comparisons,
    its straight connectors (FREE ESTIMATED_CONNECTOR, end to end) and its guide-drawn stretches no comparison matched
    (FREE UNVERIFIED without OpenStreetMap). A connector beside a ROUTED comparison is a stub; one in a NO_ROUTE comparison
    is the owner's definite answer that no network reaches it."""
    sectors, seen, proofs = {}, set(), {}
    for row in db.execute(CENSUS_SQL, {'kinds': list(WALK_KINDS)}).fetchall():
        entry = sectors.setdefault((row['source'], row['sector']), {'source': row['source'], 'sector': row['sector'], 'climbs': 0,
                                                                    'rules': {}, 'segments': {}})
        entry['climbs'] += 1
        entry['rules'][str(row['rules'])] = entry['rules'].get(str(row['rules']), 0) + 1
        for segment in row['segments'] or ():
            if (row['source'], segment['id']) in seen:
                continue
            seen.add((row['source'], segment['id']))
            fields = segment['fields']
            outcomes = sorted({f"{c.get('mode')}:{c.get('outcome')}" for c in fields.get('traceComparisons') or ()})
            straight, drawn, alongways = [], [], {}
            edges = proof_edges(db, [c.get('proofSha256') for c in fields.get('traceComparisons') or () if c.get('proofSha256')],
                                proofs) if along else []
            for section in fields.get('pathSections') or ():
                path, line = section.get('path') or {}, section.get('coordinates') or []
                if section.get('mode') != 'FREE' or len(line) < 2:
                    continue
                if along and not any(s.get('kind') == 'OSM' for s in path.get('sources') or ()):
                    # A routed section cites OpenStreetMap: it is the way itself.
                    for highway, metres in along_ways(line, edges).items():
                        key = (path.get('classification') or 'FREE') + ':' + highway
                        alongways[key] = alongways.get(key, 0) + metres
                if path.get('classification') == 'ESTIMATED_CONNECTOR':
                    straight.append(round(_metres(line[0], line[-1])))
                elif not any(s.get('kind') == 'OSM' for s in path.get('sources') or ()):
                    drawn.append(round(sum(_metres(a, b) for a, b in zip(line, line[1:]))))
            # Rules 7 (core 2.11.0): a TRACE comparison names why each gap it left FREE stayed so (NO_NETWORK_LINK,
            # DETOUR_TOO_LONG, OFF_NETWORK).
            reasons = {}
            for comparison in fields.get('traceComparisons') or ():
                for gap in comparison.get('gaps') or ():
                    reasons[gap.get('reason')] = reasons.get(gap.get('reason'), 0) + 1
            entry['segments'][segment['id']] = {'name': fields.get('name'), 'comparisons': outcomes,
                                                **({'gapReasons': reasons} if reasons else {}),
                                                'straightMetres': straight, 'unmatchedDrawnMetres': drawn,
                                                'stubbed': 'ROUTE:ROUTED' in outcomes and bool(straight),
                                                **({'freeAlongWays': alongways, 'networkEdges': len(edges)} if along else {})}
    out = []
    for entry in sectors.values():
        segments = entry['segments']
        out.append({**{k: v for k, v in entry.items() if k != 'segments'},
                    'longestStraight': max((m for s in segments.values() for m in s['straightMetres']), default=0),
                    'unmatchedDrawn': sum(m for s in segments.values() for m in s['unmatchedDrawnMetres']),
                    **({'freeAlongWays': sum(m for s in segments.values() for m in (s.get('freeAlongWays') or {}).values())} if along else {}),
                    'segments': [{'id': k, **v} for k, v in sorted(segments.items())]})
    return out


def enabled(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (RESOURCE, SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def switch(db, on, by, request_id):
    from .db import audit
    if not by or not request_id:
        raise ValueError('walk_rederive_switch_incomplete')
    audit(db, None, SWITCH, RESOURCE, {'enabled': bool(on), 'by': by, 'requestId': request_id})


def apply(db, *, by, request_id, source=None, climbs=(), limit=PER_RUN):
    """Ask at most ``limit`` live candidates (not yet asked under these rules) to be assembled again. Returns their ids."""
    from .climb_assembly import request
    from .db import audit
    if not enabled(db):
        raise ValueError('walk_rederive_switched_off')
    if not by or not request_id:
        raise ValueError('walk_rederive_apply_incomplete')
    chosen = [r for r in candidates(db, source=source, climbs=climbs) if r['state'] == 'imported' and not r['requested_at']][:limit]
    for row in chosen:
        request(db, row['version_id'], climb_id=row['climb_id'])
        audit(db, None, ACTION, RESOURCE, {'climbId': row['climb_id'], 'workId': row['work_id'], 'sourceId': row['source_id'],
                                           'sector': row['sector'], 'rulesFrom': row['rules'], 'rulesTo': rules(),
                                           'by': by, 'requestId': request_id})
    return [r['climb_id'] for r in chosen]


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--switch', choices=('on', 'off'))
    parser.add_argument('--by')
    parser.add_argument('--request')
    parser.add_argument('--preview', action='store_true', help='read-only: candidates by sector, and what a run would ask')
    parser.add_argument('--apply', action='store_true', help='ask the next live candidates to be assembled again (switched on, audited)')
    parser.add_argument('--source', help='only this source (display name)')
    parser.add_argument('--climb', action='append', default=[], help='only climbs with this id prefix; repeat')
    parser.add_argument('--limit', type=int, default=PER_RUN)
    parser.add_argument('--census', action='store_true', help='read-only: every live walk as delivered, by sector')
    parser.add_argument('--along', action='store_true', help="with --census: FREE metres along a walkable way of each proof's network")
    args = parser.parse_args(argv)
    with connect() as db:
        if args.switch:
            switch(db, args.switch == 'on', args.by, args.request)
            print(json.dumps({'enabled': enabled(db)}))
        elif args.census:
            db.execute('SET TRANSACTION READ ONLY')
            print(json.dumps({'sectors': census(db, along=args.along)}, ensure_ascii=False, indent=1, default=str))
            db.rollback()
        elif args.apply:
            print(json.dumps({'requested': apply(db, by=args.by, request_id=args.request, source=args.source, climbs=args.climb,
                                                 limit=args.limit)}))
        else:
            db.execute('SET TRANSACTION READ ONLY')
            planned = plan(candidates(db, source=args.source, climbs=args.climb))
            print(json.dumps({'rulesTo': rules(), 'enabled': enabled(db), 'sectors': len(planned),
                              'request': sum(len(p['request']) for p in planned), 'listed': sum(len(p['listed']) for p in planned),
                              'plan': planned}, ensure_ascii=False, indent=1, default=str))
            db.rollback()


if __name__ == '__main__':
    main()
