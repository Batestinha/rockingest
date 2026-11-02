"""Display locations from the exact native revision that published a fact.

These are presentation hints, never changes to a fact's approval payload. A later
candidate revision must not move the evidence of an already published fact.
"""
import json

from . import blobs, knowledge as k

# Features that locate their subject on an image; references and legends do not.
OWN_FEATURE_KINDS = ('annotation', 'map_marker', 'route_line', 'access_path', 'boundary')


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
    own_features = {}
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
            own_features[str(row['fact_id'])] = (anchors, [f for f in graph['features'].values()
                if row['target'].removeprefix('entity:') in f['subjectIds'] and f['kind'] in OWN_FEATURE_KINDS],
                unit, row['graph_blob'], row['context_blob'])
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
    # The own-feature fallback below uses only boxes that passed independent
    # review in their current form (accepted check, unchanged dependency).
    accepted = {(str(r['interpretation_id']), r['target'], r['dependency_sha256']) for r in db.execute(
        '''SELECT interpretation_id,target,dependency_sha256 FROM interpretation_checks
        WHERE status='accepted' AND target LIKE 'feature:%%' AND interpretation_id=ANY(%s::uuid[])''',
        (list({v[2] for v in own_features.values()}),)).fetchall()} if own_features else set()
    feature_deps = {}

    def verified(feature, unit, graph_blob, context_blob):
        key = (graph_blob, context_blob)
        if key not in feature_deps:
            graph = graphs[graph_blob]
            feature_deps[key] = k.dependencies({name: list(graph[name].values()) for name in k.COLLECTIONS},
                                               packets[context_blob])
        target = 'feature:' + feature['id']
        return (unit, target, feature_deps[key].get(target)) in accepted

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
        elif not matches:
            # Without a claim-bound entry, the subject's single own feature on
            # the cited image still locates it (2026-10-24: 285 Baía identity
            # facts had a region-less visual citation and showed no highlight).
            # A printed label or repeated name otherwise lights up every textual
            # occurrence on the page; its subject's own box is unambiguous.
            if fact_id not in own_features:
                continue
            anchors, features, unit, graph_blob, context_blob = own_features[fact_id]
            cited = anchors.get(cite.get('locator', {}).get('anchorId'))
            if not cited or cited.get('sourceSha256') != original.get('locator', {}).get('sourceSha256'):
                continue
            own = [f for f in features if (anchors.get(f['anchorId']) or {}).get('kind') == 'image'
                   and anchors[f['anchorId']]['pageId'] == cite['pageId'] == cited['pageId']
                   and (cited.get('kind') != 'image' or f['anchorId'] == cited['id'])]
            own = [f for f in own if verified(f, unit, graph_blob, context_blob)]
            # Several features: a single map marker, else the single box around
            # the subject's printed entry, locates it; never choose among lines.
            markers = [f for f in own if f['kind'] == 'map_marker']
            entries_only = [f for f in own if f['kind'] == 'annotation']
            choice = own if len(own) == 1 else markers if len(markers) == 1 else entries_only if len(entries_only) == 1 else []
            if choice:
                result[fact_id] = {'anchors': anchors, 'feature': choice[0]}
            elif (by_id[fact_id]['field'] in ('subject_relation', 'parent') and len(entries_only) > 1
                  and len({f['anchorId'] for f in entries_only}) == 1):
                # A subject printed in several entries on one image (a boulder
                # heading repeated per photo): show all of its own boxes rather
                # than the whole page, which also covers other subjects.
                result[fact_id] = {'anchors': anchors, 'feature': entries_only[0], 'features': entries_only}
    return result


def focus_citation(citation, context):
    locator = citation.get('locator', {})
    if not context:
        return citation
    if locator.get('evidenceKind') == 'visual':
        # A verified region stays. A region-less visual identity takes only its
        # own feature on the same cited image; nothing else is substituted.
        feature = context.get('feature')
        image = context['anchors'].get(feature['anchorId']) if feature else None
        if (locator.get('region') or not image or image['id'] != locator.get('anchorId')
                or image.get('imageSha256') != locator.get('imageSha256') or image['pageId'] != citation['pageId']):
            return citation
        regions = [k.geometry_bounds(f['geometry']) for f in context.get('features', [])]
        return {**citation, 'locator': {**locator, 'region': k.geometry_bounds(feature['geometry']),
                                        **({'regions': regions} if len(regions) > 1 else {})}}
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
    if image and image['pageId'] == citation['pageId'] == anchor['pageId'] and image.get('imageSha256'):
        focused.update(evidenceKind='visual', printedQuote=True, imageSha256=image['imageSha256'],
                       region=k.geometry_bounds(feature['geometry']))
        if len(context.get('features', [])) > 1:
            focused['regions'] = [k.geometry_bounds(f['geometry']) for f in context['features']]
    return {**citation, 'locator': focused}
