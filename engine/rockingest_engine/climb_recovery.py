"""Assembly findings return to native interpretation, with no invented evidence."""
import json

from . import blobs,knowledge
from .db import audit,digest,stable_id


def pending_key(reason):
    """The shape of a pending recheck, without its wording: sha256 of the sorted (element, pageIds) of its findings.

    The reason is model-written prose that differs per claim and page, so deduping on it wrote one Forca na Verga
    assembly's pending state 15 times in 16 minutes (2026-11-21). Text that carries no findings list keys on nothing."""
    import hashlib
    text = reason or ''
    start = text.find('[')
    try:
        items = json.loads(text[start:]) if start >= 0 else []
    except ValueError:
        items = []
    shape = sorted((str(item.get('element') or ''), sorted(str(page) for page in item.get('pageIds') or []))
                   for item in items if isinstance(item, dict)) if isinstance(items, list) else []
    return hashlib.sha256(json.dumps(shape).encode()).hexdigest()


def recheck(db,identifier,targets,reason,request_id,*,climb_id=None,escalation=False,shared_omission=None,omission=None):
    from .interpretation import request_claim_recheck
    from . import recovery_intents
    intent = recovery_intents.remember(db,identifier,targets,reason,request_id,climb_id=climb_id,escalation=escalation)
    try:
        work = request_claim_recheck(db,identifier,targets,reason,request_id,
            technical=True,identity=True,include_evidence=True,climb_id=climb_id,escalation=escalation)
        recovery_intents.dispatched(db,intent,work)
        if work and omission:
            from .yielded_recovery import handed_to_native
            handed_to_native(db, identifier, omission)
        return work
    except ValueError as error:
        code=str(error)
        if code not in ('recheck_work_in_progress','recheck_requires_interpretation','recheck_requires_existing_claims'):
            raise
        recovery_intents.waiting(db,intent,code)
        # A changed native graph owes fresh recovery, not an absence verdict.
        # Retain this branch's finding without rolling back other ready climbs. Said once per pending state (code and
        # its findings' shape, pending_key), never once per poll: every assembly pass asks again under a new request id, and a climb waiting on
        # Espinhaço's rock identification wrote it every 1-2 min, three at a time (~100 rows/h, b9, 2026-11-20).
        key=pending_key(reason)
        # Grouped readings use synthetic per-climb request ids. Keep the real assessment and
        # its consumer so an idle page can wake each climb that yielded on the same evidence.
        consumer = {'sharedOmission': shared_omission} if shared_omission and code == 'recheck_work_in_progress' else {}
        if consumer:
            key = digest([key, shared_omission])
        if omission and code == 'recheck_work_in_progress':
            from .yielded_recovery import remember
            if not consumer:
                key = digest([key, omission])
            remember(db, identifier, request_id, key, omission)
            consumer['omission'] = omission
        if not db.execute("SELECT 1 FROM audit WHERE action='rocksuite.recheck_pending' AND resource_id=%s AND details->>'code'=%s AND details->>'key'=%s",
                          (identifier,code,key)).fetchone():
            audit(db,None,'rocksuite.recheck_pending',identifier,{'requestId':request_id,'code':code,'key':key,'reason':reason,**consumer})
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
        if covered_original(db,source,targets):
            continue
        recheck(db,row['interpretation_id'],targets,
            'Assembly finding for source climb '+candidate['subjectId']+' at native targets '
            +', '.join(targets)+': '+reason,request_id,climb_id=candidate['id'])


