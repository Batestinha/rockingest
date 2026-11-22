"""Project verified candidate records into the existing exact-fact review contract."""
import re
from collections import defaultdict, deque

from psycopg.types.json import Jsonb

from . import knowledge as k, semantics
from .db import digest, stable_id, audit
from . import fact_revisions, spatial

IDENTITY_RECIPE = 'source-scoped-unparented-climbs-v1'
AREA_NUMBER_RECIPE = 'source-scoped-area-numbered-climbs-v1'
PUBLICATION_RECIPE = 'source-block-presentation-v4'
# v4: use current verified projections, retaining former readings as history.
PARENT_PROJECTION_RECIPE = 'verified-parent-projections-v4'
SUBJECT_PROJECTION_POLICY = 'candidate-subject-projections-v2'
READINESS_POLICY = 'current-native-dependencies-v5'


def caption_field(field):
    """A statement a photo caption makes about who is climbing what, not about the climb itself."""
    return field.startswith('source_') and ('caption' in field or 'photograph' in field)


MENTION_FIELDS=('name','grade','climbing_discipline')


def caption_mention(kind,fields,*,parented=False,labelled=False,drawn=False,holds=False):
    """A climb a guide only names in a photo caption ("Ana on Mr. Bombazine, 7A") is a mention of a climb catalogued
    elsewhere, not an entry of its own: nothing places, describes, labels or draws it. ``fields`` are the statements
    the reading makes about it."""
    fields=set(fields)
    return (kind in ('problem','route') and not parented and not labelled and not drawn and not holds
            and any(caption_field(f) for f in fields) and all(f in MENTION_FIELDS or caption_field(f) for f in fields))


def unparented_climb(item):
    return not item['parentId'] and item['kind'] in ('problem', 'route', 'pitch')


def entity_key(version_id, interpretation_id, item, path):
    if item['existingKey']:
        return item['existingKey']
    if unparented_climb(item):
        # A local number/name is not a global identity when the physical
        # parent is unknown. Only an independently checked existingKey can
        # join such records across source sections or interpretation units.
        return stable_id(version_id, IDENTITY_RECIPE, interpretation_id, item['id'])
    if area_number(item,path):
        # "Route 1" under a broad area is a local source number. Separate
        # photographs do not establish the same climb by that number alone.
        return stable_id(version_id, AREA_NUMBER_RECIPE, interpretation_id, item['id'])
    return stable_id(version_id, 'entity', *path)


def area_number(item,path):
    return (item['kind'] in ('problem','route','pitch') and bool(item['label'])
            and (not item['name'].strip() or k.placeholder(item['name']))
            and len(path)>1 and path[-2].startswith(('area:','place:')))


ADOPTION_IOU=.5


def _iou(a,b):
    left,top=max(a['x'],b['x']),max(a['y'],b['y'])
    right,bottom=min(a['x']+a['width'],b['x']+b['width']),min(a['y']+a['height'],b['y']+b['height'])
    inner=max(0,right-left)*max(0,bottom-top)
    outer=a['width']*a['height']+b['width']*b['height']-inner
    return inner/outer if outer>0 else 0


def tail_root(tail):
    """The interpretation root an anonymous path tail was minted by ('boulder:anonymous:<root>:<ref>')."""
    parts=tail.split(':anonymous:',1)
    return parts[1].split(':',1)[0] if len(parts)==2 else None


def anonymous_identity(item,graph,packet,parent_key,offered,taken,root_id):
    """(identity, adoption): the existing anonymous identity another reading minted for this unnamed, unlabelled entity.

    Asked only where this root would otherwise MINT a new identity (sidecar-e7, 2026-11-22, after the parity): an
    identity this root already holds keeps its key, and a supplied existingKey is used as it is, its path untouched,
    because an unkeyed child's key is derived from its parent's path. The one offered anonymous identity of the same kind
    under the same parent, minted by ANOTHER root, cited on a page this entity is drawn or described on, not taken by
    another entity of this graph; with several, the one whose drawn box overlaps this entity's at IoU >= ADOPTION_IOU,
    if exactly one does. Otherwise None: a first identity is minted, and an ambiguous choice is reported, never guessed.
    A version copy is the case this exists for: copy_entity keys the copied entity from its stored path, and the new
    version's first root, with its own id and refs, takes that key and its children follow onto theirs."""
    anchors={a['id']:a for a in packet.get('anchors',[])}
    features=k.anonymous_identity_features(item,graph,packet)
    pages={anchors[f['anchorId']].get('pageNumber') for f in features if f['anchorId'] in anchors}
    for claim in k.anonymous_identity_claims(item,graph,packet):
        pages|={anchors[e].get('pageNumber') for e in claim['evidence'] if e in anchors}
    pages.discard(None)
    found=[i for i in offered.values() if i['key'] not in taken and i['kind']==item['kind']
           and tail_root(i['anonymousTail'])!=str(root_id)
           and i.get('parent_key')==parent_key and i['citation'].get('pageNumber') in pages]
    if len(found)==1:
        return found[0],None
    if len(found)>1:
        boxes=[k.geometry_bounds(f['geometry']) for f in features if f.get('geometry')]
        overlapping=[i for i in found if i['citation'].get('region')
                     and any(_iou(box,i['citation']['region'])>=ADOPTION_IOU for box in boxes)]
        if len(overlapping)==1:
            return overlapping[0],None
        return None,{'reason':'ambiguous','candidates':sorted(i['key'] for i in found),'overlapping':len(overlapping)}
    return None,None


