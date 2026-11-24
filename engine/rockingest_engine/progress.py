"""One clock per piece of work, kept apart from the parent that produced it.

A sector inventory, a delivery and a climb row stay the parents. The lines inside
an inventory, each reading of a sector, each requirement and each climb state
change also get a row here, written once. Counting these rows is the statistic.
Opening the parent is not required.
"""


DISPOSITIONS = {
    'SAME_CLIMB': 'line_same_climb',
    'DUPLICATE': 'line_duplicate',
    'NOT_A_CLIMB': 'line_not_a_climb',
    'OUTSIDE_SECTOR': 'line_outside_sector',
    'UNRESOLVED': 'line_unresolved',
}


def mark(db, kind, subject, occurred_at=None):
    """Record one piece. The same kind and subject keep the first clock."""
    db.execute('''INSERT INTO progress_marks(kind,subject,occurred_at)
        VALUES(%s,%s,coalesce(%s::timestamptz,clock_timestamp()))
        ON CONFLICT(kind,subject) DO NOTHING''', (kind, str(subject), occurred_at))


def mark_many(db, rows):
    """Record many pieces. ``rows`` are ``(kind, subject)`` or ``(kind, subject, occurred_at)``."""
    if not rows:
        return
    kinds, subjects, times = [], [], []
    for row in rows:
        kinds.append(row[0])
        subjects.append(str(row[1]))
        times.append(row[2] if len(row) > 2 else None)
    db.execute('''INSERT INTO progress_marks(kind,subject,occurred_at)
        SELECT k,s,coalesce(t,clock_timestamp())
        FROM unnest(%s::text[],%s::text[],%s::timestamptz[]) AS u(k,s,t)
        ON CONFLICT(kind,subject) DO NOTHING''', (kinds, subjects, times))


def inventory_marks(version_id, sector_id, proposal):
    """The sector, each printed line, and each earlier reading's disposition."""
    version, sector = str(version_id), str(sector_id)
    rows = [('sector_adopted', version + ':' + sector)]
    for climb in proposal.get('climbs') or []:
        if climb.get('id'):
            rows.append(('line_found', version + ':' + sector + ':' + str(climb['id'])))
    for reading in proposal.get('readings') or []:
        kind = DISPOSITIONS.get(reading.get('disposition'))
        subject = reading.get('subjectId')
        if kind and subject:
            rows.append((kind, version + ':' + sector + ':' + str(subject)))
    return rows


def rock_marks(version_id, sector_id, proposal):
    """Each listed climb the rock reading placed on a rock."""
    version, sector = str(version_id), str(sector_id)
    rows = []
    for assignment in proposal.get('assignments') or []:
        if assignment.get('climbId') and assignment.get('rockId'):
            rows.append(('rock_placed', version + ':' + sector + ':' + str(assignment['climbId'])))
    return rows


def sector_marks(version_id, nodes):
    """Each sector an adopted outline names. ``nodes`` maps a subject id to its fields."""
    version = str(version_id)
    return [('sector_named', version + ':' + str(subject))
            for subject, fields in (nodes or {}).items() if (fields or {}).get('kind') == 'SECTOR']


def owner_outcome_marks(old_imports, old_revisions, new_imports, new_revisions):
    """Climbs the owner newly holds, newly completed, or revised.

    A climb that arrives already complete gets both clocks. Revisions are one
    clock per new revision, so two updates of one climb stay two pieces.
    """
    if old_imports is None and old_revisions is None:
        return []
    old_complete = {item['id']: item.get('complete') is True for item in old_imports or [] if item.get('id')}
    rows = []
    for item in new_imports or []:
        climb = item.get('id')
        if not climb:
            continue
        if climb not in old_complete:
            rows.append(('first_delivery', str(climb)))
        if item.get('complete') is True and not old_complete.get(climb, False):
            rows.append(('climb_completed', str(climb)))
    for record, revision in (new_revisions or {}).items():
        previous = (old_revisions or {}).get(record)
        if previous is not None and revision != previous:
            rows.append(('climb_update', str(record) + ':' + str(revision)))
    return rows
