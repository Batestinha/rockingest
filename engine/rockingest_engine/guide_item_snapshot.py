"""Bounded per-process unsigned website item snapshots.

A page never grants authorization from cache: the API first reopens its exact
source, edition and current inventory. Each use then binds the read-only MVCC
snapshot's dependency roster; no TTL-only acceptance or shared durable cache.
"""
from collections import OrderedDict
from hashlib import sha256
import threading
import time

from . import blobs
from .db import canonical
from .guide_observer_evidence import sha

MAX_ROWS=60000
MAX_BYTES=8*1024**2
MAX_TOTAL=24*1024**2
MAX_SCOPES=8
MAX_ORIGINALS=256
TTL=180
_lock=threading.Lock()
_cache=OrderedDict()

# xmin is the committed tuple version in this REPEATABLE READ transaction.
# The source history of observation revisions matters for competing marks.
# The limited column grants on audit/retirement/withdrawal are respected.
_SQL="""WITH scope AS (SELECT %s::uuid AS source,%s::uuid AS edition),
source_observations AS MATERIALIZED (
 SELECT o.id,o.xmin::text AS stamp FROM source_observation_identities o,scope WHERE o.source_id=scope.source
), source_facts AS MATERIALIZED (
 SELECT f.id,f.field,f.xmin::text AS stamp FROM facts f,scope WHERE f.version_id=scope.edition
 UNION SELECT f.id,f.field,f.xmin::text FROM source_observations o JOIN source_fact_revisions r ON r.observation_id=o.id
 JOIN facts f ON f.id=r.fact_id
), source_decisions AS MATERIALIZED (
 SELECT d.id,d.xmin::text AS stamp,d.request_id,d.actor_id FROM decisions d JOIN source_facts f ON f.id=d.fact_id
), source_publications AS MATERIALIZED (
 SELECT p.interpretation_id,p.target,p.dependency_sha256,p.fact_id,p.xmin::text AS stamp
 FROM interpretation_publications p JOIN source_facts f ON f.id=p.fact_id
), source_outbox AS MATERIALIZED (
 SELECT o.id,o.xmin::text AS stamp FROM climb_outbox o,scope WHERE o.version_id=scope.edition
)
SELECT kind,key,stamp FROM (
 SELECT 'server' AS kind,current_database()::text AS key,pg_postmaster_start_time()::text AS stamp
 UNION ALL SELECT 'unit',u.id::text,u.xmin::text FROM units u,scope WHERE u.version_id=scope.edition
 UNION ALL SELECT 'page',p.id::text,p.xmin::text FROM pages p,scope WHERE p.version_id=scope.edition
 UNION ALL SELECT 'section',s.section,s.xmin::text FROM source_import_sections s,scope WHERE s.version_id=scope.edition

 UNION ALL SELECT 'assembly',a.id::text,a.xmin::text FROM climb_assemblies a,scope WHERE a.version_id=scope.edition
 UNION ALL SELECT 'outbox',o.id::text,o.stamp FROM source_outbox o
 UNION ALL SELECT 'requirement',r.id::text,r.xmin::text FROM climb_requirements r,scope WHERE r.version_id=scope.edition
 UNION ALL SELECT 'reconciliation',r.source_id::text,r.xmin::text FROM climb_reconciliation r,scope WHERE r.source_id=scope.source
 UNION ALL SELECT 'fact',f.id::text,f.stamp FROM source_facts f
 UNION ALL SELECT 'observation',o.id::text,o.stamp FROM source_observations o
 UNION ALL SELECT 'revision',r.id::text,r.xmin::text FROM source_fact_revisions r JOIN source_facts f ON f.id=r.fact_id
 UNION ALL SELECT 'decision',d.id::text,d.stamp FROM source_decisions d
 UNION ALL SELECT 'request',q.id::text,q.xmin::text FROM decision_requests q
   WHERE EXISTS(SELECT 1 FROM source_decisions d WHERE d.request_id=q.id)
 UNION ALL SELECT 'delivery',q.id::text,q.xmin::text FROM deliveries q
   WHERE EXISTS(SELECT 1 FROM source_decisions d WHERE d.request_id=q.id)
 UNION ALL SELECT 'retired',r.user_id::text,'' FROM retired_reviewers r
   WHERE EXISTS(SELECT 1 FROM source_decisions d WHERE d.actor_id=r.user_id)
 UNION ALL SELECT 'withdrawn',r.decision_id::text,'' FROM withdrawn_approvals r JOIN source_decisions d ON d.id=r.decision_id
 UNION ALL SELECT 'publication',jsonb_build_array(p.interpretation_id,p.target,p.dependency_sha256,p.fact_id)::text,p.stamp
   FROM source_publications p
 UNION ALL SELECT 'projection',p.interpretation_id::text,p.xmin::text FROM interpretation_projection_heads p
   WHERE EXISTS(SELECT 1 FROM source_publications a WHERE a.interpretation_id=p.interpretation_id)
 UNION ALL SELECT 'audit',a.id::text,jsonb_build_array(a.resource_id,a.action,a.details)::text
   FROM source_outbox o JOIN LATERAL (
     SELECT id,resource_id,action,details FROM audit WHERE resource_id=o.id AND action='rocksuite.climb_delivery.owner_refused' OFFSET 0) a ON true
 UNION ALL SELECT 'audit',a.id::text,jsonb_build_array(a.resource_id,a.action,a.details)::text
   FROM source_facts f JOIN LATERAL (
     SELECT id,resource_id,action,details FROM audit WHERE resource_id=f.id AND action='facts.bolt_cell_held' OFFSET 0) a ON true
   WHERE f.field IN ('protection','gear','hazard')
) dependencies LIMIT 60001"""