def projected_identities(row,graph,packet):
    """Describe the publisher's exact technical IDs, without accepting identity.

    A null existingKey can already resolve to a supplied identity's stable key.
    Reviewers must not diagnose a duplicate just because that optional field is
    null. These derived identifiers do not prove names or physical relationships.
    """
    index=k.index_graph(graph)['entities'];result={};resolving=set()
    offered={i['key']:i for i in packet.get('identities',[]) if i.get('anonymous') and i.get('anonymousTail')}
    existing_anonymous=set(packet.get('anonymousKeys') or ())
    taken={item['existingKey'] for item in graph['entities'] if item['existingKey']}
    def resolve(ref):
        if ref in result:return result[ref]
        if ref in resolving or ref not in index:return None
        resolving.add(ref);item=index[ref]
        parent=resolve(item['parentId']) if item['parentId'] else None
        if item['parentId'] and parent is None:
            resolving.remove(ref);return None
        token=semantics.identity(item['label'] or item['name']);adopted=None;adoption=None
        if not token and (k.anonymous_identity_features(item,graph,packet) or k.anonymous_identity_claims(item,graph,packet)):
            token='anonymous:'+str(row['id'])+':'+ref
            minted=entity_key(row['version_id'],row['id'],item,[*(parent['path'] if parent else []),item['kind']+':'+token])
            # Adopt only where this root would mint an identity the version does not hold yet: a packet built before the
            # version's anonymous keys were offered (no 'anonymousKeys') projects as before.
            if not item['existingKey'] and 'anonymousKeys' in packet and minted not in existing_anonymous:
                adopted,adoption=anonymous_identity(item,graph,packet,parent['key'] if parent else None,offered,taken,row['id'])
                if adopted:taken.add(adopted['key'])
        if item['label'] and item['kind'] in ('problem','route','pitch'):
            token+=':'+semantics.identity(item['name'])
        if item['kind']=='boulder' and not item['label']:token=re.sub(r'^boulder\s+','',token)
        path=[*(parent['path'] if parent else []),adopted['anonymousTail'] if adopted else item['kind']+':'+token]
        key=adopted['key'] if adopted else entity_key(row['version_id'],row['id'],item,path)
        if unparented_climb(item) or area_number(item,path):path.insert(0,'source-record:'+key)
        result[ref]={'key':key,'parentKey':parent['key'] if parent else None,'path':path,**({'adoption':adoption} if adoption else {})}
        resolving.remove(ref);return result[ref]
    for ref in index:resolve(ref)
    return result


def protected_sql(alias='f'):
    # A reviewer's own reading (climb_proposals.REVIEWER_RECIPE) is a person's work:
    # no reprojection or recipe migration may supersede it, approved or not.
    return f'''{alias}.recipe='reviewer-edit-v1'
        OR EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id={alias}.id OR d.id={alias}.inherited_decision_id)
        OR EXISTS(SELECT 1 FROM decision_requests r WHERE r.state='prepared'
            AND r.input->'body'->>'runId'={alias}.version_id::text AND EXISTS(
                SELECT 1 FROM jsonb_array_elements(r.input->'body'->'decisions') decision
                WHERE decision->>'factSha256'={alias}.fact_sha256))'''


def evidence_annotation(feature, graph):
    """A linked text highlight supports a fact; it is not another domain fact."""
    if feature['kind']!='annotation': return False
    if any(c['featureId']==feature['id'] for c in graph['claims']): return True
    if any(f['kind']!='annotation' and feature['id'] in f['relatedFeatures'] for f in graph['features']): return True
    label=semantics.normalize(feature['label']).casefold()
    for subject in graph['entities']:
        if subject['id'] not in feature['subjectIds']: continue
        for value in (subject['name'],subject['label']):
            name=semantics.normalize(value).casefold()
            # A heading can repeat the subject's name. A direction or warning
            # containing that name still carries independent information.
            if name and (label==name or re.fullmatch(
                    r'(?:area|sector|boulder|problem|route|pitch|place)\s*[:—–-]\s*'+re.escape(name),label)):
                return True
    # Preserve an unbound meaningful annotation for review rather than silently
    # discarding information that is not represented by any other record.
    return False


def owns_identity_projection(db,row,key,local_definition):
    """Reference-only readings cannot rename a shared definition index.

    Independently checked local aliases remain exact source facts. The first
    defining source unit owns the retrieval/display projection, including later
    corrections from that unit; publication order and temporary holds do not
    alternate its name or source locator between otherwise valid readings.
    """
    if not local_definition:return False
    owner=db.execute('''SELECT i.id,i.ordinal FROM interpretation_publications p
        JOIN facts f ON f.id=p.fact_id JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND f.subject_key=%s AND f.field='name'
        AND p.target LIKE 'entity:%%' AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded'
        ORDER BY i.ordinal,i.id LIMIT 1''',(row['version_id'],key)).fetchone()
    return not owner or str(owner['id'])==str(row['id']) or (row['ordinal'],str(row['id']))<(owner['ordinal'],str(owner['id']))


def sector_headings(db,version_id):
    """Chapter headings that only join other sectors' names, with the sectors they stand over."""
    from .parent_claims import heading_parts
    names={row['key']:row['name'] for row in db.execute(
        "SELECT key,name FROM entities WHERE version_id=%s AND kind='sector' AND name IS NOT NULL",(version_id,)).fetchall()}
    return heading_parts(names)


def refresh_parent_projections(db,version_id,keys):
    """Build hierarchy from asserted, currently verified relationship facts.

    An unparented catalogue record means that reading does not identify the
    physical parent. It cannot retract a relationship established elsewhere.
    Name/locator ownership therefore does not confer ownership of hierarchy.
    Removing or rejecting the actual relationship still removes its support.
    This changes only the derived index; exact candidates and decisions remain
    immutable. Conflicting source readings remain separate reviewable facts.
    """
    keys=sorted(set(keys))
    if not keys:return
    from .parent_claims import resolve
    from .current_publications import active_sql
    # Resolve the two wire forms separately. An OR containing a correlated
    # binding lookup makes PostgreSQL compare every fact with every entity on
    # large guides, holding the source lock throughout the repeated scans.
    rows=db.execute('''WITH asserted AS MATERIALIZED (
        SELECT f.subject_key,f.field,f.value
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND f.ready
        AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded' AND '''+active_sql()+'''
        AND f.field IN ('parent','subject_relation') AND p.target LIKE 'entity:%%'
    ), parents AS MATERIALIZED (SELECT key FROM entities WHERE version_id=%s), relations AS (
        SELECT f.subject_key,parent.key AS parent_key FROM asserted f
        JOIN source_entity_bindings b ON b.source_subject_id::text=f.value->>'targetSourceSubjectId'
        JOIN parents parent ON parent.key=b.entity_key
        WHERE f.field='subject_relation' AND f.value->>'relation'='parent'
        UNION
        SELECT f.subject_key,parent.key AS parent_key FROM asserted f
        JOIN parents parent ON parent.key=f.value->>'subjectKey' WHERE f.field='parent'
    ) SELECT subject_key,parent_key FROM relations
      ORDER BY subject_key,parent_key LIMIT 100001''',(version_id,version_id)).fetchall()
    if len(rows)>100000:raise ValueError('source_parent_claim_bound')
    parents=resolve(rows,sector_headings(db,version_id))
    changed=[]
    for item in db.execute('SELECT key,parent_key FROM entities WHERE version_id=%s AND key=ANY(%s) ORDER BY key FOR UPDATE',
                           (version_id,keys)).fetchall():
        parent=parents.get(item['key'])
        if item['parent_key']!=parent:
            db.execute('UPDATE entities SET parent_key=%s WHERE key=%s',(parent,item['key']))
            changed.append(item['key'])
    # A corrected ancestor also changes descendants' retrieval paths. Rebuild
    # only its closure, never regenerate source facts or native checks.
    descendants=db.execute('''WITH RECURSIVE affected(key) AS (
        SELECT key FROM entities WHERE version_id=%s AND key=ANY(%s)
        UNION SELECT e.key FROM entities e JOIN affected a ON e.parent_key=a.key WHERE e.version_id=%s)
        SELECT e.* FROM entities e JOIN affected a ON a.key=e.key''',(version_id,keys,version_id)).fetchall()
    indexed={r['key']:r for r in descendants};paths={};visiting=set()
    def path(key):
        if key in paths:return paths[key]
        if key in visiting:raise ValueError('interpretation_parent_projection_cycle')
        visiting.add(key)
        item=indexed.get(key) or db.execute('SELECT * FROM entities WHERE key=%s AND version_id=%s',
                                          (key,version_id)).fetchone()
        parent=path(item['parent_key']) if item['parent_key'] else []
        prefix=[] if parent or item['kind'] not in ('problem','route','pitch') else ['source-record:'+key]
        paths[key]=[*parent,*prefix,item['identity_path'][-1]]
        visiting.remove(key);return paths[key]
    for key,item in indexed.items():
        updated=path(key)
        if item['identity_path']!=updated:
            db.execute('UPDATE entities SET identity_path=%s WHERE key=%s',(Jsonb(updated),key))
    if changed:
        audit(db,None,'interpretation.parents_projected',version_id,
              {'keys':changed,'basis':'Currently verified source relationship facts; absent local parents are not retractions.'})


