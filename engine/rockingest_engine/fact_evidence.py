"""Share repeated verified evidence without changing a reviewer's exact payload."""
from psycopg.types.json import Jsonb

from .db import audit
from .semantics import normalize

VISUAL_FIELDS = ('topo_line', 'map_position', 'visual_description')
IDENTITY_FIELDS = ('name', 'parent', 'source_label', 'subject_relation')
RECIPE = 'equivalent-fact-values-v2'


def comparison_value(field, value):
    # This key is only for comparison. Exact values, hashes and approvals stay
    # unchanged; a parent key identifies the relationship across display names.
    if field == 'parent' and isinstance(value, dict) and value.get('subjectKey'):
        return {key: item for key, item in value.items() if key != 'name'}
    return normalize(value) if isinstance(value, str) and field not in VISUAL_FIELDS else value


def comparison_sql(alias):
    # Alias is an internal constant, never source or request data.
    return f"""CASE WHEN {alias}.field='parent' AND nullif({alias}.value->>'subjectKey','') IS NOT NULL
        THEN {alias}.value-'name'
        WHEN {alias}.field NOT IN ('topo_line','map_position','visual_description') AND jsonb_typeof({alias}.value)='string'
        THEN to_jsonb(btrim(regexp_replace({alias}.value#>>'{{}}','[[:space:]]+',' ','g')))
        ELSE {alias}.value END"""


def same_marking(left, right):
    """Small box differences are not a second marking; separate photos are."""
    a, b = left.get('locator', {}), right.get('locator', {})
    if left['pageId'] != right['pageId'] or not a.get('imageSha256') or a['imageSha256'] != b.get('imageSha256'):
        return False
    a, b = a.get('region'), b.get('region')
    if not a or not b:
        return False
    intersection = max(0, min(a['x'] + a['width'], b['x'] + b['width']) - max(a['x'], b['x'])) * \
        max(0, min(a['y'] + a['height'], b['y'] + b['height']) - max(a['y'], b['y']))
    area_a, area_b = a['width'] * a['height'], b['width'] * b['height']
    union = area_a + area_b - intersection
    # A label-only citation can lie inside the corresponding full-line citation.
    return min(area_a, area_b) > 0 and (intersection / union >= .65 or intersection / min(area_a, area_b) >= .95)


def reuse(db, version, fact, unit_id):
    """Both interpretations have already passed verification before this runs."""
    visual = fact['field'] in VISUAL_FIELDS or fact['citation'].get('locator', {}).get('region') is not None
    cross_page = bool(version.get('web_recipe')) and not visual
    candidates = db.execute(f'''SELECT f.* FROM facts f
        WHERE f.version_id=%s AND f.subject_key=%s AND f.field=%s AND ({comparison_sql('f')})=%s
        AND f.uncertain=%s AND f.ready AND NOT f.superseded AND NOT f.removed AND f.id<>%s
        AND (%s OR f.page_id=%s)
        ORDER BY EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id) DESC,
            f.created_at,f.id''',
        (version['id'], fact['subject_key'], fact['field'], Jsonb(comparison_value(fact['field'],fact['value'])), fact['uncertain'],
         fact['id'], cross_page, fact['page_id'])).fetchall()
    for prior in candidates:
        if visual:
            if not same_marking(prior['citation'], fact['citation']):
                continue
        elif not cross_page and fact['field'] not in IDENTITY_FIELDS and \
                normalize(prior['citation']['sourceText']) != normalize(fact['citation']['sourceText']):
            continue  # Equal values in differently qualified passages stay separate.
        if prior['evidence_sha256'] != fact['evidence_sha256']:
            db.execute('''INSERT INTO fact_evidence(fact_id,page_id,unit_id,citation,evidence_sha256)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                (prior['id'], fact['page_id'], unit_id, Jsonb(fact['citation']), fact['evidence_sha256']))
        return prior['id']
    return None


def reconcile(db, *, limit=100):
    """Bounded, automatic repair of duplicates accepted before evidence sharing."""
    rows = db.execute(f'''SELECT f.*,v.web_recipe FROM facts f JOIN versions v ON v.id=f.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND f.ready AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
        AND NOT EXISTS(SELECT 1 FROM decision_requests r WHERE r.state='prepared'
            AND r.input->'body'->>'runId'=f.version_id::text AND EXISTS(
                SELECT 1 FROM jsonb_array_elements(r.input->'body'->'decisions') d
                WHERE d->>'factSha256'=f.fact_sha256))
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='fact.evidence_reconciled' AND a.resource_id=f.id AND a.details->>'recipe'=%s)
        AND EXISTS(SELECT 1 FROM facts p WHERE p.version_id=f.version_id AND p.subject_key=f.subject_key
            AND p.page_id=f.page_id AND p.field=f.field AND ({comparison_sql('p')})=({comparison_sql('f')}) AND p.uncertain=f.uncertain
            AND p.ready AND NOT p.superseded AND NOT p.removed AND (p.created_at,p.id)<(f.created_at,f.id))
        ORDER BY f.created_at,f.id LIMIT %s FOR UPDATE OF v,f SKIP LOCKED''', (RECIPE,limit)).fetchall()
    for fact in rows:
        shared = reuse(db, {'id': fact['version_id'], 'web_recipe': fact['web_recipe']}, fact, fact['unit_id'])
        if shared:
            # Retain the duplicate, its native receipt and every citation for audit.
            db.execute('''INSERT INTO fact_evidence(fact_id,page_id,unit_id,citation,evidence_sha256)
                SELECT %s,page_id,unit_id,citation,evidence_sha256 FROM fact_evidence WHERE fact_id=%s
                ON CONFLICT DO NOTHING''', (shared, fact['id']))
            db.execute('UPDATE facts SET superseded=true WHERE id=%s', (fact['id'],))
        audit(db, None, 'fact.evidence_reconciled', fact['id'],
              {'versionId': str(fact['version_id']), 'sharedFactId': str(shared) if shared else None, 'recipe': RECIPE,
               'summary': f"Combined repeated evidence for {fact['subject_name']} · {fact['field']} into one review item; all citations retained." if shared else None,
               'primaryPayloadUnchanged': True})
