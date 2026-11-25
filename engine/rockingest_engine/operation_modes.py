"""Operation modes: the one authority on how much of Rockingest's work waits for a person.

The user decided on 2026-11-20 that Rockingest runs in one of three modes:

- ``review_all``: every climb waits for a person. Each import proposal is reviewed record by
  record, and no Raw Fact is approved automatically.
- ``review_doubts``: how Rockingest worked until then. A source that approves automatically
  imports its clean climbs unattended, and a person reviews only the climbs with a reading the
  checks could not settle. A source whose automatic approval is off still needs a person for
  every climb.
- ``automatic``: no human review inside Rockingest. Every source is processed unattended and
  every verified reading is approved automatically. A markable reading the checks could not
  verify is delivered with an ``unverified`` mark, and the climb's ``assembly.humanReview`` is
  ``REQUIRED`` when ``review_doubts`` would have asked a person, so Rockdev holds it until
  submit. Identity, containment, geometry and position stay held
  (``awaiting_unverified_marking``): a plain value of those is never delivered.
  Unfinished technical work still holds a climb.

Everything that decides whether something waits for a person asks this module: automatic fact
approval (auto_publish), the import-proposal gate (climb_proposals.mode), a source's unattended
processing (photo cleanup, maps, access readings), the views and the switch below. A source's
own ``auto_publish`` setting is read here and nowhere else in those decisions.
"""
import json

from .db import audit

MODES = ('review_all', 'review_doubts', 'automatic')
DEFAULT = 'review_doubts'
# The note on every decision automatic mode makes ("Automatic: …"), so its approvals stay
# distinguishable from the clean-fact approvals of the review modes.
AUTOMATIC_REASON = 'automatic mode, no human review'
_MODE = '(SELECT operation_mode FROM settings WHERE id=1)'
# The owner, RockDB and Rockdev show a value as unverified, and pending_delivery stamps that mark
# before a doubtful reading can leave. Automatic mode therefore delivers markable doubts instead
# of holding them. review_all and review_doubts do not consult this flag, so deploying the image
# does not start pending deliveries: that starts when the operation mode is switched to automatic.
DOUBTS_MARKED = True
# review_need's answer in automatic mode while DOUBTS_MARKED is false: no person reviews anything,
# but a climb with an unverified reading waits (climb_proposals.mark).
UNVERIFIED = 'unverified'


def current(db):
    row = db.execute('SELECT operation_mode FROM settings WHERE id=1').fetchone()
    return row['operation_mode'] if row and row['operation_mode'] in MODES else DEFAULT


def source_automatic_sql(source='s'):
    """SQL: the source's own setting, approve clean facts automatically (a guidebook PDF by default)."""
    return f"coalesce({source}.auto_publish,{source}.kind='file')"


def unattended_sql(source='s'):
    """SQL: the source is processed without waiting for a person (photo cleanup, maps, access).

    Processing is not review: both review modes keep a source's own setting here."""
    return f"({_MODE}='automatic' OR {source_automatic_sql(source)})"


def approves_sql(source='s'):
    """SQL: Rockingest may approve this source's facts itself."""
    return (f"(CASE {_MODE} WHEN 'automatic' THEN true WHEN 'review_all' THEN false "
            f"ELSE {source_automatic_sql(source)} END)")


def automatic(db):
    return current(db) == 'automatic'


def approves_doubts(db):
    """Readings the checks could not verify are approved too: only in automatic mode, and only once
    the apps can mark them as unverified."""
    return DOUBTS_MARKED and automatic(db)


def review_need(db, version_id):
    """What a person must review before this version's climbs are imported.

    None: nothing (automatic mode once unverified values can be marked, or proposal review off,
    where Raw Fact review applies); 'source': every record of every climb; 'doubts': only readings
    the checks could not settle; UNVERIFIED: nobody, but a climb with an unverified reading waits."""
    from .climb_proposals import enabled as proposal_review
    mode = current(db)
    if mode == 'automatic':
        return None if DOUBTS_MARKED else UNVERIFIED
    if not proposal_review(db):
        return None
    if mode == 'review_all':
        return 'source'
    row = db.execute(f'''SELECT {source_automatic_sql()} automatic FROM versions v
        JOIN sources s ON s.id=v.source_id WHERE v.id=%s''', (version_id,)).fetchone()
    if not row:
        return None
    return 'doubts' if row['automatic'] else 'source'


def describe(db):
    """What the screens show: the mode, and whether people review proposals or Raw Facts."""
    from .climb_proposals import enabled as proposal_review
    return {'mode': current(db), 'proposalReview': proposal_review(db)}


# Climbs a switch changes at once: those held for a person (a proposal review or an approval),
# and those of sources whose automatic approval is off, whose review and processing change with
# the mode. Every other climb takes the new mode on its next ordinary turn: thousands of
# re-assemblies at once would hold the climb queue for days (2026-11-19).
AFFECTED = '''v.current AND w.state NOT IN ('imported','withdrawn','superseded') AND (
    EXISTS(SELECT 1 FROM sources s WHERE s.id=w.source_id AND NOT ''' + source_automatic_sql() + ''')
    OR w.blocker ? 'required_processing_pending'
    OR EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) b(code) WHERE b.code LIKE 'awaiting\\_human\\_review%%'))'''