def recheck_whereabouts(db,version_id,candidate):
    if 'rock_position_unresolved' in candidate.get('errors',[]):
        requested=set()
        for record in candidate['records']:
            if record['fields']['kind'] not in ('BOULDER','CLIFF'):
                continue
            spatial=record['fields'].get('spatial',{})
            if spatial.get('point') and spatial.get('precision')!='UNKNOWN' and spatial.get('evidenceIds'):
                continue
            subjects={source['subjectId'] for source in record['fields']['sources']}
            # Outline-created rocks have no native interpretation of their own.
            # Recover the exact earlier readings the verified outline assigned
            # to that rock, including readings whose position is not approved
            # yet and therefore does not appear in the assembled sources.
            subjects.update(reading for reading,place in candidate.get('outlineEvidence',{}).items() if place in subjects)
            for subject in sorted(subjects-requested):
                requested.add(subject)
                recheck_climb(db,version_id,{**candidate,'subjectId':subject},
                    'This physical rock lacks a source-supported point. Inspect the defining originals, maps and '
                    'coordinates for a precise, estimated or sketch position with its actual uncertainty. '
                    'Container pins and text-only whereabouts are not rock coordinates. Preserve unknowns; '
                    'never invent a position to make an import pass.','rock-position')
        return
    recheck_climb(db,version_id,candidate,
        'This climb has no supported whereabouts. Inspect the source for a containing place, '
        'approach description or sketch association. A vague location is enough; a name is not required. '
        'Preserve genuine unknowns and never invent coordinates or missing ancestors.','whereabouts')


# One recovery recheck per (root, coverage original) per root revision (19l; ingestion speed / sidecar-e7, 2026-11-22):
# Penoita MAR26's 23 climbs on one original each asked their own rock recheck over the same
# coverage:icbbd35127eb0cf0 + entity:a + entity:s on root 1dd5ecb3 (four reviews of the page in 30 min, revision
# 45b8b18e unchanged); each review woke every sibling (82 complete-climb runs an hour, none moved). A coverage review
# covers every record on its original, so a sibling's finding asks nothing while the root has an open recheck over that
# original, or a completed one with no revision since. At most once a day the original is asked again regardless, in
# case outside evidence changed (another root's map page, a correction elsewhere).
COVERED_RECHECKS = 50
REALLOW_HOURS = 24


def covered_original(db,root,targets,now=None):
    """Whether these targets' coverage originals are already being, or were at this revision, rechecked on this root."""
    import datetime
    originals={t for t in targets if t.startswith('coverage:')}
    if not originals:
        return False
    from .recovery_stalls import RECHECK_AUDIT
    now=now or datetime.datetime.now(datetime.timezone.utc)
    revised=(db.execute("SELECT max(created_at) AS at FROM audit WHERE resource_id=%s AND action='interpretation.revision'",
                        (str(root['id']),)).fetchone() or {}).get('at')
    for row in db.execute("SELECT details,created_at FROM audit WHERE resource_id=%s AND action=%s ORDER BY id DESC LIMIT %s",
                          (str(root['id']),RECHECK_AUDIT,COVERED_RECHECKS)).fetchall():
        details=row['details'] or {}
        if not originals & set(details.get('targets') or []) or not details.get('workId'):
            continue
        work=db.execute('SELECT receipt IS NULL AS open, completed_at FROM units WHERE id=%s',(details['workId'],)).fetchone()
        if not work:
            continue
        if work['open']:
            return True
        fresh=row['created_at']>now-datetime.timedelta(hours=REALLOW_HOURS)
        if fresh and (revised is None or work['completed_at'] is None or revised<=work['completed_at']):
            return True
    return False


def recheck_rock(db,version_id,candidate):
    recheck_climb(db,version_id,candidate,
        'RockSuite ownership is climb -> boulder or cliff -> sector -> area -> region. '
        'Identify this climb\'s physical rock from the original photograph, map, heading or description. '
        'The rock may be unnamed and only vaguely located. Reuse the same source rock for its neighbouring climbs. '
        'Do not invent a name, coordinates, rock boundary or one artificial rock per climb. '
        'A source-supported rock identity and whereabouts must be established before delivery.','rock')


