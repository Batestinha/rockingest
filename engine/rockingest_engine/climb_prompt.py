"""A native transport view of a climb, retaining the authoritative full input.

This selects complete existing records and originals; it never summarizes
source evidence, changes checks or supplies a replacement graph for commit.
"""
from . import knowledge as k

POLICY = 'climb-original-evidence-view-v1'
KEY = 'climbPromptPolicy'
KINDS = ('repair_interpretation', 'review_interpretation', 'diagnose_interpretation')
GUIDANCE = '''climbPrompt describes a transport view of the retained full candidate.
Check only requiredChecks and the selected scope. Other records remain in the
source and must remain unchanged; their omission here is not source absence.
otherEntities and otherAnchors are lookup indexes, never evidence for a claim.
Every included passage is complete. Original image attachment numbers remain
unchanged. Request a missing original by its exact anchor ID in a finding or
diagnosis step; do not guess its content. A requested coverage target includes
all records on that original. Corrections use a patch against baseRevision,
never a replacement graph; reviews still return checks, findings and dispositions.
Existing full-graph validation and independent checks apply.'''


def eligible(kind, data):
    from .climb_context_work import active
    return (kind in KINDS and active(data.get('climbContext')) and data.get('scope')
            and not any(data.get(key) for key in
                        ('reconciliationProtocol', 'imageVariantComparison', 'formatSourceBlob')))


def pin(kind, data):
    return {**data, KEY: POLICY} if eligible(kind, data) else data


def view(packet, graph, data):
    from .interpretation import prompt_packet
    from .climb_context_work import active
    full = prompt_packet(packet, False)
    if (data.get(KEY) != POLICY or not active(data.get('climbContext'))
            or not data.get('scope') or any(f['target'] == 'graph' for f in data.get('findings', []))):
        return full, graph, None
    index = k.index_graph(graph)
    names = {'entity': 'entities', 'claim': 'claims', 'feature': 'features', 'coverage': 'coverage'}
    scope = set(data['scope']) | set(data.get('targets', []))
    known = {prefix+':'+ref for prefix, collection in names.items() for ref in index[collection]}
    known.update('coverage:'+ref for ref in packet['targets'])
    if not scope <= known:
        return full, graph, None
    selected = {collection: set() for collection in names.values()}
    for target in scope:
        prefix, _, ref = target.partition(':')
        selected[names[prefix]].add(ref)
    coverage = set(selected['coverage'])
    # A whole-original coverage check must see its entire representation,
    # including records which the scoped climb does not itself own.
    for collection in ('entities', 'claims', 'features'):
        selected[collection].update(item['id'] for item in graph[collection]
            if coverage & set(item.get('evidence', [])) or item.get('anchorId') in coverage)
    while True:
        before = {name: set(refs) for name, refs in selected.items()}
        for ref in list(selected['entities']):
            entity = index['entities'].get(ref)
            if entity and entity.get('parentId'):
                selected['entities'].add(entity['parentId'])
        for claim in graph['claims']:
            if claim['subjectId'] in selected['entities']:
                selected['claims'].add(claim['id'])
            if claim['id'] in selected['claims']:
                selected['entities'].add(claim['subjectId'])
                if claim.get('targetId'):
                    selected['entities'].add(claim['targetId'])
                if claim.get('featureId'):
                    selected['features'].add(claim['featureId'])
        for feature in graph['features']:
            if set(feature['subjectIds']) & selected['entities']:
                selected['features'].add(feature['id'])
            if feature['id'] in selected['features']:
                selected['entities'].update(feature['subjectIds'])
                selected['features'].update(feature['relatedFeatures'])
        for ref in coverage:
            item = index['coverage'].get(ref, {})
            selected['claims'].update(item.get('claimIds', []))
            selected['features'].update(item.get('featureIds', []))
        if before == selected:
            break
    # Unknown relationship references are a full-graph defect, not permission
    # to hide the record whose original needs correction.
    if any(not refs <= set(index[name]) for name, refs in selected.items() if name != 'coverage'):
        return full, graph, None
    candidate = {name: [item for item in graph[name]
                        if item.get('id', item.get('anchorId')) in selected[name]] for name in graph}
    from .source_retrieval import referenced, requested_references, comparison_references
    refs = (referenced(candidate) | coverage | set(data.get('evidenceScope') or [])
            | set(data['climbContext'].get('evidence', []))
            | requested_references(data.get('findings', [])) | set(packet.get('legendSourceContext', [])))
    refs.update(comparison_references(packet, {'entity:'+ref for ref in selected['entities']}))
    from .identity_checks import relevant
    for ref in selected['entities']:
        for identity in relevant(graph, packet, 'entity:'+ref).values():
            anchor = identity.get('citation', {}).get('anchorId')
            if anchor:
                refs.add(anchor)
    for feature in selected['features']:
        refs.update(packet.get('featureSourceContext', {}).get(feature, []))
    from .image_sources import attached
    refs.update(a['id'] for a in attached(packet))
    # Retain each adjacent complete source row when its captured position is
    # known. This keeps labels/qualifications in local context, without using
    # a generated excerpt or rereading every unrelated catalogue entry.
    pages = {}
    for anchor in packet['anchors']:
        if isinstance(anchor.get('blockOrdinal'), (int, float)):
            pages.setdefault(anchor.get('pageId'), []).append(anchor)
    for anchors in pages.values():
        anchors.sort(key=lambda a: (a['blockOrdinal'], a['id']))
        selected_positions = [n for n, a in enumerate(anchors) if a['id'] in refs]
        for n in selected_positions:
            refs.update(a['id'] for a in anchors[max(0, n-1):n+2])
    source = {**full, 'anchors': [a for a in full['anchors'] if a['id'] in refs],
              'targets': [ref for ref in full['targets'] if ref in refs]}
    # Context coverage entries retain their exact status and edge lists. Their
    # unrelated records remain indexed, and are not requested checks here.
    candidate['coverage'] = [item for item in graph['coverage'] if item['anchorId'] in refs]
    manifest = {'policy': POLICY, 'scope': sorted(scope), 'authority': 'transport_view_only',
                'otherEntities': [{key: entity[key] for key in
                    ('id', 'kind', 'name', 'label', 'parentId', 'existingKey') if key in entity}
                    for entity in graph['entities'] if entity['id'] not in selected['entities']],
                'otherAnchors': [{key: anchor[key] for key in ('id', 'kind', 'pageId', 'headings') if key in anchor}
                    for anchor in packet['anchors'] if anchor['id'] not in refs]}
    return source, candidate, manifest
