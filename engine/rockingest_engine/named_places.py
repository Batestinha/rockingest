"""Discover source-name comparisons; matching names never establish identity."""
from collections import defaultdict

from .semantics import identity,placeholder
from . import current_definitions


def comparable(left,right):
    a,b=left['parent_key'],right['parent_key']
    return (not a or not b or a==b or bool(left.get('parent_subject_id')
            and left['parent_subject_id']==right.get('parent_subject_id')))


def candidates(db,version_id):
    # Use the actual defining publication, including its original parent view.
    # The mutable display index may contain a later consumer's own projection.
    rows=db.execute('''SELECT DISTINCT f.subject_key AS key,f.subject_kind AS kind,
        f.value AS name,coalesce(f.citation->'locator'->'subject'->>'label','') AS label,
        f.citation->'locator'->'subject'->>'parent_key' AS parent_key,
        b.source_subject_id AS parent_subject_id,p.interpretation_id,p.target,i.ordinal,
        p.dependency_sha256,i.version_id,i.evidence_blob,r.graph_blob,
        f.citation->'locator'->>'anchorId' AS anchor
        FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_units i ON i.id=p.interpretation_id
        JOIN interpretation_revisions r ON r.id=i.revision_id
        LEFT JOIN source_entity_bindings b
          ON b.entity_key=f.citation->'locator'->'subject'->>'parent_key'
        WHERE f.version_id=%s AND f.field='name' AND jsonb_typeof(f.value)='string'
        AND f.ready AND NOT f.superseded AND NOT f.removed AND i.state<>'excluded'
        AND p.target LIKE 'entity:%%' AND (f.subject_kind IN ('region','area','sector') OR (
          f.subject_kind='boulder' AND coalesce(f.citation->'locator'->'subject'->>'label','')=''))
        ORDER BY i.ordinal,p.interpretation_id,p.target,f.subject_key''',(version_id,)).fetchall()
    return discover(current_definitions.publications(rows))


def discover(rows):
    from .identity_comparisons import REFERENCE_BINDING_POLICY
    groups=defaultdict(list);result=defaultdict(dict)
    for row in sorted(rows,key=lambda r:(r['ordinal'],str(r['interpretation_id']),r['target'],r['key'])):
        token=identity(row['name'])
        if token and not placeholder(token):groups[(row['kind'],token)].append(row)
    for group in groups.values():
        for position,later in enumerate(group):
            prior=[row for row in group[:position] if comparable(row,later)]
            # A later view already using an earlier supported key must not be
            # asked to adopt a competing key in the reverse direction.
            if any(row['key']==later['key'] for row in prior):continue
            choices={}
            for earlier in prior:
                if earlier['interpretation_id']!=later['interpretation_id']:
                    choices.setdefault(earlier['key'],earlier)
            for earlier in choices.values():
                result[str(later['interpretation_id'])].setdefault(later['target'],[]).append({
                    'key':earlier['key'],'rootId':str(earlier['interpretation_id']),
                    'target':earlier['target'],'anchorId':earlier['anchor'],
                    'parentKey':earlier['parent_key'],'kind':earlier['kind'],'label':earlier['label'],
                    'name':earlier['name'],'sourceAnchors':[earlier['anchor']],
                    'sourceRole':'definition','comparisonKind':'named_place',
                    'bindingPolicy':REFERENCE_BINDING_POLICY})
    return result
