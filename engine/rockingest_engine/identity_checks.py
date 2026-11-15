"""Review only relevant identity changes and reuse stronger earlier checks."""
from .db import digest,audit
from .semantics import normalize,placeholder

POLICY='scoped-source-identities-v2'
NARROWING_POLICY='retired-identity-alternatives-v1'

def relevant(graph,bundle,target):
    index={e['id']:e for e in graph['entities']};known={e['key']:e for e in bundle.get('identities',[])}
    kind,_,identifier=target.partition(':')
    if kind=='entity':roots=[identifier]
    elif kind=='coverage':
        roots=[e['id'] for e in graph['entities'] if identifier in e['evidence']]
        roots += [c['subjectId'] for c in graph['claims'] if identifier in c['evidence']]
        roots += [s for f in graph['features'] if identifier==f['anchorId'] for s in f['subjectIds']]
    else:return {}
    entities={};pending=list(roots)
    while pending:
        ref=pending.pop()
        if ref in entities or ref not in index:continue
        e=index[ref];entities[ref]=e
        if e['parentId']:pending.append(e['parentId'])
    def same_name(left,right):
        return bool(left and right and not placeholder(left) and not placeholder(right)
            and normalize(left).casefold()==normalize(right).casefold())
    result={}
    for e in entities.values():
        parent=index.get(e['parentId']);existing=e.get('existingKey')
        for candidate in known.values():
            if candidate['key']==existing:
                result[candidate['key']]=candidate;continue
            if same_name(e['name'],candidate['name']):
                result[candidate['key']]=candidate;continue
            if candidate['kind']!=e['kind']:continue
            source_parent=known.get(candidate.get('parent_key'))
            parent_matches=(not e['parentId'] and not candidate.get('parent_key')) or bool(parent and (
                parent.get('existingKey')==candidate.get('parent_key') and parent.get('existingKey') or source_parent and (
                same_name(parent['name'],source_parent['name']) or parent['label'] and parent['label']==source_parent['label'])))
            if not parent_matches:continue
            if same_name(e['name'],candidate['name']) or e['label'] and e['label']==candidate['label']:
                result[candidate['key']]=candidate
    for question in bundle.get('identityComparisons',{}).get('questions',[]):
        if question['target'] not in {'entity:'+ref for ref in entities}:continue
        for candidate in question['candidates']:
            if candidate['key'] in known:result[candidate['key']]=known[candidate['key']]
    return result

def dependencies(graph,bundle,base):
    from .source_retrieval import IDENTITY_SUPPORT_POLICY
    from .image_variants import semantic_anchor
    anchors={a['id']:semantic_anchor(a) for a in bundle.get('anchors',[])}
    def obligation(target,value):
        candidates=relevant(graph,bundle,target)
        support={}
        if bundle.get('identitySupportPolicy')==IDENTITY_SUPPORT_POLICY:
            # A suggested key is not a substitute for its original evidence.
            # Only matching subjects' new support changes their obligation;
            # accepted line geometry and independent attributes stay intact.
            introduced=set(bundle.get('identitySupportAnchors',[]))
            refs={c.get('citation',{}).get('anchorId') for c in candidates.values()}&introduced
            support={'identitySourceEvidence':{ref:anchors[ref] for ref in sorted(refs) if ref in anchors}} if refs else {}
        return digest({'policy':POLICY,'dependency':value,'identityCandidates':candidates,**support})
    # Completeness of an anchor does not depend on identities offered from
    # elsewhere in the source; the entity checks review those relationships.
    return {target:obligation(target,value) if target.startswith('entity:') else value
            for target,value in base.items()}


def narrower_dependencies(graph,before,after,targets):
    """A removed unused alternative can narrow an actual native obligation.

    Start with the immutable graph and packet the reviewer saw. Remove only
    retired identity suggestions; preserve every original, policy, selected
    key, relationship and remaining suggestion. The caller must still compare
    this derived fingerprint with the CURRENT obligation and prove acceptance
    from the retained native receipt. This function grants no acceptance.
    """
    from . import knowledge as k
    if before.get('identityContextPolicy')!=POLICY or after.get('identityContextPolicy')!=POLICY:
        return {}
    result={};memo={};entities={e['id']:e for e in graph['entities']}
    for target in sorted(t for t in targets if t.startswith('entity:')):
        known=relevant(graph,before,target);needed=relevant(graph,after,target)
        removed=tuple(sorted(known.keys()-needed.keys()))
        if not removed or any(known.get(key)!=value for key,value in needed.items()):continue
        selected=set();seen=set();ref=target.removeprefix('entity:')
        while ref in entities and ref not in seen:
            seen.add(ref);item=entities[ref]
            if item.get('existingKey'):selected.add(item['existingKey'])
            ref=item['parentId']
        if selected.intersection(removed):continue
        if removed not in memo:
            narrowed={**before,'identities':[item for item in before.get('identities',[]) if item['key'] not in removed]}
            memo[removed]=k.dependencies(graph,narrowed)
        if target in memo[removed]:
            result[target]={'dependency':memo[removed][target],'retiredIdentityKeys':list(removed)}
    return result

def adopt(db,row,graph,before,after):
    """A previous broader native check proves an unchanged narrower obligation."""
    from . import knowledge as k
    if before.get('identityContextPolicy')==after.get('identityContextPolicy')==POLICY:return
    if after.get('identityContextPolicy')!=POLICY:return
    old=k.dependencies(graph,before);new=k.dependencies(graph,after)
    before_base={**before};after_base={**after}
    for packet in (before_base,after_base):
        packet.pop('identityContextPolicy',None);packet.pop('identityContextSha256',None)
    old_base=k.dependencies(graph,before_base);new_base=k.dependencies(graph,after_base)
    known={i['key']:i for i in before.get('identities',[])}
    for target in old.keys()&new.keys():
        if old[target]==new[target] or old_base[target]!=new_base[target]:continue
        needed=relevant(graph,after,target)
        if any(known.get(key)!=value for key,value in needed.items()):continue
        copied=db.execute('''INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
            SELECT interpretation_id,target,%s,revision_id,work_id,status,evidence FROM interpretation_checks
            WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s AND status='accepted'
            ON CONFLICT DO NOTHING''',(new[target],row['id'],target,old[target])).rowcount
        if copied:audit(db,None,'interpretation.check_scope_reused',row['id'],{'target':target,'oldDependency':old[target],
            'newDependency':new[target],'policy':POLICY,'nativeCheckUnchanged':True,'candidateChanged':False})