def automatic_preview(db):
    """Read-only, per source: the undecided ready readings automatic mode would approve (an upper
    bound: technical holds still apply), those it holds as unverified until the apps can mark them,
    and the distinct climbs the approvals would wake."""
    from .auto_publish import doubt
    from .climb_requirements import current_generation_sql
    held = 'false' if DOUBTS_MARKED else doubt('f.')
    return db.execute(f'''WITH undecided AS MATERIALIZED (
            SELECT f.version_id,f.subject_key,count(*) FILTER (WHERE NOT {held}) n,count(*) FILTER (WHERE {held}) unverified
            FROM facts f JOIN versions v ON v.id=f.version_id AND v.current
            JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
            WHERE NOT f.superseded AND NOT f.removed AND f.ready AND f.delivery_revision_id IS NOT NULL
            AND f.inherited_decision_id IS NULL AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            GROUP BY 1,2),
        subjects AS MATERIALIZED (SELECT DISTINCT u.version_id,b.source_subject_id::text subject
            FROM undecided u JOIN source_entity_bindings b ON b.entity_key=u.subject_key WHERE u.n>0),
        woken AS MATERIALIZED (
            SELECT w.version_id,w.id FROM subjects x JOIN climb_work w ON w.version_id=x.version_id AND w.subject_id::text=x.subject
            UNION SELECT w.version_id,w.id FROM subjects x
            JOIN climb_requirements r ON r.input->>'subjectId'=x.subject AND left(r.kind,9)<>'omission:'
            JOIN climb_dependencies d ON d.requirement_id=r.id
            JOIN climb_work w ON w.id=d.work_id AND w.version_id=x.version_id AND d.generation={current_generation_sql()})
        SELECT s.id source_id,s.display_name,{source_automatic_sql()} automatic_approval,
            (SELECT sum(n) FROM undecided u WHERE u.version_id=v.id)::int readings,
            (SELECT sum(unverified) FROM undecided u WHERE u.version_id=v.id)::int unverified_held,
            (SELECT count(*) FROM woken k WHERE k.version_id=v.id)::int climbs
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
            AND EXISTS(SELECT 1 FROM undecided u WHERE u.version_id=v.id)
        ORDER BY climbs DESC,readings DESC''').fetchall()


def switch(db, target, reason, request_id, *, apply=False):
    """Change the operation mode; read-only unless apply.

    Recorded decisions stay valid history either way. Leaving a review mode for automatic
    supersedes the proposals awaiting review: their climbs assemble again and are imported
    without review. Approvals automatic mode made stay approvals in a review mode."""
    if target not in MODES:
        raise ValueError('operation_mode_unknown')
    if not reason.strip() or not request_id.strip():
        raise ValueError('operation_mode_switch_incomplete')
    previous = current(db)
    climbs = db.execute('SELECT count(*) n FROM climb_work w JOIN versions v ON v.id=w.version_id WHERE ' + AFFECTED).fetchone()['n']
    proposals = db.execute("SELECT count(*) n FROM climb_proposals WHERE state='awaiting_review'").fetchone()['n']
    held_sources = db.execute(f'''SELECT count(*) n FROM sources s WHERE s.retired_at IS NULL
        AND NOT {source_automatic_sql()}''').fetchone()['n']
    # Readings no decision covers yet: the ones automatic mode approves (with the clean ones the
    # review modes would approve anyway), once their technical work is finished.
    undecided = db.execute('''SELECT count(*) n FROM facts f JOIN versions v ON v.id=f.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE NOT f.superseded AND NOT f.removed AND f.ready AND f.delivery_revision_id IS NOT NULL
        AND f.inherited_decision_id IS NULL AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)''').fetchone()['n']
    result = {'requestId': request_id, 'from': previous, 'to': target, 'reason': reason, 'applied': apply,
              'climbsToReassemble': climbs, 'proposalsAwaitingReview': proposals,
              'sourcesWithAutomaticApprovalOff': held_sources, 'undecidedReadyFacts': undecided}
    if target == 'automatic' and not apply:
        # What the pace (auto_publish.WAKE_BUDGET) spreads out: readings and the climbs they wake.
        result['bySource'] = [{**r, 'source_id': str(r['source_id'])} for r in automatic_preview(db)]
    if apply and previous != target:
        db.execute('UPDATE settings SET operation_mode=%s,updated_at=now() WHERE id=1', (target,))
        db.execute('''UPDATE climb_work w SET generation=generation+1,updated_at=now() FROM versions v
            WHERE v.id=w.version_id AND ''' + AFFECTED)
        if target == 'automatic':
            db.execute("UPDATE climb_proposals SET state='superseded',updated_at=now() WHERE state='awaiting_review'")
        audit(db, None, 'operation_mode.switched', None, {**result, 'humanApprovalCreated': False})
    return result


def main():
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=switch.__doc__)
    parser.add_argument('--mode', choices=MODES, help='the mode to switch to; omitted, the current mode is shown')
    parser.add_argument('--reason', default='')
    parser.add_argument('--request-id', default='')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with connect() as db:
        if args.mode is None:
            print(json.dumps(describe(db), indent=2))
            return
        print(json.dumps(switch(db, args.mode, args.reason, args.request_id, apply=args.apply), indent=2))


if __name__ == '__main__':
    main()
