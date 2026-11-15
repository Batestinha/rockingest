"""Keep a consumer's own publication out of its independent identity hints."""
import json
import re

from . import blobs


def pending_definitions(db,row,packet,current,graph,active,*,maximum=8192,targets=None):
    """Supply current source-defined comparison candidates during peer repair.

    Publication readiness is not a technical ID registry. A withheld catalogue
    can still define a registered candidate named by a native identity finding.
    Its CURRENT graph and primary originals, never an old display projection,
    supply the fallible reading. At most 8 KiB is added to the established
    context, preserving existing explicit references even when their ordinary
    retrieval budget is full. This function accepts nothing and writes nothing.
    """
    from . import knowledge as k
    from .db import canonical
    from .interpretation import graph_for
    from .interpretation_publish import projected_identities
    from .semantics import normalize

    from .climb_context_work import targets as dependency_targets
    selected=None if targets is None else dependency_targets(graph,packet,{'targets':targets})
    entities=[e for e in graph['entities'] if selected is None or 'entity:'+e['id'] in selected]
    wanted={e['existingKey'] for e in entities if e.get('existingKey')}
    wanted.update(c['key'] for q in packet.get('identityComparisons',{}).get('questions',[])
                  if selected is None or q['target'] in selected for c in q['candidates'])
    # A newly referenced parent may not know the defining reading's key yet.
    # Shared defining originals can retrieve that reading as a candidate; a
    # name match alone cannot. Native comparison still decides identity.
    context_refs={}
    for entity in entities:
        definitions=set(k.definition_evidence(entity,packet))&set(entity['evidence'])
        if definitions and not definitions&set(packet['targets']):
            context_refs.setdefault(entity['kind'],set()).update(definitions)
    names={};preferred={};subjects={e['id']:e for e in graph['entities']}
    for finding in active:
        if finding.get('code')!='identity' or selected is not None and finding.get('target') not in selected:continue
        mentioned={value.lower() for value in re.findall(
            r'\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b',
            finding.get('reason','')+' '+finding.get('resolution',''))}
        wanted.update(mentioned)
        subject=subjects.get(finding.get('target','').removeprefix('entity:'))
        for key in mentioned:
            if subject and subject['name']:names.setdefault(key,set()).add(normalize(subject['name']).casefold())
            preferred.setdefault(key,set()).update(finding.get('evidence',[]))
    wanted=sorted(wanted-current.keys())[:64]
    if not wanted and not context_refs:return current,{}
    records=db.execute('SELECT key,citation FROM entities WHERE version_id=%s AND key=ANY(%s)',
                       (row['version_id'],wanted)).fetchall()
    registered={r['key'] for r in records}
    if not registered and not context_refs:return current,{}
    # A checked entity can be indexed before its image coverage allows any
    # fact publication. Its original anchor (and native finding evidence)
    # locates the defining unit in that case. These are lookup hints only;
    # the current foreign graph must still project the exact requested key.
    refs={r['citation'].get('locator',{}).get('anchorId',r['citation'].get('anchorId')) for r in records}
    refs.update(ref for f in active if f.get('code')=='identity' for ref in f.get('evidence',[]))
    context_anchors={ref for values in context_refs.values() for ref in values}
    refs=(sorted(context_anchors)+sorted(refs-context_anchors-{None}))[:64]
    owners=db.execute('''WITH owners AS MATERIALIZED (
        SELECT p.interpretation_id,0 priority FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            WHERE f.version_id=%s AND f.subject_key=ANY(%s) AND NOT f.removed AND p.target LIKE 'entity:%%'
        UNION ALL SELECT a.interpretation_id,CASE WHEN a.id=ANY(%s) THEN 2 ELSE 1 END
            + CASE WHEN i.page_ids ? a.page_id::text THEN 1 ELSE 0 END
            FROM evidence_anchors a JOIN interpretation_units i ON i.id=a.interpretation_id WHERE a.id=ANY(%s)),
        ranked AS (SELECT interpretation_id,max(priority) priority FROM owners GROUP BY interpretation_id)
        SELECT i.* FROM ranked o JOIN interpretation_units i ON i.id=o.interpretation_id
        JOIN versions v ON v.id=i.version_id
        WHERE i.version_id=%s AND v.current AND i.id<>%s AND i.state<>'excluded'
        AND i.revision_id IS NOT NULL ORDER BY o.priority DESC,i.ordinal,i.id LIMIT 32''',
        (row['version_id'],sorted(registered),sorted(context_anchors),refs,row['version_id'],row['id'])).fetchall()
    result=dict(current);origins={};cost=0;numbers={};candidates={}
    for owner in owners:
        source=json.loads(blobs.read(owner['evidence_blob']));draft=graph_for(db,owner)
        projections=projected_identities(owner,draft,source);anchors={a['id']:a for a in source['anchors']}
        for entity in draft['entities']:
            projection=projections.get(entity['id'])
            if not projection or projection['key'] in result:continue
            local=[ref for ref in k.definition_evidence(entity,source) if ref in source['targets'] and ref in anchors]
            if not local:continue
            if (projection['key'] not in registered
                    and not set(local)&context_refs.get(entity['kind'],set())):continue
            anchor=anchors[local[0]];page=anchor['pageId']
            if page not in numbers:
                original=db.execute('SELECT number FROM pages WHERE id=%s AND version_id=%s',
                                    (page,row['version_id'])).fetchone()
                if not original:continue
                numbers[page]=original['number']
            key=projection['key']
            hint={'key':key,'kind':entity['kind'],
                'name':entity['name'] or (entity['kind'].title()+' '+entity['label'] if entity['label'] else 'Unnamed '+entity['kind']),
                'label':entity['label'],'parent_key':projection['parentKey'],
                'citation':{'pageId':page,'pageNumber':numbers[page],'anchorId':anchor['id'],
                    **{field:anchor[field] for field in ('sourceBlock','sourcePart') if anchor.get(field) is not None}}}
            # Matching a native finding's subject name and original anchor
            # ranks retrieval; it never proves that two climbs are the same.
            rank=(normalize(entity['name']).casefold() not in names.get(key,set()),
                  anchor['id'] not in preferred.get(key,set()),owner['ordinal'],str(owner['id']))
            if key not in candidates or rank<candidates[key][0]:
                candidates[key]=(rank,hint,{'interpretationId':str(owner['id']),'anchorId':anchor['id']})
    for key,(rank,hint,origin) in sorted(candidates.items(),key=lambda item:(item[1][0][:2],item[0])):
        size=len(canonical(hint))
        if cost+size>maximum:continue
        result[key]=hint;cost+=size;origins[key]=origin
    return result,origins