def source_citation(version_id,anchor,page,quote,feature=None):
    locator={'sourceSha256':anchor['sourceSha256'],'sourceUrl':anchor.get('sourceUrl'),
             'anchorId':anchor['id'],'sourceBlock':anchor.get('sourceBlock'),'sourcePart':anchor.get('sourcePart')}
    if anchor['kind']=='image':
        locator.update(evidenceKind='visual',imageSha256=anchor['imageSha256'])
        if feature:
            locator.update(region=k.geometry_bounds(feature['geometry']),featureGeometry=feature['geometry'])
    # The document that holds the page: an attachment's page cites the attachment, which the
    # climb then lists and copies as one of its sources. Any other page is in version_id itself.
    cite={'sourceDocumentId':str(page.get('version_id') or version_id),'pageId':str(page['id']),'pageNumber':page['number'],
          'sourceText':quote or anchor.get('text','') or (feature or {}).get('label') or (feature or {}).get('meaning') or page['title'],
          'imageUrl':f"/api/workspace/v1/pages/{page['id']}/image" if page.get('image_blob') else None,'locator':locator}
    cite['evidenceSha256']=digest(cite)
    return cite


def keep_pending_region(previous,current,pending):
    """The projected citation keeps the region it had while the drawing that gave it is only re-opened for checking.

    A citation carries a region only while the subject's drawing is accepted (subject_feature). A recheck re-opens that
    check, so each review cycle wrote the citation without its region and then with it again: Gigante 115bf674 was
    corrected 6 times in 5 h with no change in the reading, and since 19b an anonymous entity's region is part of the
    identity context other readings are handed (sidecar-e7, 2026-11-22). Rejection, removal, another page or another
    anchor still change it."""
    if not previous or not current or not pending: return current
    old,new=previous.get('locator') or {},current.get('locator') or {}
    if new.get('region') or not old.get('region'): return current
    if previous.get('pageId')!=current.get('pageId') or old.get('anchorId')!=new.get('anchorId'): return current
    return {**current,'locator':{**new,'region':old['region']}}


def subject_feature(graph,anchor_id,subject_id,verified):
    """Subject metadata has the same geometry authority as visible topo facts.

    A checked name or grade does not authorize an independently rejected line.
    Without a checked region, retain the original image without a guessed crop.
    """
    return next((feature for feature in graph['features']
                 if feature['anchorId']==anchor_id and subject_id in feature['subjectIds']
                 and verified(feature['id'])),None)


def subject_evidence(item,packet):
    """Keep the local definition and the cited catalogue establishing its name."""
    known={anchor['id'] for anchor in packet['anchors']}
    local=[ref for ref in k.definition_evidence(item,packet) if ref in packet['targets']]
    return list(dict.fromkeys(ref for ref in [*local,*item['evidence']] if ref in known))


def projected_citations(db,version_id,anchor,original):
    """Bind presentation locations to the original anchor and image transform."""
    aliases=anchor.get('sourceImageProjectionAliases',[])
    blocks=[*anchor.get('sourceBlocks',[anchor.get('sourceBlock')]),
            *(block for alias in aliases for block in alias.get('sourceBlocks',[]))]
    if not any(blocks): return []
    rows=db.execute('''SELECT p.* FROM pages p JOIN review_document_pages rp ON rp.page_id=p.id
        JOIN (SELECT DISTINCT ON(language) id FROM review_documents WHERE version_id=%s AND complete
              ORDER BY language,created_at DESC) d ON d.id=rp.document_id
        WHERE rp.source_blocks ?| %s ORDER BY rp.ordinal''',(version_id,[b for b in blocks if b])).fetchall()
    result=[]
    for page in rows:
        web=page['web_evidence'] or {};region=None;geometry=None;placed_image=None
        if anchor['kind']=='image':
            urls={a['url'] for a in web.get('assets',[]) if a.get('blob') in (anchor['imageSha256'],anchor.get('originalImageSha256'))}
            urls.update(anchor.get('sourceUrls',[]))
            urls.update(url for alias in aliases for url in alias.get('sourceUrls',[]) if url)
            if anchor.get('sourceUrl'): urls.add(anchor['sourceUrl'])
            placed_image=next((i for i in web.get('imageRegions',[]) if i['url'] in urls),None)
            placed=placed_image['boundingBox'] if placed_image else None
            if not placed: continue
            raw=original['locator'].get('region',dict(x=0,y=0,width=1,height=1))
            region={axis:placed[axis]+raw[axis]*placed[size] for axis,size in (('x','width'),('y','height'))}
            region.update({size:raw[size]*placed[size] for size in ('width','height')})
            if original['locator'].get('featureGeometry'):
                geometry={**original['locator']['featureGeometry'],'points':[
                    {'x':placed['x']+point['x']*placed['width'],'y':placed['y']+point['y']*placed['height']}
                    for point in original['locator']['featureGeometry']['points']]}
        else:
            from .locations import locate
            if semantics.normalize(original['sourceText']).casefold() not in semantics.normalize(semantics.evidence_text(page)).casefold() \
                    and not locate(original,page)['boxes']:
                continue
        locator={**original['locator'],'originalCitation':original,'webEvidenceSha256':web.get('manifestSha256'),
                 'imageSha256':page['image_blob'],'sourceSha256':page['sha256']}
        if placed_image and placed_image.get('blockId'):
            locator['sourceBlock']=placed_image['blockId']
        if placed_image:
            alias=next((a for a in aliases if placed_image['url'] in a.get('sourceUrls',[])),None)
            if alias:
                locator['imageVariantProjection']={key:alias[key] for key in ('policy','asset','nativeWorkId')}
        if region: locator['region']=region
        if geometry: locator['featureGeometry']=geometry
        cite={**original,'pageId':str(page['id']),'pageNumber':page['number'],
              'imageUrl':f"/api/workspace/v1/pages/{page['id']}/image",'locator':locator}
        cite.pop('evidenceSha256',None);cite['evidenceSha256']=digest(cite);result.append(cite)
    return result


