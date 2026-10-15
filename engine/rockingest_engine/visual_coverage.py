"""Require explicit visual coverage checks, including printed attributes."""
from psycopg.types.json import Jsonb

from .db import add_unit, audit, schedule_next
from .image_scope import EDITABLE

RECIPE = 'visual-feature-coverage-v2'
CATEGORIES = ('markings', 'printedAttributes', 'relationships')
RULES = '''
Audit the whole TARGET VISUAL REGION, not only the candidate's selected boxes.
Return visualCoverage with a source-specific assessment for each category:
- markings: numbered AND lettered lines, variants, map labels, symbols and legends;
- printedAttributes: all meaningful printed grades, free/aid alternatives, lengths,
  heights, distances and access/hazard notes. Correct line numbers alone do not
  establish coverage. Read annotations along the lines, not just their endpoints;
- relationships: attribution to actual subjects, containing rocks/sectors/routes,
  pitch/section scope, and connections between legends and detailed entries.
Use status=complete only when the candidate covers the applicable evidence,
missing when anything applicable is omitted, or not_present when this category
does not occur in this target. Give a concrete source-based reason for each.
Any missing category requires accepted=false and actionable issues. Written
context identifies subjects; it is not extra coverage for an image subdivision.
Judge ownership by feature centres and keep complete supporting boxes. Earlier
acceptance is not proof that another category of image information was checked.
'''


def schema(base):
    from .semantics import obj, STRING
    check = obj({'status': {'type':'string','enum':['complete','missing','not_present']},
                 'reason': STRING})
    return obj({**base['properties'], 'visualCoverage': obj({key:check for key in CATEGORIES})})


def validate(assessment):
    checks = assessment['visualCoverage']
    if any(not checks[key]['reason'].strip() for key in CATEGORIES):
        raise ValueError('semantic_review_visual_coverage_reason_missing')
    if any(checks[key]['status']=='missing' for key in CATEGORIES) and (
            assessment['accepted'] or not assessment['issues']):
        raise ValueError('semantic_review_visual_coverage_incomplete')


# Finished sources retain their existing qualification. In-progress sources
# must close old visual checks under the current contract before completion.
# V1 already checked every category. Subdivisions need the expanded reading
# context even when every selected box fits inside: a neighbouring line or label
# can establish ownership. Also recheck boxes crossing a full region's boundary.
ELIGIBLE = '''v.current AND v.complete_at IS NULL AND s.retired_at IS NULL
    AND u.kind='verify' AND u.input ? 'visualBounds' AND u.input ? 'candidateBlob'
    AND u.receipt->'assessment'->>'accepted'='true'
    AND u.receipt->>'visualCoverageRecipe' IS DISTINCT FROM %s
    AND (u.receipt->>'visualCoverageRecipe' IS DISTINCT FROM 'visual-feature-coverage-v1'
        OR coalesce((u.input->>'visualDepth')::int,0)>0
        OR EXISTS(SELECT 1 FROM facts f WHERE f.unit_id=u.id AND NOT f.superseded AND NOT f.removed AND (
            (f.citation#>>'{locator,region,x}')::float < (u.input#>>'{visualBounds,x}')::float - 1e-7
            OR (f.citation#>>'{locator,region,y}')::float < (u.input#>>'{visualBounds,y}')::float - 1e-7
            OR (f.citation#>>'{locator,region,x}')::float + (f.citation#>>'{locator,region,width}')::float
                > (u.input#>>'{visualBounds,x}')::float + (u.input#>>'{visualBounds,width}')::float + 1e-7
            OR (f.citation#>>'{locator,region,y}')::float + (f.citation#>>'{locator,region,height}')::float
                > (u.input#>>'{visualBounds,y}')::float + (u.input#>>'{visualBounds,height}')::float + 1e-7)))
    AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='evidence.visual_coverage_check'
        AND a.resource_id=u.id)'''


def pending_count(db, version_id):
    return db.execute('''SELECT count(*) AS n FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE u.version_id=%s AND '''+ELIGIBLE,
        (version_id,RECIPE)).fetchone()['n']


