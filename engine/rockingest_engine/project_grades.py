"""A grade cell that prints a project marker ("Proj.", "Projecto") states that the climb is a project: the grade is
that printed marker, not an unknown (user decision 2026-11-10 via sidecar-da; Rockexplorer 1.13.52 reads it as the grade
"Proj"). Unknown markers ("Desc.", "??", blank) stay unknown. A marker with a tentative grade ("Proj. (8b?)") is not
a bare project marker and stays as read. Only what the reading recorded is used; nothing a person decided is touched.
"""
import re

PRINTED = 'Proj.'
REASON = "The guide prints a project marker in this grade cell: the climb is a project, and its grade is that marker."
_MARKER = r'proj(?:ecto|eto|\.)?'
_QUOTED = re.compile(rf'[«"\'“‘]\s*{_MARKER}\s*[»"\'”’]', re.I)
_CELL = re.compile(rf'\bGrade:\s*{_MARKER}\s*(?:\||$)', re.I)
_BARE = re.compile(rf'^\s*{_MARKER}\s*$', re.I)
_TENTATIVE = re.compile(rf'[«"\'“‘]\s*{_MARKER}\s*[(~]?\s*\d', re.I)
# The abbreviation itself, unquoted in the reading's own words ("Proj. is printed in place of a grade", "(Proj.)"),
# never followed by a tentative grade; a prose word ("um projeto") is not the printed marker.
_TOKEN = re.compile(r'(?<![\w])[Pp]roj\.(?!\s*[(~]?\s*\d)')


def is_project_marker(value):
    """A bare printed grade marker, without an inferred ascent status."""
    return isinstance(value, str) and bool(_BARE.fullmatch(value))


def prints_project(explanation, cited):
    """Whether the reading recorded a bare project marker for this grade cell."""
    explanation, cited = explanation or '', cited or ''
    # Only the reading's explanation speaks for this cell; the cited text can be a whole page with other entries.
    if _TENTATIVE.search(explanation) or len(cited) <= 40 and _TENTATIVE.search(cited):
        return False
    return bool(_QUOTED.search(explanation) or _CELL.search(cited) or _BARE.match(cited) or _TOKEN.search(explanation))


def candidates(db, version):
    return [row for row in db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS subject_id,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') AS delivered
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND f.field='grade' AND f.subject_kind IN ('problem','route') AND NOT f.superseded AND NOT f.removed
        AND jsonb_typeof(f.value)='object' AND f.value->>'type'='source_alternatives'
        AND coalesce(jsonb_array_length(f.value->'alternatives'),0)=0
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
        ORDER BY f.id""", (version['id'],)).fetchall()
            if prints_project((row['value'] or {}).get('explanation'), (row['citation'] or {}).get('sourceText'))]


def apply(db, version):
    """Restate each bare project-marker grade as the printed marker; deliver only what Rockexplorer holds."""
    from .source_integrity import _copy_fact, _deliver_batches, _subject_of, _withdraw_fact
    changed = []
    for fact in candidates(db, version):
        entity = _subject_of(db, fact['subject_key'])
        if not entity:
            continue
        made = [_copy_fact(db, version, {**fact, 'value': PRINTED, 'uncertain': False}, entity, f'project-grade:{fact["id"]}', REASON),
                _withdraw_fact(db, fact, entity['subject_id'], REASON)]
        if fact['delivered']:
            changed.extend(made)
    if changed:
        _deliver_batches(db, version, changed)
    return changed