def verification_closure(graph,packet,accepted):
    """Find the complete verified set without enumerating dependency paths.

    Reciprocal feature links and anonymous subject/region links are valid.
    Start with individually accepted records and propagate every rejection to
    its dependants. Anonymous subjects require a verified region or independently
    verified defining whereabouts claim and its source coverage;
    all other required dependencies must be verified. Each edge is visited
    once, including in a densely connected component.
    """
    index=k.index_graph(graph)
    nodes={prefix+':'+identifier for prefix,collection in
        (('entity','entities'),('feature','features')) for identifier in index[collection]}
    whereabouts = {c['id']: c for e in graph['entities'] for c in k.anonymous_identity_claims(e,graph,packet)}
    nodes.update('claim:'+ref for ref in whereabouts)
    ready=set();required_by=defaultdict(set);alternatives_for=defaultdict(set);remaining={}
    referenced=set()
    for target in nodes:
        kind,_,ref=target.partition(':');valid=accepted(target);required=set()
        if kind=='entity':
            item=index['entities'][ref]
            if item['parentId']:required.add('entity:'+item['parentId'])
            if not (item['name'].strip() or item['label'].strip()):
                alternatives={'feature:'+f['id'] for f in k.anonymous_identity_features(item,graph,packet)}
                alternatives.update('claim:'+c['id'] for c in k.anonymous_identity_claims(item,graph,packet))
                remaining[target]=len(alternatives)
                if not alternatives:valid=False
                for alternative in alternatives:alternatives_for[alternative].add(target)
                referenced.update(alternatives)
        elif kind=='claim':
            item=whereabouts[ref]
            required.add('entity:'+item['subjectId'])
            if item['targetId']:required.add('entity:'+item['targetId'])
            if item['featureId']:required.add('feature:'+item['featureId'])
            if not all(accepted('coverage:'+anchor) for anchor in set(item['evidence'])&set(packet['targets'])):
                valid=False
        else:
            item=index['features'][ref]
            if item['kind'] in ('symbol','legend') and not accepted('coverage:'+item['anchorId']):valid=False
            subjects,features=k.feature_requirements(item,index)
            required.update('entity:'+subject for subject in subjects)
            required.update('feature:'+feature for feature in features)
        for dependency in required:required_by[dependency].add(target)
        referenced.update(required)
        if valid:ready.add(target)
    rejected=deque((nodes-ready)|(referenced-nodes))
    while rejected:
        target=rejected.popleft()
        for dependant in required_by[target]:
            if dependant in ready:
                ready.remove(dependant);rejected.append(dependant)
        for dependant in alternatives_for[target]:
            remaining[dependant]-=1
            if not remaining[dependant] and dependant in ready:
                ready.remove(dependant);rejected.append(dependant)
    return ready


def settled_at(row):
    """The revision a root is settled at, when that is its current one: publication then emits its unaccepted records as
    uncertain (interpretation_budget.settled_notes), so it is part of what a re-projection reads."""
    settled=row.get('settled_revision_id')
    return str(settled) if settled and str(settled)==str(row.get('revision_id')) else None


def reprojection_inputs(deps,checks,blocked,settled=None):
    """The digest of what one re-projection reads beyond its revision and evidence: dependencies, check statuses and
    blocked targets. Two passes with the same digest project the same thing."""
    from .fact_revisions import wire_digest
    # A root's settlement changes what it publishes (sidecar-e7's 19e QA, 2026-11-22: since 8795ed09, a root settled in
    # 'settle' mode re-projected with the same deps, checks and blocked targets as before it settled, so the forced pass
    # returned early and the settled root published nothing). Only a settled root's digest carries it: no other changes.
    return wire_digest({'deps':{str(k):v for k,v in (deps or {}).items()},'checks':{str(k):v for k,v in (checks or {}).items()},
                        'blocked':sorted(str(b) for b in (blocked or ())),**({'settled':settled} if settled else {})})


