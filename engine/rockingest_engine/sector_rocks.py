"""Where written directions to a sector with neither border nor point arrive: its positioned rocks (train 20, E′).

The assembler aims such a walk at the sector's rock nearest the parking (climb-assembly source-access sectorEntry). Every
climb of a sector must state the same approach, so the rocks are the sector's, not the climb's own context: the engine
passes them per sector subject, for the outline node and every reading the outline assigns to it alike.

Only a real position is a walk's target (sidecar-e7's rulings, 2026-11-22):
- a NON-sketch position (printed coordinates, a linked map's pin, GPS, a person's) first: when a sector has any, only those;
- else a sketch FITTED to independent controls, only when its stated uncertainty is at most FITTED_METRES: a walk aimed
  at a rock 300 m off can take the wrong trail;
- never a sketch placed only by its arrangement around a named place (warning sketch_arrangement_only, operation
  "... scale and direction are unknown"), and never a very rough position (over VERY_ROUGH_METRES).
Every rock of Pedra do Urso's three sheets, Gigante, Penha and mito-alentejano, and 189 of Penoita's 230, are
arrangement-only: those sectors get no generated walk until their sheets are calibrated for real.

One version's map is read in two indexed queries (entities_version, facts_version_field_active) and kept for
TTL_SECONDS per process: assembly asks for it once per climb.
"""
import time

ARRANGEMENT_ONLY = 'sketch_arrangement_only'
FROM_SKETCH = 'approximate_position_from_sketch'
UNKNOWN_FRAME = 'scale and direction are unknown'
FITTED_METRES = 100.0
# A sector's own label on a sheet fitted for real (scale bar, north arrow, a mapped road) sits beside its drawn rocks, not on
# their centre: when none of its rocks qualifies, that label qualifies as the walk's target, at its stated doubt plus this
# allowance, under the same FITTED_METRES bar (sidecar-e7, 2026-11-22: Pedra do Urso's sheets).
LABEL_OFFSET_METRES = 50.0
VERY_ROUGH_METRES = 500.0
ROCK_KINDS = ('boulder', 'cliff')
DEPTH = 3            # a rock may sit under a place or sub-sector inside its sector
MOST = 2000          # the assembler's bound per sector
TTL_SECONDS = 120
_cache = {}


def classify(value):
    """('non_sketch' | 'fitted', [lon, lat]) for an observation a walk may aim at, else None."""
    if not isinstance(value, dict) or value.get('role') != 'subject_position':
        return None
    normalization = value.get('normalization') or {}
    warnings = normalization.get('warnings') or []
    if ARRANGEMENT_ONLY in warnings or UNKNOWN_FRAME in str(normalization.get('operation') or ''):
        return None
    geometry = (value.get('normalized') or {}).get('geometry') or {}
    point = geometry.get('coordinates') if geometry.get('type') == 'Point' else None
    if not (isinstance(point, list) and len(point) == 2 and all(isinstance(c, (int, float)) for c in point)):
        return None
    if not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
        return None
    metres = (value.get('positionalUncertainty') or {}).get('horizontalMetres')
    metres = float(metres) if isinstance(metres, (int, float)) else None
    if metres is not None and metres > VERY_ROUGH_METRES:
        return None
    if FROM_SKETCH in warnings:
        if metres is None or metres > FITTED_METRES:
            return None
        tier = 'fitted'
    else:
        tier = 'non_sketch'
    return tier, [round(float(point[0]), 7), round(float(point[1]), 7)]


def label_target(value):
    """A sector's own position from a FITTED sheet that may be a walk's target: [lon, lat], else None."""
    found = classify(value)
    if not found or found[0] != 'fitted':
        return None  # A non-sketch sector point is the assembler's own sectorPoint; an arrangement never qualifies.
    metres = (value.get('positionalUncertainty') or {}).get('horizontalMetres')
    return found[1] if isinstance(metres, (int, float)) and metres + LABEL_OFFSET_METRES <= FITTED_METRES else None


def best(points):
    """The points a walk may aim at, from (tier, point) pairs: the non-sketch ones when there are any, else the fitted."""
    for tier in ('non_sketch', 'fitted'):
        chosen = sorted({tuple(p) for t, p in points if t == tier})
        if chosen:
            return [list(p) for p in chosen][:MOST]
    return []


