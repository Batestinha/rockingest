"""Native semantic checks for geographic entities named after metadata headings."""
import re

from .db import add_unit, audit, schedule_next

RECIPE = 'metadata-heading-identity-v1'
HEADING = r'(^|[[:space:]])(coord[.]?|coordinates|coordenadas|latitude|longitude)([[:space:].]|$)'
ELIGIBLE = '''u.kind='verify' AND u.receipt->'assessment'->>'accepted'='true'
    AND NOT (u.input ? 'identityHeadingCheck') AND u.input ? 'candidateBlob'
    AND EXISTS(SELECT 1 FROM facts f JOIN entities e ON e.version_id=f.version_id AND e.key=f.subject_key
        WHERE f.unit_id=u.id AND f.ready AND NOT f.superseded AND NOT f.removed
        AND e.kind IN ('area','sector','boulder','place') AND lower(e.name) ~ %s
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id))
    AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='identity.heading_check' AND a.resource_id=u.id
        AND a.details->>'recipe'=%s)'''


def defer_incoming(db, unit, result):
    """An ambiguous new heading receives its focused check before exposure."""
    if unit['input'].get('identityHeadingCheck') or not result.get('assessment',{}).get('accepted'):
        return None
    if any(e['kind'] in ('area','sector','boulder','place') and
           re.search(r'\b(?:coord\.?|coordinates|coordenadas|latitude|longitude)\b',e['name'],re.I)
           for e in result.get('entities',[])):
        return add_unit(db,unit['version_id'],'verify',f'{RECIPE}:{unit["id"]}',
                        {**unit['input'],'identityHeadingCheck':RECIPE})
    return None


def pending_count(db, version_id):
    return db.execute('SELECT count(*) AS n FROM units u WHERE u.version_id=%s AND '+ELIGIBLE,
                      (version_id, HEADING, RECIPE)).fetchone()['n']


def schedule(db):
    rows=db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL AND '''+ELIGIBLE+'''
        ORDER BY u.ordinal LIMIT 8 FOR UPDATE OF v,u SKIP LOCKED''',(HEADING,RECIPE)).fetchall()
    for unit in rows:
        targets=[str(f['id']) for f in db.execute('''SELECT f.id FROM facts f WHERE f.unit_id=%s
            AND NOT f.superseded AND NOT f.removed
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
            AND NOT EXISTS(SELECT 1 FROM decision_requests r WHERE r.state='prepared'
                AND r.input->'body'->>'runId'=f.version_id::text AND EXISTS(
                    SELECT 1 FROM jsonb_array_elements(r.input->'body'->'decisions') d
                    WHERE d->>'factSha256'=f.fact_sha256))''',(unit['id'],)).fetchall()]
        child=add_unit(db,unit['version_id'],'verify',f'{RECIPE}:{unit["id"]}',
            {**unit['input'],'identityHeadingCheck':RECIPE,'targetIds':targets})
        if targets:
            db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])',(targets,))
        audit(db,None,'identity.heading_check',unit['id'],{'recipe':RECIPE,'childUnit':child,'targetIds':targets})
        schedule_next(db,unit['version_id'])