def file_basis(originals):
    # The optical check verifies original image bytes and dimensions using the
    # same immutable-path stat tuple. A missing/replaced file must invalidate.
    if not isinstance(originals,list) or len(originals)>MAX_ORIGINALS or not all(map(sha,originals)):
        return None
    result=[]
    for original in sorted(set(originals)):
        p=blobs.path(original)
        try:
            s=p.lstat()
            result.append((original,s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns))
        except OSError:
            result.append((original,None))
    return result


# The qualification product may project a registered full gallery frame into
# Catalog. That asset can be shared from another edition: bind exact asset IDs
# from the current edition's immutable projection work, not asset.version_id.
_MEDIA_UNITS_SQL="""SELECT receipt->>'assetId' AS asset,receipt->>'sha256' AS projected,
    input->>'stagedFrameSha256' AS frame FROM units
    WHERE version_id=%s AND kind='foreground_gallery_catalog_photo' AND receipt IS NOT NULL
    LIMIT 257"""
_MEDIA_COLUMNS=('asset_id','sha256','image_blob','width','height','mime_type','receipt')
_MEDIA_PERMISSION_SQL="""SELECT bool_and(has_column_privilege('climb_media_assets',name,'SELECT')) AS permitted
    FROM unnest(%s::text[]) AS names(name)"""
_MEDIA_SQL="""SELECT asset_id::text AS asset,sha256,image_blob,width,height,mime_type,receipt
    FROM climb_media_assets WHERE asset_id=ANY(%s::uuid[]) ORDER BY asset_id LIMIT 257"""


def media_basis(db,edition):
    """Ineligibility never means 'no asset'; the original read proves or refuses."""
    units=db.execute(_MEDIA_UNITS_SQL,(edition,)).fetchall()
    if len(units)>MAX_ORIGINALS:return None
    if not units:return [],[]
    from uuid import UUID
    identifiers=set(); files=set()
    for u in units:
        try:identifiers.add(str(UUID(u['asset'])))
        except (TypeError,ValueError,AttributeError):return None
        if not all(map(sha,(u['projected'],u['frame']))):return None
        files.update((u['projected'],u['frame']))
    # Preserve legitimately narrow read-role grants; if an authorized
    # deployment cannot read these same media projection columns, never cache.
    if not db.execute(_MEDIA_PERMISSION_SQL,(list(_MEDIA_COLUMNS),)).fetchone()['permitted']:
        return None
    assets=db.execute(_MEDIA_SQL,(sorted(identifiers),)).fetchall()
    if len(assets)>MAX_ORIGINALS:return None
    # Missing asset rows are also a dependency: a subsequent insertion changes
    # this roster. Receipt and every exact reader-consumed field are bound.
    if any(not sha(a['sha256']) or not sha(a['image_blob']) for a in assets):return None
    files.update(a[field] for a in assets for field in ('sha256','image_blob'))
    return sorted(files),assets


def basis(db,row,bound):
    originals=bound.get('originals')
    if not isinstance(originals,list):return None
    media=media_basis(db,row['id'])
    if media is None:return None
    added,assets=media
    if any(not sha(v) for v in originals):return None
    files=file_basis(sorted(set(originals)|set(added)))
    if files is None:return None
    rows=db.execute(_SQL,(row['source_id'],row['id'])).fetchall()
    if len(rows)>MAX_ROWS:return None
    # No authority secrets here. The marked reporting feature switches affect
    # the unsigned index too, and its current gate must be re-evaluated.
    from .guide_marked_reconciliation import enabled
    h=sha256()
    h.update(canonical([files,assets,enabled(),str(row['sha256']),row['capture_closed']]))
    for r in sorted(rows,key=lambda r:(r['kind'],r['key'],r['stamp'])):
        h.update(canonical([r['kind'],r['key'],r['stamp']]))
    return h.hexdigest()


def _forget(key):
    _cache.pop(key,None)


def get(scope,stamp):
    if stamp is None:return None
    with _lock:
        value=_cache.get(scope)
        if not value:return None
        tick,previous,size,index,snapshot=value
        if time.monotonic()-tick>=TTL or previous!=stamp:
            _forget(scope);return None
        _cache.move_to_end(scope)
        return index,snapshot


def put(scope,stamp,index,snapshot):
    if stamp is None:return
    size=sum(len(canonical([item,specs])) for item,specs in index.values())
    if size>MAX_BYTES:return
    with _lock:
        _cache[scope]=(time.monotonic(),stamp,size,index,snapshot)
        _cache.move_to_end(scope)
        while len(_cache)>MAX_SCOPES or sum(v[2] for v in _cache.values())>MAX_TOTAL:
            _cache.popitem(last=False)