def partition_targets(db, targets, axis, cut):
    """Retire each old fact only after its owning child passes native review.

    Geometry assigns visual facts. Shared context facts belong to the first
    child; sibling candidates still include their own required parent chains.
    Each target is owned once, so one accepted child cannot retire the other
    child's old visual evidence while that child's review is still pending.
    """
    groups = [[],[]]
    size = 'width' if axis=='x' else 'height'
    for fact in db.execute('''SELECT f.id,f.citation->'locator'->'region' AS region
        FROM facts f WHERE f.id=ANY(%s::uuid[]) AND '''+EDITABLE,(targets,)).fetchall():
        region=fact['region']
        owner=int(region is not None and region[axis]+region[size]/2>=cut)
        groups[owner].append(str(fact['id']))
    return groups


def retire_redundant_checks(db):
    """Follow the first replacement, never recheck an obsolete ancestor again.

    A prior upgrade's pending descendants already cover its original scope.
    Preserve every started attempt; only redundant, unclaimed checks created by
    this recipe can be replaced with a receipt pointing at the earlier work.
    No fact is approved, removed, or edited by this bookkeeping repair.
    """
    rows = db.execute('''SELECT u.id,u.version_id,prior.details->>'childUnit' AS replacement
        FROM audit a JOIN units u ON u.id=(a.details->>'childUnit')::uuid
        JOIN LATERAL (SELECT old.details FROM audit old
            JOIN units replacement ON replacement.id=(old.details->>'childUnit')::uuid
            WHERE old.action='evidence.visual_coverage_check' AND old.resource_id=a.resource_id
              AND old.id<a.id AND replacement.version_id=u.version_id
            ORDER BY old.id LIMIT 1) prior ON true
        WHERE a.action='evidence.visual_coverage_check' AND a.details->>'recipe'=%s
          AND u.receipt IS NULL AND u.workflow_id IS NULL
          AND NOT EXISTS(SELECT 1 FROM agent_attempts attempt WHERE attempt.unit_id=u.id)
        ORDER BY u.ordinal LIMIT 32 FOR UPDATE OF u SKIP LOCKED''',(RECIPE,)).fetchall()
    for row in rows:
        receipt={'replacedByVisualCoverageCheck':row['replacement'],
                 'reason':'The original review already has native replacement work.'}
        db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
                   (Jsonb(receipt),row['id']))
        audit(db,None,'evidence.visual_coverage_replacement',row['id'],receipt)
    for version_id in {row['version_id'] for row in rows}:
        schedule_next(db,version_id)


def schedule(db):
    retire_redundant_checks(db)
    rows = db.execute('''SELECT u.id,u.version_id FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE '''+ELIGIBLE+'''
        ORDER BY u.ordinal LIMIT 4 FOR UPDATE OF v,u SKIP LOCKED''',(RECIPE,)).fetchall()
    for row in rows:
        unit = db.execute('SELECT * FROM units WHERE id=%s',(row['id'],)).fetchone()
        targets = [str(f['id']) for f in db.execute('''SELECT f.id FROM facts f WHERE f.unit_id=%s
            AND NOT f.superseded AND NOT f.removed AND '''+EDITABLE,(unit['id'],)).fetchall()]
        data = {k:v for k,v in unit['input'].items() if k not in (
            'issues','reviewObligations','reviewFeedbackRecipe','identityAnchors','identityReviewRecipe','identityConflicts')}
        data.update(visualCoverageCheck=RECIPE,visualDetail=True,targetIds=targets,repairRound=0,
                    repairCandidates=[],repairIssueHashes=[])
        from .identity_feedback import attach
        data = attach(db,unit['version_id'],data)
        child = add_unit(db,unit['version_id'],'verify',f'{RECIPE}:{unit["id"]}',data)
        db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])',(targets,))
        audit(db,None,'evidence.visual_coverage_check',unit['id'],{
            'recipe':RECIPE,'childUnit':child,'targetIds':targets,
            'summary':'Independently checking markings, printed attributes and relationships against original image evidence.'})
        schedule_next(db,unit['version_id'])