def independent(db, row, packet, current, keys):
    """Read foreign source views, rather than the mutable display index.

    These are still suggestions requiring native review. A foreign reference
    establishes that a key is useful, not that every field currently stored in
    ``entities`` came from that reference. In particular, this consumer may
    have supplied the index's current name, parent and locator itself.
    """
    from .interpretation import compact_identity
    from .current_publications import active_sql

    keys=sorted(set(keys)&current.keys())
    if not keys:return current
    result=dict(current);views={}
    definitions=db.execute('''SELECT DISTINCT ON(f.subject_key) f.subject_key,f.subject_kind,
        f.subject_name,f.field,f.value,f.citation FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND f.subject_key=ANY(%s) AND i.id<>%s
        AND i.state<>'excluded' AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+'''
        AND p.target LIKE 'entity:%%' AND f.field IN ('name','source_label')
        ORDER BY f.subject_key,i.ordinal,i.id,(f.field='name') DESC,f.created_at DESC,f.id''',
        (row['version_id'],keys,row['id'])).fetchall()
    for fact in definitions:
        # The publisher records its exact source view inside the immutable
        # citation. No alias lookup or current aggregate is needed to recover
        # that view's parent or original identity locator.
        view=fact['citation'].get('locator',{}).get('subject',{})
        if view.get('key')!=fact['subject_key'] or not view.get('citation'):continue
        view=compact_identity(view)
        if fact['field']=='name':view['name']=fact['value']
        else:view.update(name=fact['subject_name'],label=fact['value'])
        view['kind']=fact['subject_kind']
        views[fact['subject_key']]=view

    own=set(packet['targets'])
    unresolved=set(keys)-views.keys()
    def retain(bundle):
        for item in bundle.get('identities',[]):
            key=item['key']
            if key not in unresolved or item.get('citation',{}).get('anchorId') in own:continue
            # No current foreign definition was found above. The aggregate's
            # name/type/label can therefore be this consumer's own publication,
            # just like its parent and locator. It cannot invalidate the actual
            # external reading retained here. A changed foreign definition
            # takes precedence through ``definitions``, never through this index.
            if not item.get('citation',{}).get('anchorId'):continue
            views[key]=item;unresolved.remove(key)
    retain(packet)
    if unresolved:
        # Existing roots may already contain the self-derived index. Recover
        # the last external hint from actual immutable paid-call inputs. New
        # handoffs retain that hint directly, so this bounded recovery is not
        # repeated on their subsequent calls. No response/check is rewritten.
        history=db.execute('''SELECT DISTINCT u.ordinal,u.input->>'evidenceBlob' AS blob
            FROM units u WHERE u.version_id=%s AND u.input->>'interpretationId'=%s
            AND EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
            ORDER BY u.ordinal DESC LIMIT 32''',(row['version_id'],str(row['id']))).fetchall()
        for old in history:
            if not unresolved:break
            if old['blob']:retain(json.loads(blobs.read(old['blob'])))

    # Hierarchy may be independently established by a different source view
    # from the one defining the name. Only actual current verified relations
    # contribute here; this root's own relation can never echo back through
    # the display index. The stored parent key avoids arbitrary UUID aliases.
    parents=db.execute('''SELECT DISTINCT f.subject_key,
        CASE WHEN f.field='parent' THEN f.value->>'subjectKey'
             ELSE f.citation->'locator'->'subject'->>'parent_key' END AS parent_key
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND i.id<>%s
        AND i.state<>'excluded' AND f.ready AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+'''
        AND p.target LIKE 'entity:%%' AND (f.field='parent' OR (
            f.field='subject_relation' AND f.value->>'relation'='parent'
            AND EXISTS(SELECT 1 FROM source_entity_bindings b
                WHERE b.entity_key=f.citation->'locator'->'subject'->>'parent_key'
                AND b.source_subject_id::text=f.value->>'targetSourceSubjectId')))
        ORDER BY f.subject_key,parent_key LIMIT 100001''',
        (row['version_id'],row['id'])).fetchall()
    if len(parents)>100000:raise ValueError('source_parent_claim_bound')
    from .parent_claims import resolve
    from .interpretation_publish import sector_headings
    by_key=resolve(parents,sector_headings(db,row['version_id']))
    for key,view in views.items():
        result[key]={**view,'parent_key':by_key.get(key)}
    # A foreign feature/reference proves that a key is used, not that the
    # mutable index's fields came from that foreign source. With no external
    # view, leave a gap for pending_definitions() to retrieve from the current
    # foreign graph and originals. Never return the consumer's own fallback.
    for key in unresolved:
        result.pop(key,None)
    return result
