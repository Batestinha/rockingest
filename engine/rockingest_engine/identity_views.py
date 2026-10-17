"""Keep a consumer's own publication out of its independent identity hints."""
import json

from . import blobs


def independent(db, row, packet, current, keys):
    """Read foreign source views, rather than the mutable display index.

    These are still suggestions requiring native review. A foreign reference
    establishes that a key is useful, not that every field currently stored in
    ``entities`` came from that reference. In particular, this consumer may
    have supplied the index's current name, parent and locator itself.
    """
    from .interpretation import compact_identity

    keys=sorted(set(keys)&current.keys())
    if not keys:return current
    result=dict(current);views={}
    definitions=db.execute('''SELECT DISTINCT ON(f.subject_key) f.subject_key,f.subject_kind,
        f.subject_name,f.field,f.value,f.citation FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND f.subject_key=ANY(%s) AND i.id<>%s
        AND i.state<>'excluded' AND NOT f.superseded AND NOT f.removed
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
            # Reference-only hints can predate a defining publication. Retain
            # their actual external source reading, never overwrite a changed
            # foreign name/type/label with a convenient historical suggestion.
            if any(item.get(field)!=current[key].get(field) for field in ('kind','name','label')):continue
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
    parents=db.execute('''SELECT DISTINCT ON(f.subject_key) f.subject_key,
        CASE WHEN f.field='parent' THEN f.value->>'subjectKey'
             ELSE f.citation->'locator'->'subject'->>'parent_key' END AS parent_key
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        WHERE f.version_id=%s AND f.subject_key=ANY(%s) AND i.id<>%s
        AND i.state<>'excluded' AND f.ready AND NOT f.superseded AND NOT f.removed
        AND p.target LIKE 'entity:%%' AND (f.field='parent' OR (
            f.field='subject_relation' AND f.value->>'relation'='parent'
            AND EXISTS(SELECT 1 FROM source_entity_bindings b
                WHERE b.entity_key=f.citation->'locator'->'subject'->>'parent_key'
                AND b.source_subject_id::text=f.value->>'targetSourceSubjectId')))
        ORDER BY f.subject_key,i.ordinal,i.id,f.created_at DESC,f.id''',
        (row['version_id'],keys,row['id'])).fetchall()
    by_key={item['subject_key']:item['parent_key'] for item in parents}
    for key,view in views.items():
        result[key]={**view,'parent_key':by_key.get(key)}
    return result