def publish(db,row,graph,packet,checks,deps,work_id,blocked):
    inputs=reprojection_inputs(deps,checks,blocked,settled_at(row))
    version_id=row['version_id'];index=k.index_graph(graph)
    strict_blocked=set(blocked)
    from .field_reconciliation import is_packet
    field_scope=packet['reconciliation']['field'] if is_packet(packet) else None
    context_claims={c['id'] for c in packet.get('reconciliation',{}).get('identityClaims',[])}
    # A budget-settled root publishes unaccepted records as uncertain, with the
    # open review finding as the note; only structural defects still block.
    from .interpretation_budget import settled_notes
    disputed=settled_notes(db,row,graph,deps,checks)
    if disputed is not None:
        # ...except what an identity or structural finding rejects (interpretation_budget.guarded_targets).
        from .interpretation import findings as open_findings
        from .interpretation_budget import guarded_targets
        blocked={f['target'] for f in k.validate(graph,packet)}|guarded_targets(open_findings(db,row['id']))
    disputed=disputed or {}
    source=db.execute('''SELECT s.id,s.fact_visibility FROM sources s JOIN versions v ON v.source_id=s.id
        WHERE v.id=%s''',(version_id,)).fetchone()
    anchors={a['id']:a for a in packet['anchors']}
    pages={str(p['id']):p for p in db.execute('SELECT * FROM pages WHERE id=ANY(%s::uuid[])',
        (list({a['pageId'] for a in packet['anchors']}),)).fetchall()}
    entities={};resolving=set();projections=projected_identities(row,graph,packet)
    ambiguous={ref:p['adoption'] for ref,p in projections.items() if p.get('adoption')}
    if ambiguous:
        # Several existing anonymous identities fit and their boxes do not single one out: a first identity is minted
        # and the choice left to review, never guessed (sidecar-e7, 2026-11-22).
        audit(db,None,'interpretation.anonymous_identity_ambiguous',row['id'],
              {'revisionId':str(row['revision_id']),'entities':{ref:{**a,'minted':projections[ref]['key']} for ref,a in sorted(ambiguous.items())}})

    def entity(ref):
        if ref in entities: return entities[ref]
        if ref in resolving or ref not in index['entities']: return None
        resolving.add(ref);item=index['entities'][ref]
        parent=entity(item['parentId']) if item['parentId'] else None
        if item['parentId'] and not parent: return None
        projection=projections.get(ref)
        if projection is None:return None
        key,path=projection['key'],projection['path']
        refs=list(dict.fromkeys([*k.definition_evidence(item,packet),*item['evidence']]))
        selected=next((anchors[r] for r in refs if r in anchors),None)
        if not selected: return None
        feature=subject_feature(graph,selected['id'],ref,feature_accepted)
        cite=source_citation(version_id,selected,pages[selected['pageId']],item['name'] or item['label'],feature)
        display=item['name'] or (f"{item['kind'].title()} {item['label']}" if item['label'] else f"Unnamed {item['kind']}")
        entities[ref]={'key':key,'kind':item['kind'],'name':display,
                       'label':item['label'],'parent_key':parent['key'] if parent else None,'path':path,'citation':cite}
        resolving.remove(ref);return entities[ref]

    def accepted(target): return (checks.get(target)=='accepted' or target in disputed) and target not in blocked and 'graph' not in blocked

    verified=verification_closure(graph,packet,accepted)
    claimed={}
    for claim in index['claims'].values():claimed.setdefault(claim['subjectId'],set()).add(claim['field'])
    drawn={subject for feature in index['features'].values() for subject in (feature.get('subjectIds') or [])}
    holding={item['parentId'] for item in index['entities'].values() if item.get('parentId')}
    mentions={ref for ref,item in index['entities'].items() if caption_mention(item['kind'],claimed.get(ref,set()),
        parented=bool(item['parentId']),labelled=bool((item.get('label') or '').strip()),drawn=ref in drawn,holds=ref in holding)}
    def entity_accepted(ref):return 'entity:'+ref in verified and ref not in mentions
    def feature_accepted(ref):return 'feature:'+ref in verified

    def feature_subjects(item):
        # A map locates a referenced climb even when its description lives on
        # another page. Text annotations still follow the definition policy.
        if item['kind']!='annotation': return [s for s in item['subjectIds'] if entity_accepted(s)]
        return [s for s in item['subjectIds'] if k.supports_definition(
            index['entities'][s],[item['anchorId']],packet) and entity_accepted(s)]

    def publishable(target):
        kind,_,ref=target.partition(':')
        if kind=='entity': return entity_accepted(ref) and bool(set(k.definition_evidence(index['entities'][ref],packet))&set(packet['targets']))
        if kind=='feature':
            item=index['features'].get(ref)
            return bool(item and feature_accepted(ref) and not evidence_annotation(item,graph)
                and feature_subjects(item))
        item=index['claims'].get(ref) if kind=='claim' else None
        return bool(item and ref not in context_claims and accepted(target) and entity_accepted(item['subjectId'])
            and k.supports_definition(index['entities'][item['subjectId']],set(item['evidence'])&set(packet['targets']),packet)
            and (not item['targetId'] or entity_accepted(item['targetId']))
            and (not item['featureId'] or feature_accepted(item['featureId'])))

    for ref in index['entities']: entity(ref)
    for ref,item in entities.items():
        if not entity_accepted(ref): continue
        previous=db.execute('SELECT * FROM entities WHERE key=%s FOR UPDATE',(item['key'],)).fetchone()
        if field_scope and not previous:raise ValueError('reconciliation_identity_not_registered')
        if previous and str(previous['version_id'])!=str(version_id):
            raise ValueError('interpretation_identity_version_mismatch')
        db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (item['key'],version_id,item['kind'],item['name'],item['label'],item['parent_key'],Jsonb(item['path']),Jsonb(item['citation'])))
        # Hierarchy is not this reading's to correct: refresh_parent_projections derives
        # parent_key and every path above an entity from verified relationship facts at the
        # end of this run. Writing the reading's own hierarchy first only for that refresh to
        # revert it recorded a correction on every publish (Cabo, 2026-11-19: 1,154 in 48 h
        # while an area's parent readings conflicted). The entity's own last path element
        # still follows its corrected kind and name.
        prefix=list(previous['identity_path'] or [])[:-1] if previous else []
        anchor_id=((item['citation'] or {}).get('locator') or {}).get('anchorId')
        pending=any(f['anchorId']==anchor_id and ref in f['subjectIds'] and checks.get('feature:'+f['id'])!='rejected'
                    for f in graph['features'])
        fields={'kind':item['kind'],'name':item['name'],'source_label':item['label'],
                'identity_path':[*prefix,*item['path'][-1:]],
                'citation':keep_pending_region(previous['citation'] if previous else None,item['citation'],pending)}
        if not field_scope and previous and any(previous[key]!=value for key,value in fields.items()) and owns_identity_projection(
                db,row,item['key'],publishable('entity:'+ref)):
            # This table is the current candidate display/retrieval index.
            # Immutable revisions and exact fact/approval payloads retain the
            # previous interpretation. Only independently accepted entities
            # and their accepted parent closure can update this projection.
            db.execute('''UPDATE entities SET kind=%s,name=%s,source_label=%s,
                identity_path=%s,citation=%s WHERE key=%s''',
                (item['kind'],item['name'],item['label'],Jsonb(fields['identity_path']),Jsonb(item['citation']),item['key']))
            audit(db,None,'interpretation.identity_corrected',row['id'],
                {'key':item['key'],'revisionId':str(row['revision_id']),'workId':str(work_id),
                 'before':{key:previous[key] for key in fields},'after':fields})
        item['sourceSubjectId']=fact_revisions.bind_subject(db,str(source['id']),item,
            index['entities'][ref].get('existingSourceSubjectId'))
    count=0
    emitted_ids=set()

    def emit(target,subject,field,value,refs,*,feature=None,uncertain=False,note='',existing_observation=None):
        nonlocal count
        if field_scope and field!=field_scope:return
        if not refs: return
        if target in disputed:
            uncertain=True;note=' '.join(n for n in (note,disputed[target]) if n)
        # Stable record dependencies, not changing revision numbers, identify
        # exact approval payloads. An unrelated patch cannot replace this fact.
        citations=[]
        for ref in refs:
            anchor=anchors[ref]
            quote=value if isinstance(value,str) and anchor['kind']=='text' and semantics.normalize(value).casefold() in semantics.normalize(anchor['text']).casefold() else anchor.get('text','')
            cite=source_citation(version_id,anchor,pages[anchor['pageId']],quote,feature)
            cite['locator'].update(subject=subject,interpretationId=str(row['id']),target=target,dependencySha256=deps[target])
            cite.pop('evidenceSha256',None);cite['evidenceSha256']=digest(cite)
            citations.extend(projected_citations(db,version_id,anchor,cite));citations.append(cite)
        primary=citations[0]
        fingerprint=digest({'subjectKey':subject['key'],'field':field,'value':value,
            'evidenceSha256':primary['evidenceSha256'],**({'uncertain':True} if uncertain else {})})
        fact_id=stable_id(row['id'],target,fingerprint)
        emitted_ids.add(fact_id)
        inserted=db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            field,value,citation,fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s) ON CONFLICT DO NOTHING''',
            (fact_id,version_id,primary['pageId'],work_id,subject['key'],subject['kind'],subject['name'],field,
             Jsonb(value),Jsonb(primary),fingerprint,primary['evidenceSha256'],uncertain,note or None,k.RECIPE)).rowcount
        if not inserted:
            # A disproved finding can clear without changing the exact payload.
            # Reuse its identity while preserving human decisions and removals.
            db.execute(f'''UPDATE facts f SET ready=true,superseded=false WHERE id=%s
                AND (NOT ready OR superseded) AND NOT removed AND NOT ({protected_sql()})''',(fact_id,))
        db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',(row['id'],target,deps[target],fact_id,row['revision_id']))
        for cite in citations[1:]:
            if cite['evidenceSha256']==primary['evidenceSha256']: continue
            db.execute('''INSERT INTO fact_evidence(fact_id,page_id,unit_id,citation,evidence_sha256)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',(fact_id,cite['pageId'],work_id,Jsonb(cite),cite['evidenceSha256']))
        from .observation_scope import origin
        outgoing=fact_revisions.observation_id(db,str(source['id']),subject['sourceSubjectId'],
            origin(row['source_key'],target,field),existing_observation)
        saved=db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
        fact_revisions.materialize(db,saved,subject_id=subject['sourceSubjectId'],observation=outgoing,
            visibility=source['fact_visibility'])
        count+=1

    for ref,item in index['entities'].items():
        if not publishable('entity:'+ref): continue
        subject=entities[ref];target='entity:'+ref
        refs=subject_evidence(item,packet)
        if item['name']: emit(target,subject,'name',item['name'],refs)
        if item['label']: emit(target,subject,'source_label',item['label'],refs)
        if item['parentId']:
            parent=entities[item['parentId']]
            emit(target,subject,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1',
                'relation':'parent','targetSourceSubjectId':parent['sourceSubjectId']},refs)
    for item in graph['claims']:
        target='claim:'+item['id']
        if not publishable(target): continue
        value=item['value'];field=item['field']
        if field=='climb_reference':
            linked=entities[item['targetId']];value={'subjectKey':linked['key'],'kind':linked['kind'],'name':linked['name']}
            if item['value']: value['summary']=item['value']
            emit(target,entities[item['subjectId']],'subject_relation',{
                'schemaVersion':1,'contract':'source.subject-relation.v1','relation':'climb_reference',
                'targetSourceSubjectId':linked['sourceSubjectId']},item['evidence'])
        elif field=='location':
            subject=entities[item['subjectId']]
            parent=entities.get(index['entities'][item['subjectId']]['parentId'])
            value=spatial.observation(item['spatial'],subject['sourceSubjectId'],subject['kind'],
                parent['sourceSubjectId'] if parent else None)
            from .reviewed_contract import validate_spatial
            validate_spatial(value)
            field='spatial_observation'
        elif field=='discipline':
            value={'disciplines':[item['value']]};field='climbing_discipline'
        elif item['uncertain']:
            value={'type':'source_alternatives','value':value,'alternatives':item['alternatives'],'explanation':item['note']}
        else:
            from .climbing_information import related_value
            reference = related_value(item,entities)
            if reference is not None:
                value = reference
        if field=='source_attribute': field='source_'+re.sub(r'[^\w]+','_',semantics.identity(item['sourceField'])).strip('_')
        field,value=catalogue_cell(field,value,[anchors[r].get('text') or '' for r in item['evidence'] if r in anchors])
        emit(target,entities[item['subjectId']],field,value,item['evidence'],feature=index['features'].get(item['featureId']),
             uncertain=item['uncertain'],note=item['note'],existing_observation=item.get('existingObservationId'))
    current_features=[]
    for item in ([] if field_scope else graph['features']):
        target='feature:'+item['id']
        if not feature_accepted(item['id']): continue
        anchor=anchors[item['anchorId']];identifier=stable_id(row['id'],item['id'],deps[target])
        links={'subjectKeys':[entities[s]['key'] for s in item['subjectIds'] if entity_accepted(s)],
               'featureKeys':[stable_id(row['id'],f) for f in item['relatedFeatures']]}
        previous_feature=db.execute('SELECT relationships FROM topo_features WHERE id=%s',(identifier,)).fetchone()
        if previous_feature and previous_feature['relationships']!=links:
            # A projection repair retains the exact old geometry/relationships
            # as history and creates the newly bound feature separately.
            identifier=stable_id(identifier,digest(links))
        current_features.append(identifier)
        cite=source_citation(version_id,anchor,pages[anchor['pageId']],item['label'] or item['meaning'],item)
        db.execute('''INSERT INTO topo_features(id,interpretation_id,revision_id,feature_key,image_sha256,kind,label,geometry,relationships,citation,ready)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true) ON CONFLICT(id) DO UPDATE
            SET ready=true,superseded=false WHERE NOT topo_features.ready OR topo_features.superseded''',
            (identifier,row['id'],row['revision_id'],stable_id(row['id'],item['id']),anchor['imageSha256'],item['kind'],item['label'],
             Jsonb(item['geometry']),Jsonb(links),Jsonb(cite)))
        subjects=feature_subjects(item)
        if subjects and not evidence_annotation(item,graph):
            subject=entities[subjects[0]]
            field={'route_line':'topo_line','map_marker':'map_position','topo_reference':'topo_reference','rock_photo':'rock_photo'}.get(item['kind'],'topo_feature')
            value={'type':'topo_feature','featureId':identifier,'kind':item['kind'],'label':item['label'],
                   'meaning':item['meaning'],'imageSha256':anchor['imageSha256'],'geometry':item['geometry'],**links}
            for subject_id in (subjects if item['kind']=='rock_photo' else subjects[:1]):
                emit(target,entities[subject_id],field,value,[item['anchorId']],feature=item)
    # Retain decisions and prepared exact payloads. Supersede only this unit's
    # obsolete unapproved projections, never unrelated facts or source bytes.
    for saved in db.execute('''SELECT p.target,p.dependency_sha256,f.id FROM interpretation_publications p
        JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND NOT f.superseded''',(row['id'],)).fetchall():
        # Projection fixes can change a subject key without changing the
        # source interpretation or its semantic dependency checks.
        if saved['id'] not in emitted_ids and str(saved['id']) not in emitted_ids:
            db.execute(f'UPDATE facts f SET superseded=true,ready=false WHERE id=%s AND NOT ({protected_sql()})',(saved['id'],))
    db.execute('''UPDATE topo_features SET superseded=true,ready=false WHERE interpretation_id=%s
        AND NOT(id=ANY(%s::uuid[])) AND NOT superseded''',(row['id'],current_features))
    # Approval history is immutable, but it is not the current projection. An
    # independently checked new parent/identity must not keep its old parent
    # merely because that former reading once received an approval.
    strict=lambda target: checks.get(target)=='accepted' and target not in strict_blocked and 'graph' not in strict_blocked
    strict_closure=verification_closure(graph,packet,strict)
    strict_targets=set(strict_closure)
    for item in graph['claims']:
        target='claim:'+item['id']
        if (strict(target) and 'entity:'+item['subjectId'] in strict_closure
                and (not item['targetId'] or 'entity:'+item['targetId'] in strict_closure)
                and (not item['featureId'] or 'feature:'+item['featureId'] in strict_closure)):
            strict_targets.add(target)
    from .current_publications import advance
    # The subject key each target's entity has in this revision: a verified fact of an earlier key is not carried on
    # its old subject (current_publications.advance).
    identities={'entity:'+ref:projections[ref]['key'] for ref in index['entities'] if projections.get(ref)}
    identities.update({'claim:'+c['id']:projections[c['subjectId']]['key'] for c in index['claims'].values()
                       if projections.get(c['subjectId'])})
    retired_subjects=advance(db,row,{str(identifier) for identifier in emitted_ids},strict_targets,deps,checks,strict_blocked,
            {'coverage:'+anchor for anchor in packet['targets']},identities=identities)
    if not field_scope:refresh_parent_projections(db,version_id,[*(item['key'] for item in entities.values()),*retired_subjects])
    if retired_subjects:
        from .climb_assembly import request
        request(db,version_id,unit_id=work_id)
    audit(db,None,'interpretation.projection_updated',row['id'],
          {'recipe':PUBLICATION_RECIPE,'revisionId':str(row['revision_id']),'workId':str(work_id),
           'readinessPolicy':READINESS_POLICY,'evidenceSha256':row['evidence_blob'],'inputsSha256':inputs,
           'meaning':'Reproject existing native checks; no source interpretation or human decision changed.'})
    from .parser_feedback import observe
    observe(db,row,graph,packet,checks,blocked)
    return count


