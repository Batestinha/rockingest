"""Assembly findings return to native interpretation, with no invented evidence."""
import json

from . import blobs,knowledge
from .db import audit,stable_id


def recheck(db,identifier,targets,reason,request_id,*,climb_id=None):
    from .interpretation import request_claim_recheck
    try:
        return request_claim_recheck(db,identifier,targets,reason,request_id,
            technical=True,identity=True,include_evidence=True,climb_id=climb_id)
    except ValueError as error:
        code=str(error)
        if code not in ('recheck_work_in_progress','recheck_requires_interpretation','recheck_requires_existing_claims'):
            raise
        # A changed native graph owes fresh recovery, not an absence verdict.
        # Retain this branch's finding without rolling back other ready climbs.
        if not db.execute("SELECT 1 FROM audit WHERE action='rocksuite.recheck_pending' AND resource_id=%s AND details->>'code'=%s AND details->>'requestId'=%s",
                          (identifier,code,request_id)).fetchone():
            audit(db,None,'rocksuite.recheck_pending',identifier,{'requestId':request_id,'code':code,'reason':reason})
        return None


def recheck_attachment(db,version_id,revision_id,reason):
    rows=db.execute('''SELECT p.interpretation_id,array_agg(DISTINCT p.target) targets
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE r.id=%s AND f.version_id=%s GROUP BY p.interpretation_id''',(revision_id,version_id)).fetchall()
    for row in rows:
        recheck(db,row['interpretation_id'],row['targets'],
            'RockSuite media assembly needs corrected source evidence: '+reason,
            stable_id('climb-media-recovery',revision_id))


def recheck_climb(db,version_id,candidate,reason,kind):
    """Recover this climb's current source readings, not every ancestor's facts.

    An assembly dependency hash includes shared containers and preparation.
    Their unrelated progress cannot invalidate a completed native recovery of
    this climb. Reuse the request until its actual source targets change.
    """
    from .current_publications import active_sql
    from .interpretation import graph_for

    rows=db.execute('''SELECT p.interpretation_id,array_agg(DISTINCT p.target) targets
        FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed
        AND b.source_subject_id=%s AND '''+active_sql()+'''
        GROUP BY p.interpretation_id''',(version_id,candidate['subjectId'])).fetchall()
    for row in rows:
        source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',
                          (row['interpretation_id'],)).fetchone()
        if not source or not source['revision_id']:continue
        graph=graph_for(db,source);packet=json.loads(blobs.read(source['evidence_blob']))
        deps=knowledge.dependencies(graph,packet)
        targets=sorted(set(row['targets'])&deps.keys())
        if not targets:continue
        request_id=stable_id('climb-'+kind+'-recovery-v2',version_id,candidate['subjectId'],
                            row['interpretation_id'],[(target,deps[target]) for target in targets])
        recheck(db,row['interpretation_id'],targets,
            'Assembly finding for source climb '+candidate['subjectId']+' at native targets '
            +', '.join(targets)+': '+reason,request_id,climb_id=candidate['id'])


def recheck_whereabouts(db,version_id,candidate):
    recheck_climb(db,version_id,candidate,
        'This climb has no supported whereabouts. Inspect the source for a containing place, '
        'approach description or sketch association. A vague location is enough; a name is not required. '
        'Preserve genuine unknowns and never invent coordinates or missing ancestors.','whereabouts')


def recheck_rock(db,version_id,candidate):
    recheck_climb(db,version_id,candidate,
        'RockSuite ownership is climb -> boulder or cliff -> sector -> area -> region. '
        'Identify this climb\'s physical rock from the original photograph, map, heading or description. '
        'The rock may be unnamed and only vaguely located. Reuse the same source rock for its neighbouring climbs. '
        'Do not invent a name, coordinates, rock boundary or one artificial rock per climb. '
        'A source-supported rock identity and whereabouts must be established before delivery.','rock')


def recheck_photo(db,unit,reason):
    targets=db.execute('''SELECT p.interpretation_id,array_agg(DISTINCT p.target) targets
        FROM climb_photo_associations a JOIN source_fact_revisions r ON r.id=a.revision_id
        JOIN interpretation_publications p ON p.fact_id=r.fact_id
        JOIN facts f ON f.id=r.fact_id WHERE a.asset_id=%s AND f.version_id=%s AND NOT f.superseded
        GROUP BY p.interpretation_id''',(unit['input']['assetId'],unit['version_id'])).fetchall()
    for row in targets:
        recheck(db,row['interpretation_id'],row['targets'],
            'RockSuite could not establish an actual rock photograph. Recheck the original image and its crop: '+reason,
            str(unit['id']))
