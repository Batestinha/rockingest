"""Check a finished reading's roped climbing again under the roped reading guidance (plan B4/B7.1, 2026-11-12).

Readings made before the guidance existed filed walls as areas or places and sea stacks as boulders, left routes
of a list page without their sector or cliff, kept a multipitch route's stated style out of its disciplines and
never stated pitch numbers (Cabo da Roca: 113 routes not under a sector or cliff, 134 multipitch routes with no
protection style, 39 pitches with no order). The guidance is now part of every reading's instructions; this
step asks for an independent review of just those older readings that can change, once each.

Only a reading's routes, pitches and cliffs, the containers holding its routes, and the claims of its routes and
pitches are reopened, so a boulder's problems keep their checks, facts and revisions. The review is ordinary
native work: what it finds is repaired and published as any reading is, and nothing is decided for the reviewer.
"""
import json

from . import blobs
from .db import audit

POLICY = 'roped-reading-v1'
# Readings revised from this moment on were made with the guidance in their instructions.
SINCE = '2026-11-13T00:00:00+00:00'
PER_PASS = 8
FIELDS = ('discipline', 'grade', 'grade_system', 'aid_grade', 'pitch_order', 'pitch_count', 'length', 'height', 'source_attribute')
GUIDANCE = '''Roped climbing guidance (2026-11-12). Check these routes, pitches, cliffs and the containers holding
routes against the original source and its structure:
- Roped levels below a sector are sector > cliff > route > pitch. A wall, face, buttress, slab, pillar or sea stack
  holding routes ("parede", "falésia", "esporão", "agulha", "leixão") is a cliff under the sector it stands in, or
  that sector itself when the source gives it its own part of the guide and no sector holds it. It is never an
  area, a place or a boulder; a boulder holds boulder problems.
- Each route belongs to the cliff or sector its own row, column (Sector, Sub-sector, Wall), heading, caption or
  topo names, also on a page listing routes of several sectors. Leave it without a parent only when the source
  names none. Never choose a parent by proximity, page order or name similarity.
- Each discipline the source gives a climb is its own discipline claim: Type Multipitch is multipitch; a Sport or
  bolted style is sport; Traditional, Trad or Adventure is trad. A multipitch route keeps its stated style beside
  multipitch.
- grade_system only where the source names the scale; never from the notation.
- Pitches the source gives individually (L1, L2, "1º largo", a pitch's own grade or length) are pitch entities
  under their route with pitch_order in digits; a route's stated number of pitches is its pitch_count in digits.
  Never infer pitches or a count from a grade sequence, punctuation or line segments.
Raise a finding for each record that differs, citing the source. Keep every supported value, identity and
qualifier; do not change boulders, boulder problems or other records outside these targets.'''


def _needs(graph):
    """Whether this reading's roped climbing is something the guidance can change."""
    entities = {e['id']: e for e in graph['entities']}
    multipitch = {c['subjectId'] for c in graph['claims'] if c['field'] == 'discipline' and c['value'] == 'multipitch'}
    for entity in graph['entities']:
        parent = entities.get(entity['parentId'])
        if entity['kind'] == 'pitch' or entity['kind'] == 'route' and (
                not parent or parent['kind'] not in ('sector', 'cliff') or entity['id'] in multipitch):
            return True
    return False


def targets(graph):
    """The reading's roped records: routes, pitches and cliffs with what holds them, and their routes' and pitches' claims."""
    entities = {e['id']: e for e in graph['entities']}
    roped = {e['id'] for e in graph['entities'] if e['kind'] in ('route', 'pitch', 'cliff')}
    holders = {entities[e]['parentId'] for e in roped if entities[e]['parentId'] in entities}
    claims = {'claim:' + c['id'] for c in graph['claims']
              if c['subjectId'] in roped and entities[c['subjectId']]['kind'] in ('route', 'pitch') and c['field'] in FIELDS}
    return sorted({'entity:' + e for e in roped | holders} | claims)


def due(db, version_id):
    """Finished readings, revised before the guidance, that publish roped climbs and were not yet reviewed under it."""
    return db.execute('''SELECT i.* FROM interpretation_units i JOIN interpretation_revisions v ON v.id=i.revision_id
        WHERE i.version_id=%s AND i.state='complete' AND v.created_at<%s
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL)
        AND EXISTS(SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
            WHERE p.interpretation_id=i.id AND f.subject_kind IN ('route','pitch') AND NOT f.superseded AND NOT f.removed)
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action='interpretation.roped_reading_reviewed'
            AND a.details->>'policy'=%s)
        ORDER BY i.ordinal LIMIT %s FOR UPDATE OF i SKIP LOCKED''', (version_id, SINCE, POLICY, PER_PASS)).fetchall()


def refresh(db, version_id):
    """Queue one guided review for each due reading whose roped climbing the guidance can change."""
    from .interpretation import check_status, findings, graph_for, work
    queued = 0
    for row in due(db, version_id):
        graph = graph_for(db, row)
        packet = json.loads(blobs.read(row['evidence_blob']))
        deps, _ = check_status(db, row, graph, packet)
        reopened = [t for t in targets(graph) if t in deps] if _needs(graph) else []
        work_id = None
        if reopened:
            for target in reopened:
                db.execute("""UPDATE interpretation_checks SET status='pending' WHERE interpretation_id=%s
                    AND target=%s AND dependency_sha256=%s""", (row['id'], target, deps[target]))
            work_id = work(db, row, 'review_interpretation', packet, targets=reopened, findings=findings(db, row['id']),
                           instructions=GUIDANCE, cycle=POLICY)
            # Planned new work, as human feedback is: it starts its own allowance.
            db.execute("""UPDATE interpretation_units SET state='verifying',completed_at=NULL,budget_from=now(),
                settled_revision_id=NULL,technical_blocker=NULL,blocked_at=NULL WHERE id=%s""", (row['id'],))
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s", (version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (version_id,))
            queued += 1
        audit(db, None, 'interpretation.roped_reading_reviewed', row['id'], {
            'policy': POLICY, 'revisionId': str(row['revision_id']), 'targets': reopened, 'workId': str(work_id) if work_id else None,
            'candidateChanged': False, 'nativeChecksAuthored': False, 'humanApprovalCreated': False})
    return queued