# A catalogue's bolt columns are the bolts' state, not the protection to bring (Cabo da Roca, 2026-11-20): a row reads
# "Style: Traditional | ... | Bolt Conditions: Good | Rebolted: Yes (Cosiroc RR)", and both cells were read as
# protection, so the climb showed "gear: Good / Yes (Cosiroc RR)". A protection claim whose value is exactly such a cell
# of its own evidence is the bolts' condition (information[equipment]) or their rebolting (a REBOLTED history entry
# that keeps the cell's words); "Rebolted: No" is a condition, never a rebolting. The Style column stays the style.
BOLT_CONDITION_LABELS = ('bolt conditions', 'bolt condition', 'bolts condition', 'estado das chapas', 'estado das plaquetes',
                         'estado do equipamento', 'estado das ancoragens', 'condição das ancoragens', 'condição das chapas',
                         'condição dos plaquetes')
REBOLTED_LABELS = ('rebolted', 'rechapado', 'rechapada', 'reequipado', 'reequipada', 're-equipado', 're-equipada')


# The catalogue's other columns, where a cell rendered as words ends when the next column follows it (Cabo da Roca,
# 2026-11-20: "Bolt Conditions Good Rebolted No (316L) Rock Type Granite # 10 Route Name Tweedledum").
CATALOGUE_LABELS = ('rock type', 'route name', 'sub sector', 'grade', 'quality', 'opened by', 'opened', 'date', 'style',
                    'type', 'single/multipitch/boulder', 'length', 'pitches', 'height')


