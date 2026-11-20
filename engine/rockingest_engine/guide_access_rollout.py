"""Preview or enqueue one bounded page of existing climbs for normal access/map assembly."""
import argparse
import json
from uuid import UUID

from .operation_modes import unattended_sql
from .db import audit, connect, digest
from .climb_assembly import request, source_rebuild_held

ACTION = 'climb.guide_access_reassembly.v1'


def run(db, version, after=None, limit=50, expected=None):
    if not 1 <= limit <= 100:
        raise ValueError('page_size_out_of_bounds')
    if expected:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (ACTION + str(version),))
        receipt = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'sha256'=%s",
                             (version, ACTION, expected)).fetchone()
        if receipt:
            return {**receipt['details'], 'replayed': True}
    source = db.execute("""SELECT v.source_id,v.sha256 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND s.retired_at IS NULL AND """+unattended_sql(),
                        (version,)).fetchone()
    if not source or source_rebuild_held(db, source['source_id']):
        raise ValueError('current_released_version_required')
    rows = db.execute("""SELECT w.subject_id,w.climb_id,w.generation FROM climb_work w JOIN sources s ON s.id=w.source_id
        WHERE w.version_id=%s AND w.climb_id IS NOT NULL AND w.state NOT IN ('withdrawn','superseded')
        AND (%s::uuid IS NULL OR w.subject_id>%s::uuid)
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        ORDER BY w.subject_id LIMIT %s""", (version, after, after, limit+1)).fetchall()
    items = [{'subjectId':str(r['subject_id']), 'climbId':r['climb_id'], 'generation':r['generation']} for r in rows[:limit]]
    page = {'versionId':str(version), 'sourceSha256':source['sha256'], 'after':str(after) if after else None,
            'items':items,'next':items[-1]['subjectId'] if len(rows)>limit else None}
    sha = digest(page)
    if expected and sha != expected:
        raise ValueError('preview_changed')
    result = {**page,'sha256':sha,'applied':bool(expected)}
    if expected:
        if items:
            request(db,version,subjects=[r['subjectId'] for r in items])
        audit(db,None,ACTION,version,result)
    return result


def reviewed_maps(db,version,subject,owner_proof,expected=None):
    """Release only the named protected set against a fresh owner binding and complete verified inventory."""
    from . import source_maps as maps, source_map_adoption as adoption, source_map_figures as figures
    if expected:
        maps.lock_version(db,version)
    source = db.execute('SELECT source_id FROM versions WHERE id=%s',(version,)).fetchone()
    if not source or source_rebuild_held(db,source['source_id']):
        raise ValueError('current_released_version_required')
    edition = adoption._source(db,source['source_id'],version)
    binding = adoption.owner_binding(owner_proof,edition['id'],str(subject))
    contexts = db.execute("""SELECT e.key,e.kind FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND b.source_subject_id=%s AND e.kind IN ('region','area','sector')""",(version,subject)).fetchall()
    if len(contexts)!=1:
        raise ValueError('unique_map_subject_required')
    key = contexts[0]['key']
    if not maps.held(db,version,key):
        raise ValueError('map_subject_held')
    adoption._owner_lineage(db,version,key,binding)
    action = 'source.guide_maps.reviewed_successor.v1'
    if expected:
        prior = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'sha256'=%s",
                           (version,action,expected)).fetchone()
        if prior and prior['details']['subjectId']==str(subject):
            return {**prior['details'],'replayed':True}
    protected = maps.plan(db,db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone())
    inventory = figures.publication(db,version)
    if not protected.get(key,{}).get('preserve') or not inventory['complete'] or key not in inventory['places']:
        raise ValueError('complete_reviewed_map_successor_required')
    current = adoption._current_set(db,version,key)
    drawings = inventory['places'][key]
    covered = {p for f in drawings for p in f['spread']['pages']}
    old = [maps.map_pages(version,m) for m in current['payload']['maps']]
    if any(not pages or not pages<=covered for pages in old):
        raise ValueError('successor_must_cover_protected_originals')
    review={'versionId':str(version),'subjectId':str(subject),'owner':binding,'editionSha256':edition['versionSha256'],
            'previousSetId':str(current['id']),'previousRevision':current['revision'],'figures':drawings}
    sha=digest(review)
    result={**review,'sha256':sha,'applied':bool(expected)}
    if expected:
        if expected!=sha:raise ValueError('preview_changed')
        plan={key:{'kind':contexts[0]['kind'],'subject':str(subject),'maps':drawings}}
        maps.build(db,db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone(),plan,only=[key])
        audit(db,None,action,version,result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',required=True,type=UUID)
    parser.add_argument('--reviewed-maps',type=UUID,metavar='SOURCE_SUBJECT')
    parser.add_argument('--owner-proof',type=argparse.FileType('r'))
    parser.add_argument('--after',type=UUID)
    parser.add_argument('--limit',type=int,default=50)
    parser.add_argument('--apply',metavar='PREVIEW_SHA256')
    args = parser.parse_args()
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ' + ('' if args.apply else ' READ ONLY'))
        if args.reviewed_maps:
            if not args.owner_proof: parser.error('--reviewed-maps requires --owner-proof')
            proof=args.owner_proof.read(2*1024*1024+1)
            if len(proof)>2*1024*1024:raise ValueError('owner_proof_byte_bound')
            result=reviewed_maps(db,args.version,args.reviewed_maps,json.loads(proof),args.apply)
        else:
            result=run(db,args.version,args.after,args.limit,args.apply)
        print(json.dumps(result))


if __name__ == '__main__':
    main()