def recheck_ancestry(db,version_id,candidate,raw_rows):
    """Missing or conflicting parents owe native relationship recovery.

    Target only the published child relationship. The source reviewer must
    resolve it against defining originals; this function creates no parents.
    """
    from .current_publications import active_sql
    from .interpretation import graph_for
    if 'container_ancestry_unresolved' in candidate.get('errors',[]):
        for record in candidate['records']:
            if record['fields']['kind'] not in ('AREA','SECTOR','BOULDER','CLIFF') or record['fields']['parentId']:
                continue
            for source in record['fields']['sources']:
                recheck_climb(db,version_id,{**candidate,'subjectId':source['subjectId']},
                    'The required boulder/cliff -> sector -> area -> region hierarchy is incomplete. '
                    'Reinspect this child\'s defining source and its context for its actual parent. '
                    'Do not invent containers or replace the missing parent with a coordinate.','container-parent')
    available={r['payload']['sourceSubjectId'] for r in raw_rows if r['payload']['operation']=='upsert'}
    conflicts={error.removeprefix('source_parent_conflict:') for error in candidate.get('errors',[])
        if error.startswith('source_parent_conflict:')}
    affected=[];competing=[]
    for row in raw_rows:
        fact=row['payload'];value=fact['value']
        if fact['sourceSubjectId'] not in candidate['dependencies'] or fact['operation']!='upsert' or not isinstance(value,dict):continue
        parent=(value.get('targetSourceSubjectId') if fact['field']=='subject_relation' and value.get('relation')=='parent'
                else (value.get('subject') or {}).get('parentSourceSubjectId') if fact['field']=='spatial_observation' else None)
        if parent and (parent not in available or fact['sourceSubjectId'] in conflicts):
            affected.append(str(row['revision_id']))
            if fact['sourceSubjectId'] in conflicts:
                competing.append((fact['sourceSubjectId'],parent,str(row['revision_id'])))
    if not affected:return
    # The complete competing set, not unrelated ancestor progress, determines
    # whether an already requested comparison needs new source evidence.
    competing=sorted(set(competing))
    choices=db.execute('''SELECT b.source_subject_id,e.key,e.kind,e.name FROM source_entity_bindings b
        JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s
        AND b.source_subject_id=ANY(%s::uuid[]) ORDER BY b.source_subject_id,e.key''',
        (version_id,sorted({parent for _,parent,_ in competing}))).fetchall() if competing else []
    rows=db.execute('''SELECT p.interpretation_id,array_agg(DISTINCT p.target) targets
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE r.id=ANY(%s::uuid[]) AND f.version_id=%s AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+''' GROUP BY p.interpretation_id''',(affected,version_id)).fetchall()
    for row in rows:
        source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['interpretation_id'],)).fetchone()
        if not source or not source['revision_id']:continue
        graph=graph_for(db,source);packet=json.loads(blobs.read(source['evidence_blob']))
        deps=knowledge.dependencies(graph,packet);targets=sorted(set(row['targets'])&deps.keys())
        if not targets:continue
        request_id=stable_id('climb-conflicting-parent-definitions-v1',version_id,row['interpretation_id'],
                            competing,[(target,deps[target]) for target in targets]) if competing else stable_id(
                            'climb-missing-parent-definition-v1',version_id,row['interpretation_id'],
                            [(target,deps[target]) for target in targets])
        reason=('RockSuite assembly found conflicting direct parent statements for the same source subject. '
            'Compare these source relationships and their original definitions: '+json.dumps({
                'relationships':[{'childSourceSubjectId':child,'parentSourceSubjectId':parent,'revisionId':revision}
                    for child,parent,revision in competing],
                'registeredParentSuggestions':choices},default=str)+'. '
            'Determine from the originals whether the parent keys denote the same place, different places, '
            'or an incorrect hierarchy classification. A matching name is a comparison hint, not proof. '
            'Correct this reading to the source-supported direct parent and stable source identity; '
            'never keep a second identity merely because another reading created it. '
            if competing else 'A published parent reference has no current defining source facts for RockSuite assembly. ')
        recheck(db,row['interpretation_id'],targets,reason+
            'Inspect the cited original definitions and compare their registered source identities. '
            'Reuse the actual source-defined parent key when the originals establish the same place; '
            'a read-only context mention alone cannot create a new area or region. '
            'Do not invent an intermediate container or remove a supported parent to pass this check. '
            'Keep genuine missing ancestry explicit and unfinished defining-source work pending.',
            request_id,climb_id=candidate['id'])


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