def catalogue_cell(field, value, texts, fields=('protection',)):
    """(field, value) for a claim: a protection claim (or, with fields, a gear or hazard claim) that is a bolt-condition
    or rebolted cell of its own evidence is filed as that, with the column's label kept in the words; anything else
    unchanged."""
    if field not in fields or not isinstance(value, str) or not value.strip():
        return field, value
    # The reading may end the cell with punctuation the catalogue does not print ("No bolts." for "No bolts").
    cell = re.escape(value.strip().rstrip('.;,').strip())
    labels = (*BOLT_CONDITION_LABELS, *REBOLTED_LABELS, *CATALOGUE_LABELS)
    # A cell ends at the next cell (a pipe, the next bolt column's label), the next row ("# 5"), or the text's end; a
    # catalogue may print it "Bolt Conditions: Good |" or, rendered as words, "Bolt Conditions Good Rebolted Yes".
    ends = r'(?=\s*(?:\||$|[.,;]|#\s*:?\s*\d|(?:' + '|'.join(re.escape(l) for l in labels) + r')\b))'
    for text in texts:
        for group, kind in ((BOLT_CONDITION_LABELS, 'condition'), (REBOLTED_LABELS, 'rebolted')):
            match = re.search(r'(?:^|\||\s)(' + '|'.join(re.escape(l) for l in group) + r')\s*:?\s*' + cell + ends,
                              text or '', re.IGNORECASE | re.MULTILINE)
            if not match:
                continue
            label = match.group(1).strip()
            if kind == 'rebolted' and re.match(r'(?i)(yes|sim)\b', value.strip()):
                return 'rebolted_by', value.strip()
            return 'equipment_condition', f'{label}: {value.strip()}'
    return field, value


CELLS_REPROJECTED = 'interpretation.catalogue_cells_reprojected'
CELLS_DONE = 'interpretation.catalogue_cells_done'
CELLS_PER_PASS = 3
_cells_checked = {'at': None}


def _cells_resource():
    import uuid
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + CELLS_DONE))


