"""Display locations from the exact native revision that published a fact.

These are presentation hints, never changes to a fact's approval payload. A later
candidate revision must not move the evidence of an already published fact.
"""
import json

from . import blobs, knowledge as k


def publication_contexts(db, facts):
    by_id = {str(f['id']): f for f in facts}
    if not by_id:
        return {}
    rows = db.execute('''SELECT p.fact_id,p.interpretation_id,p.target,p.dependency_sha256,r.graph_blob,
        w.receipt->>'contextBlob' AS context_blob
        FROM interpretation_publications p
        JOIN interpretation_revisions r ON r.id=p.revision_id
        JOIN units w ON w.id=r.work_id WHERE p.fact_id=ANY(%s::uuid[])''',
        (list(by_id),)).fetchall()
    graphs, packets, entity_deps, result, entries, identities = {}, {}, {}, {}, {}, []
    for row in rows:
        fact = by_id[str(row['fact_id'])]
        locator = fact['citation'].get('locator', {})
        if (row['target'] != locator.get('target')
                or row['dependency_sha256'] != locator.get('dependencySha256')
                or not row['context_blob']):
            continue
        if row['graph_blob'] not in graphs:
            graphs[row['graph_blob']] = k.index_graph(json.loads(blobs.read(row['graph_blob'])))
        if row['context_blob'] not in packets:
            packet = json.loads(blobs.read(row['context_blob']))
            packets[row['context_blob']] = packet
        graph = graphs[row['graph_blob']]
        packet = packets[row['context_blob']]
        anchors = {a['id']: a for a in packet['anchors']}
        claim = graph['claims'].get(row['target'].removeprefix('claim:')) if row['target'].startswith('claim:') else None
        feature = graph['features'].get(claim['featureId']) if claim else None
        # Claim publication already required independent acceptance of its
        # linked feature. Unbound neighbouring annotations have no such binding.
        if feature and (feature['kind'] != 'annotation' or claim['subjectId'] not in feature['subjectIds']):
            feature = None
        context = {'anchors': anchors, 'feature': feature}
        result[str(row['fact_id'])] = context
        unit = str(row['interpretation_id'])
        if row['target'].startswith('entity:'):
            identities.append((str(row['fact_id']), (unit, row['target'], row['dependency_sha256'])))
        elif feature and fact['ready']:
            # A ready published claim proves that its entry annotation passed
            # independent review. Its unchanged subject may also have generated
            # name/number/parent facts before the annotation was repaired.
            key = (row['graph_blob'], row['context_blob'])
            if key not in entity_deps:
                # Entity checks depend on their parent closure, not claims or
                # geometry. Avoid fingerprinting unrelated visual graphs here.
                entities = {**k.empty_graph(), 'entities': list(graph['entities'].values())}
                entity_deps[key] = k.dependencies(entities, {**packet, 'targets': []})
            target = 'entity:' + claim['subjectId']
            binding = (unit, target, entity_deps[key][target])
            entries.setdefault(binding, []).append(context)
    for fact_id, binding in identities:
        cite = by_id[fact_id]['citation']
        original = cite.get('locator', {}).get('originalCitation', cite)
        matches = {}
        for context in entries.get(binding, []):
            feature = context['feature']
            image = context['anchors'].get(feature['anchorId'])
            anchor = context['anchors'].get(cite['locator'].get('anchorId'))
            if (not image or not anchor or not (image['pageId'] == cite['pageId'] == anchor['pageId'])
                    or anchor['sourceSha256'] != original['locator'].get('sourceSha256')):
                continue
            matches[json.dumps([feature['anchorId'], feature['geometry']], sort_keys=True)] = context
        # Multiple distinct annotations need an explicit source binding; never
        # guess which one identifies a subject or merge unrelated page regions.
        if len(matches) == 1:
            result[fact_id] = next(iter(matches.values()))
    return result


def focus_citation(citation, context):
    if not context or citation.get('locator', {}).get('evidenceKind') == 'visual':
        return citation
    locator = citation.get('locator', {})
    anchor = context['anchors'].get(locator.get('anchorId'))
    original = locator.get('originalCitation', citation)
    if not anchor or anchor['sourceSha256'] != original.get('locator', {}).get('sourceSha256'):
        return citation
    focused = {**locator}
    if anchor.get('text') and anchor['text'] != citation['sourceText']:
        focused['contextCitations'] = [*locator.get('contextCitations', []),
            {**citation, 'sourceText': anchor['text']}]
    feature = context['feature']
    image = context['anchors'].get(feature['anchorId']) if feature else None
    if image and image['pageId'] == citation['pageId'] == anchor['pageId']:
        focused.update(evidenceKind='visual', imageSha256=image['imageSha256'],
                       region=k.geometry_bounds(feature['geometry']))
    return {**citation, 'locator': focused}