def rocks_by_entity(entities, positions):
    """{container entity key: {(tier, (lon, lat))}} for the rocks within DEPTH levels below it.

    ``entities`` are (key, parent_key, kind); ``positions`` maps a rock entity key to (tier, point)."""
    parent = {e[0]: e[1] for e in entities}
    found = {}
    for key, _parent, kind in entities:
        if kind not in ROCK_KINDS or key not in positions:
            continue
        tier, point = positions[key]
        above, seen = parent.get(key), set()
        for _ in range(DEPTH):
            if not above or above in seen:
                break
            seen.add(above)
            found.setdefault(above, set()).add((tier, tuple(point)))
            above = parent.get(above)
    return found


def version_map(db, version_id, *, clock=None):
    """(container key -> {(tier, point)}, subject -> entity keys, rock key -> (tier, point), sector subjects,
    sector key -> its own fitted label point), cached."""
    now = (clock or time.monotonic)()
    hit = _cache.get(str(version_id))
    if hit and now - hit[0] < TTL_SECONDS:
        return hit[1]
    rows = db.execute('''SELECT e.key::text AS key, e.parent_key::text AS parent, e.kind, b.source_subject_id::text AS subject
        FROM entities e LEFT JOIN source_entity_bindings b ON b.entity_key=e.key WHERE e.version_id=%s''', (version_id,)).fetchall()
    positions, labels, seen = {}, {}, set()
    # Newest first per subject; its first observation a walk may aim at is its position.
    for row in db.execute('''SELECT f.subject_key::text AS key, f.subject_kind AS kind, f.value FROM facts f WHERE f.version_id=%s
            AND f.field='spatial_observation' AND f.subject_kind=ANY(%s) AND NOT f.superseded AND NOT f.removed
            ORDER BY f.subject_key, f.created_at DESC, f.id''', (version_id, [*ROCK_KINDS, 'sector'])).fetchall():
        if row['kind'] == 'sector':
            if row['key'] not in seen:
                target = label_target(row['value'])
                if target:
                    labels[row['key']] = target
                    seen.add(row['key'])
            continue
        if row['key'] not in positions:
            found = classify(row['value'])
            if found:
                positions[row['key']] = found
    entities = sorted({(r['key'], r['parent'], r['kind']) for r in rows})
    subjects = {}
    for row in rows:
        if row['subject']:
            subjects.setdefault(row['subject'], set()).add(row['key'])
    sectors = {r['subject'] for r in rows if r['subject'] and r['kind'] == 'sector'}
    result = (rocks_by_entity(entities, positions), subjects, positions, sectors, labels)
    _cache[str(version_id)] = (now, result)
    return result


def sector_groups(structure, subjects):
    """{subject: every subject of the same sector place} for the given subjects: an outline node and its readings."""
    nodes = (structure or {}).get('nodes') or {}
    legacy = (structure or {}).get('legacy') or {}
    groups = {}
    for subject in subjects:
        node = subject if subject in nodes else legacy.get(subject)
        group = {subject}
        if node:
            group |= {node} | {reading for reading, place in legacy.items() if place == node}
        groups[subject] = group
    return groups


def for_subjects(db, version_id, structure, subjects, *, clock=None):
    """{subject: the rock points a walk to that sector may aim at} for those of ``subjects`` that have any; {} otherwise."""
    by_container, entity_keys, positions, sectors, labels = version_map(db, version_id, clock=clock)
    rocks_of = (structure or {}).get('legacyRocks') or {}
    nodes = (structure or {}).get('nodes') or {}
    # Only a sector's walk arrives at rocks: an area above them would only enlarge every climb's input.
    wanted = sorted({s for s in subjects if s in sectors or (nodes.get(s) or {}).get('kind') == 'SECTOR'})
    out = {}
    for subject, group in sector_groups(structure, wanted).items():
        points = set()
        for member in group:
            for key in entity_keys.get(member, ()):
                points |= by_container.get(key, set())
        # A rock the verified outline placed inside this sector counts wherever its reading's own parent was.
        for rock, sector in rocks_of.items():
            if sector in group:
                for key in entity_keys.get(rock, ()):
                    if key in positions:
                        points.add((positions[key][0], tuple(positions[key][1])))
        chosen = best(points)
        if not chosen:
            # No qualifying rock: the sector's own label on a sheet fitted for real (LABEL_OFFSET_METRES).
            chosen = sorted({tuple(labels[key]) for member in group for key in entity_keys.get(member, ()) if key in labels})
            chosen = [list(p) for p in chosen][:MOST]
        if chosen:
            out[subject] = chosen
    return out