def misfiled_cell_roots(db, limit=2000):
    """Roots publishing a current protection fact that is a bolt-condition or rebolted cell of its own page, and not yet
    re-projected for it."""
    rows = db.execute('''SELECT p.interpretation_id,f.value#>>'{}' AS value,g.text FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id JOIN pages g ON g.id=f.page_id
        JOIN versions v ON v.id=f.version_id AND v.current
        WHERE f.field='protection' AND NOT f.superseded AND NOT f.removed AND jsonb_typeof(f.value)='string'
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=p.interpretation_id AND a.action=%s)
        ORDER BY p.interpretation_id LIMIT %s''', (CELLS_REPROJECTED, limit)).fetchall()
    roots = []
    for row in rows:
        if str(row['interpretation_id']) not in roots and catalogue_cell('protection', row['value'], [row['text']])[0] != 'protection':
            roots.append(str(row['interpretation_id']))
    return roots


def maintain_catalogue_cells(db, *, clock=None):
    """From climb_work.maintain, every 10 minutes until done: re-project CELLS_PER_PASS roots whose protection facts are
    bolt cells, so catalogue_cell files them as equipment and rebolting (their climbs are judged again by the
    projection). Each root once; done once none is left."""
    import time
    from .db import audit
    if db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s LIMIT 1', (_cells_resource(), CELLS_DONE)).fetchone():
        return []
    now = (clock or time.monotonic)()
    if _cells_checked['at'] is not None and now - _cells_checked['at'] < 600:
        return []
    _cells_checked['at'] = now
    roots = misfiled_cell_roots(db)
    if not roots:
        audit(db, None, CELLS_DONE, _cells_resource(), {'policy': 'catalogue-cells-v1'})
        return []
    done = []
    for identifier in roots[:CELLS_PER_PASS]:
        row = db.execute("SELECT * FROM interpretation_units WHERE id=%s AND revision_id IS NOT NULL FOR UPDATE SKIP LOCKED",
                         (identifier,)).fetchone()
        if not row:
            continue
        reconcile(db, row, force=True)
        audit(db, None, CELLS_REPROJECTED, row['id'], {'policy': 'catalogue-cells-v1'})
        done.append(identifier)
    return done


def pending_sql():
    return '''i.revision_id IS NOT NULL AND i.state<>'excluded' AND NOT EXISTS(
        SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action='interpretation.projection_updated'
        AND a.details->>'recipe'=%s AND a.details->>'revisionId'=i.revision_id::text
        AND a.details->>'readinessPolicy'=%s AND a.details->>'evidenceSha256'=i.evidence_blob)'''


def pending(db,version_id):
    return bool(db.execute('SELECT 1 FROM interpretation_units i WHERE i.version_id=%s AND '+
        pending_sql()+' LIMIT 1',(version_id,PUBLICATION_RECIPE,READINESS_POLICY)).fetchone())


def reconcile(db,row,*,force=False,restore=False):
    """Withdraw obsolete readiness before a changed native input is observable.

    Historical native checks can still prove unchanged portions of a corrected
    draft. Every emitted target must match its current dependency and the full
    accepted parent/feature closure. A missing new review supplies no authority.
    """
    from . import blobs
    from .interpretation import graph_for,check_status,findings
    import json

    # One re-projection per interpretation at a time: a second pass waits here, then sees the first one's marker.
    # Before 2026-11-20 two passes 0-10 s apart both re-projected the same revision with identical inputs (fd45a327).
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('reproject:'+str(row['id']),))
    current=db.execute('SELECT i.* FROM interpretation_units i WHERE i.id=%s AND ('+
                       '%s OR ('+pending_sql()+'))',
                       (row['id'],force,PUBLICATION_RECIPE,READINESS_POLICY)).fetchone()
    if not current:return
    graph=graph_for(db,current);packet=json.loads(blobs.read(current['evidence_blob']))
    deps,checks=check_status(db,current,graph,packet)
    # Keep attribution to real retained native work. Publication's gates, not
    # the existence of this ID, decide whether anything is eligible to emit.
    reviewed=db.execute('''SELECT c.work_id FROM interpretation_checks c JOIN units u ON u.id=c.work_id
        WHERE c.interpretation_id=%s ORDER BY u.ordinal DESC LIMIT 1''',(current['id'],)).fetchone()
    if not reviewed:
        reviewed=db.execute('SELECT work_id FROM interpretation_revisions WHERE id=%s',
                            (current['revision_id'],)).fetchone()
    blocked={f['target'] for f in findings(db,current['id'])}|{f['target'] for f in k.validate(graph,packet)}
    # A pass whose inputs did not change since the LAST projection of this root projects nothing new, unless it restores.
    # Only the last one counts: a comparison withholds its source readings while it runs (a projection with other inputs),
    # and when it ends the inputs return to an earlier projection's. Matching any earlier projection returned here then,
    # and the readings stayed withdrawn (sidecar-e7's 19e QA, 2026-11-22; Cabo 01ed6be6's identity comparisons, 12:37Z).
    marker={'recipe':PUBLICATION_RECIPE,'revisionId':str(current['revision_id']),'readinessPolicy':READINESS_POLICY,
            'evidenceSha256':current['evidence_blob'],'inputsSha256':reprojection_inputs(deps,checks,blocked,settled_at(current))}
    last=None if restore else db.execute('''SELECT a.details FROM audit a WHERE a.resource_id=%s
            AND a.action='interpretation.projection_updated' ORDER BY a.created_at DESC, a.id DESC LIMIT 1''',
            (current['id'],)).fetchone()
    if last and all((last['details'] or {}).get(key)==value for key,value in marker.items()):
        return
    publish(db,current,graph,packet,checks,deps,reviewed['work_id'],blocked)


def refresh(db, version_id):
    """Reconcile retained publication readiness in bounded automatic passes."""

    if not db.execute('''SELECT 1 FROM audit WHERE resource_id=%s
            AND action='interpretation.parent_projection_upgraded' AND details->>'recipe'=%s''',
            (version_id,PARENT_PROJECTION_RECIPE)).fetchone():
        keys=[r['key'] for r in db.execute('''SELECT DISTINCT e.key FROM entities e
            JOIN facts f ON f.subject_key=e.key AND f.version_id=e.version_id
            JOIN interpretation_publications p ON p.fact_id=f.id
            JOIN interpretation_units i ON i.id=p.interpretation_id
            WHERE e.version_id=%s AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded' ''',
            (version_id,)).fetchall()]
        refresh_parent_projections(db,version_id,keys)
        audit(db,None,'interpretation.parent_projection_upgraded',version_id,
              {'recipe':PARENT_PROJECTION_RECIPE,'subjects':len(keys),
               'meaning':'Rebuild only derived hierarchy from existing verified relationship facts; no candidate or fact replay.'})

    rows=db.execute('SELECT i.* FROM interpretation_units i WHERE i.version_id=%s AND '+pending_sql()+
        ' ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i',
        (version_id,PUBLICATION_RECIPE,READINESS_POLICY)).fetchall()
    for row in rows:
        reconcile(db,row)
