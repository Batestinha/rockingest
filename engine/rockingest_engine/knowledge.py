"""Versioned source interpretations and dependency-bound checks.

These are candidate records, never canonical Catalog data or human approvals.
Identifiers survive changes to values, wording, parents and presentation pages.
"""
from __future__ import annotations

import copy
import math
import re
from collections import defaultdict

import jsonschema

from .db import digest, stable_id
from .semantics import obj, STRING, KINDS, FIELDS, normalize, placeholder, placeholder_grade
from . import spatial, climbing_information
from .climbing_core import valid_container_parent

RECIPE = 'source-understanding-v3'
DEPENDENCY_POLICY = 'direct-feature-support-v2'
DEPENDENCY_POLICIES = ('direct-feature-support-v1', DEPENDENCY_POLICY)
DEFINITION_POLICY = 'subject-definition-evidence-v2'
DEFINITION_POLICIES = ('subject-definition-evidence-v1', DEFINITION_POLICY)
REFERENCE_POLICY = 'entity-reference-spatial-grade-and-source-whereabouts-v6'
COVERAGE_SET_POLICY = 'coverage-record-set-v1'
STRINGS = {'type': 'array', 'items': STRING}
POINT = obj({'x': {'type': 'number'}, 'y': {'type': 'number'}})
GEOMETRY = obj({'type': {'type': 'string', 'enum': ['point','box','polyline','polygon']},
                'points': {'type': 'array', 'items': POINT}})
ENTITY = obj({'id': STRING, 'kind': {'type': 'string', 'enum': KINDS}, 'name': STRING,
              'label': {'type': 'string', 'description': 'The printed local identifier alone, such as 3, 2.1 or S; empty when none is printed. Keep the name in name. Do not concatenate table headings, the identifier and the name.'},
              'parentId': {'type': ['string','null']},
              'existingKey': {'type': ['string','null']}, 'evidence': STRINGS})
# Retained graphs may predate this distinction. New native responses must make
# it explicit; missing scope is a repair finding, never an inferred definition.
ENTITY['properties']['definitionEvidence'] = STRINGS
ENTITY['properties']['existingSourceSubjectId'] = {'type': ['string', 'null']}
ALTERNATIVE = obj({'value': {'type': ['string','null']}, 'evidence': STRINGS})
CLAIM = obj({'id': STRING, 'subjectId': STRING, 'field': {'type': 'string', 'enum': [*FIELDS,'climb_reference']},
             'sourceField': STRING, 'value': {'type': ['string','null']},
             'targetId': {'type': ['string','null'], 'description': 'The id of a related entity declared in entities, required for climb_reference. Use null for an ordinary attribute without a related entity. Evidence anchor IDs belong in evidence, never here.'}, 'evidence': STRINGS,
             'featureId': {'type': ['string','null']},
             'uncertain': {'type': 'boolean'}, 'note': STRING,
             'alternatives': {'type': 'array', 'items': ALTERNATIVE}})
# FIELDS gained discipline for roped sources (c6c7693). Claude Code rejects a
# --json-schema whose enum repeats a value before making any call, so every
# graph and patch request failed on the Anthropic subscription (11-11..11-12).
CLAIM['properties']['field']['enum'] += [field for field in ('location', 'discipline')
                                         if field not in CLAIM['properties']['field']['enum']]
CLAIM['properties']['spatial'] = spatial.NULLABLE_RAW_SCHEMA
CLAIM['properties']['existingObservationId'] = {'type': ['string', 'null']}
FEATURE = obj({'id': STRING, 'anchorId': STRING,
               'kind': {'type': 'string','enum': ['route_line','map_marker','access_path','boundary','symbol','legend','annotation','topo_reference','rock_photo']},
               'label': STRING, 'geometry': GEOMETRY, 'subjectIds': STRINGS,
               'relatedFeatures': STRINGS, 'meaning': STRING})
COVERAGE = obj({'anchorId': STRING, 'claimIds': STRINGS, 'featureIds': STRINGS,
                'classification': {'type': 'string', 'enum': ['represented','non_factual','source_ambiguous']},
                'reason': STRING})
COLLECTIONS = ('entities','claims','features','coverage')
LITERAL_FIELDS = {'grade','latitude','longitude','height','elevation','bolts','opened_at','quality'}
GRAPH_SCHEMA = obj({key: {'type': 'array','items': schema} for key,schema in
                    zip(COLLECTIONS, (ENTITY,CLAIM,FEATURE,COVERAGE))})
PATCH_SCHEMA = obj({'baseRevision': STRING,
    **{'upsert'+key.title(): {'type':'array','items': schema} for key,schema in
       zip(COLLECTIONS,(ENTITY,CLAIM,FEATURE,COVERAGE))},
    **{'remove'+key.title(): STRINGS for key in COLLECTIONS}})
GRAPH_OUTPUT_SCHEMA = copy.deepcopy(GRAPH_SCHEMA)
GRAPH_OUTPUT_SCHEMA['properties']['entities']['items']['required'].append('definitionEvidence')
GRAPH_OUTPUT_SCHEMA['properties']['entities']['items']['required'].append('existingSourceSubjectId')
GRAPH_OUTPUT_SCHEMA['properties']['claims']['items']['required'] += ['spatial', 'existingObservationId']
PATCH_OUTPUT_SCHEMA = copy.deepcopy(PATCH_SCHEMA)
PATCH_OUTPUT_SCHEMA['properties']['upsertEntities']['items']['required'].append('definitionEvidence')
PATCH_OUTPUT_SCHEMA['properties']['upsertEntities']['items']['required'].append('existingSourceSubjectId')
PATCH_OUTPUT_SCHEMA['properties']['upsertClaims']['items']['required'] += ['spatial', 'existingObservationId']
FINDING = obj({'target': STRING, 'property': {'type':'string','enum':['name','kind','parentId','value','evidence','geometry','subjectIds','classification','relationships','record']},
               'code': {'type':'string','enum':['identity','containment','unsupported_value','missing_information','source_conflict','wrong_relationship','geometry','coverage','other']}, 'evidence': STRINGS,
               'reason': STRING, 'resolution': STRING})
CHECK = obj({'target': STRING, 'status': {'type':'string','enum':['accepted','rejected']}, 'reason': STRING})
REVIEW_SCHEMA = obj({'checks': {'type':'array','items': CHECK},
                     'findings': {'type':'array','items': FINDING},
                     'dispositions': {'type':'array','items': obj({'id':STRING,
                         'status':{'type':'string','enum':['resolved','not_applicable','unresolved']},'reason':STRING})}})


def empty_graph():
    return {key: [] for key in COLLECTIONS}


def definition_evidence(entity, bundle):
    """Native-declared descriptions, distinct from mentions and summary links."""
    return entity.get('definitionEvidence', [] if bundle.get('definitionPolicy') in DEFINITION_POLICIES else entity['evidence'])


def supports_definition(entity, refs, bundle):
    if 'definitionEvidence' not in entity and bundle.get('definitionPolicy') not in DEFINITION_POLICIES:
        return True  # Preserve the exact interpretation of retained legacy graphs.
    if bundle.get('definitionPolicy') == DEFINITION_POLICY:
        targets=set(bundle['targets'])
        # A claim cites its precise paragraph, not necessarily the heading
        # identifying its subject. Area information can describe an area named
        # in context. A referenced climb still needs a description in this
        # target unit before its attributes can become standalone facts.
        return bool(set(refs)&targets) and (entity['kind'] not in ('problem','route','pitch')
            or bool(targets&set(definition_evidence(entity,bundle))))
    return bool(set(refs)&set(definition_evidence(entity,bundle)))


def item_key(collection, item):
    return item['anchorId'] if collection == 'coverage' else item['id']


def index_graph(graph):
    return {key: {item_key(key,item):item for item in graph.get(key,[])} for key in COLLECTIONS}


def unnamed_pitch_features(entity, graph, bundle):
    """A drawn pitch can have an identity without an invented printed name.

    Its parent route and a source-located line identify the candidate. Whether
    the line actually delimits a pitch is still an independent semantic check.
    Arbitrary strokes, text-only nameless records and unnamed routes do not
    satisfy this structural exception.
    """
    if entity['kind']!='pitch' or entity['name'].strip() or entity['label'].strip():
        return []
    parent=next((item for item in graph['entities'] if item['id']==entity['parentId']),None)
    if not parent or parent['kind']!='route':return []
    anchors={a['id'] for a in bundle['anchors'] if a['kind']=='image'}
    supported=anchors&set(bundle['targets'])&set(definition_evidence(entity,bundle))
    return [f for f in graph['features'] if f['kind']=='route_line'
            and entity['id'] in f['subjectIds'] and f['anchorId'] in supported]


def anonymous_identity_features(entity,graph,bundle):
    pitches=unnamed_pitch_features(entity,graph,bundle)
    if pitches:return pitches
    if entity['kind'] in ('problem','route') and not (entity['name'].strip() or entity['label'].strip()):
        images={a['id'] for a in bundle['anchors'] if a['kind']=='image'}
        supported=images&set(bundle['targets'])&set(definition_evidence(entity,bundle))
        return [f for f in graph['features'] if f['kind']=='route_line'
                and entity['id'] in f['subjectIds'] and f['anchorId'] in supported]
    if entity['kind'] not in ('boulder','cliff') or entity['name'].strip() or entity['label'].strip():return []
    images={a['id'] for a in bundle['anchors'] if a['kind']=='image'}
    supported=images&set(bundle['targets'])&set(definition_evidence(entity,bundle))
    return [f for f in graph['features'] if f['kind'] in ('annotation','map_marker','rock_photo')
            and f['geometry']['type'] in ('box','polygon') and entity['id'] in f['subjectIds']
            and f['anchorId'] in supported]


def anonymous_identity_claims(entity, graph, bundle):
    """A defining text entry can identify an unnamed rock or climb by whereabouts.

    This is structural eligibility only. Publication also requires independent
    checks for the entity, its location claim, source coverage and dependencies.
    A copied ancestor name or context-only mention cannot supply this support.
    """
    if entity['kind'] not in ('boulder', 'cliff', 'problem', 'route', 'pitch') or entity['name'].strip() or entity['label'].strip():
        return []
    if entity['kind'] == 'pitch' and not any(e['id'] == entity['parentId'] and e['kind'] == 'route' for e in graph['entities']):
        return []
    text = {a['id'] for a in bundle['anchors'] if a['kind'] == 'text'}
    defining = text & set(bundle['targets']) & set(definition_evidence(entity, bundle)) & set(entity['evidence'])
    return [c for c in graph['claims'] if c['subjectId'] == entity['id'] and c['field'] == 'location_description'
            and isinstance(c['value'], str) and c['value'].strip() and not placeholder(c['value'])
            and defining & set(c['evidence'])]


def identity_targets(findings):
    """The entities whose identity binding a repair was asked about: only these may change or clear their existingKey."""
    return {f['target'].split(':', 1)[1] for f in findings or ()
            if str(f.get('target', '')).startswith('entity:')
            and (f.get('property') == 'existingKey' or 'identity' in str(f.get('code', '')))}


def dropped_keys(base, graph, findings=()):
    """Entities whose existing key the base revision carried and this graph no longer does, though no finding asked about
    their identity (identity_targets). A removed entity is not counted: removal is its own operation."""
    asked = identity_targets(findings)
    now = {item['id']: item.get('existingKey') for item in graph.get('entities', [])}
    return sorted(item['id'] for item in base.get('entities', [])
                  if item.get('existingKey') and item['id'] in now and not now[item['id']] and item['id'] not in asked)


def apply_patch(graph, patch, revision, findings=()):
    """Apply a repair patch. An upserted entity keeps the base revision's existing identity unless a finding of the repair
    asks about that identity (sidecar-e7, 2026-11-22: Penoita b1ccd3a3's containment repair re-emitted p9/p10/p11 to
    re-parent their boulders and dropped their bound keys eec1bb5e / 2eff9258 / 39700960, with no identity finding)."""
    jsonschema.validate(patch, PATCH_SCHEMA)
    if patch['baseRevision'] != revision:
        raise ValueError('interpretation_patch_stale_revision')
    asked = identity_targets(findings)
    base_keys = {item['id']: item.get('existingKey') for item in graph.get('entities', []) if item.get('existingKey')}
    patch = copy.deepcopy(patch)
    for item in patch.get('upsertEntities', []):
        if not item.get('existingKey') and item['id'] in base_keys and item['id'] not in asked:
            item['existingKey'] = base_keys[item['id']]
    result = copy.deepcopy(graph)
    for collection in COLLECTIONS:
        current = {item_key(collection,item):item for item in result[collection]}
        if len(current) != len(result[collection]):
            raise ValueError('interpretation_duplicate_base_identifier')
        updates = patch['upsert'+collection.title()]
        ids = [item_key(collection,item) for item in updates]
        removed = patch['remove'+collection.title()]
        if len(set(ids)) != len(ids) or len(set(removed)) != len(removed) or set(ids)&set(removed):
            raise ValueError('interpretation_patch_conflicting_operations')
        if set(removed)-set(current):
            raise ValueError('interpretation_patch_unknown_identifier')
        for key in removed:
            del current[key]
        for item in updates:
            current[item_key(collection,item)] = copy.deepcopy(item)
        result[collection] = list(current.values())
    return result


def finding(target, property, code, reason, evidence=(), resolution='Correct the cited claim or relationship.'):
    return {'target':target,'property':property,'code':code,'reason':reason,
            'evidence':list(evidence),'resolution':resolution}


def finding_id(unit_id, issue):
    return stable_id(unit_id, 'finding', issue['target'], issue['property'], issue['code'])


def pitch_grade_cells(claim, subject, anchors):
    """Locate explicit multipitch catalogue sequences, without inventing pitches.

    Captured catalogue rows retain their column headings. A comma/semicolon
    sequence under Grade and Type=Multipitch is not a printed overall grade;
    its exact source value remains available as a source attribute. Slash-only
    free/aid alternatives and single grades do not meet this narrow rule.
    """
    if claim['field'] != 'grade' or not subject or subject['kind'] != 'route':
        return []
    found = []
    for ref in claim['evidence']:
        anchor = anchors.get(ref, {})
        text = anchor.get('text', '')
        if anchor.get('kind') != 'text' or not text.startswith('#:'):
            continue
        cells = dict(part.split(': ', 1) for part in text.split(' | ') if ': ' in part)
        if cells.get('Type', '').strip().casefold() != 'multipitch':
            continue
        grade = cells.get('Grade', '')
        if any(len(parts := grade.split(separator)) > 1 and all(p.strip() for p in parts)
               for separator in (',', ';')):
            found.append(ref)
    return found


def compound_grade_value(claim, subject):
    """A list of grade readings is not one unqualified climb grade.

    Images need not have a Type column, and captured Type labels can contradict
    their own grade cells. Keep that source material for an agent to interpret;
    punctuation alone does not establish pitches, alternatives or starting
    positions. Decimal notation and slash-only free/aid grades remain eligible.
    """
    value = claim.get('value')
    if (claim['field'] != 'grade' or not subject
            or subject['kind'] not in ('problem', 'route', 'pitch')
            or not isinstance(value, str)):
        return False
    if re.fullmatch(r'(?:\d+,\d+|5,1[0-5][a-d]?[+-]?)', value.strip(), re.I):
        return False
    parts = [part.strip() for part in re.split('[,;]', value) if part.strip()]
    grade = r'(?:[1-9][a-c]?[+-]?|[ivx]+[+-]?|[ac]\d[+-]?)(?=$|[\s/?(.])'
    return sum(bool(re.match(grade, part, re.I)) for part in parts) >= 2


def compound_grade_cells(claim, subject, anchors):
    """Selecting one item cannot hide a compound cell cited as its support."""
    found = []
    for ref in claim['evidence']:
        anchor = anchors.get(ref, {})
        text = anchor.get('text', '')
        if anchor.get('kind') != 'text' or not text.startswith('#:'):
            continue
        cells = dict(part.split(': ', 1) for part in text.split(' | ') if ': ' in part)
        if compound_grade_value({**claim, 'value':cells.get('Grade')}, subject):
            found.append(ref)
    return found


def geometry_bounds(geometry):
    points = geometry['points']
    counts = {'point':(1,1),'box':(2,2),'polyline':(2,500),'polygon':(3,500)}
    minimum, maximum = counts[geometry['type']]
    if not minimum <= len(points) <= maximum or any(
            not isinstance(p[k], (int,float)) or isinstance(p[k], bool) or not math.isfinite(p[k])
            or not 0 <= p[k] <= 1 for p in points for k in ('x','y')):
        raise ValueError('invalid_geometry')
    left, right = min(p['x'] for p in points), max(p['x'] for p in points)
    top, bottom = min(p['y'] for p in points), max(p['y'] for p in points)
    # A visible padded highlight, without changing the source feature itself.
    pad = .004
    left, top, right, bottom = max(0,left-pad), max(0,top-pad), min(1,right+pad), min(1,bottom+pad)
    return dict(x=left,y=top,width=right-left,height=bottom-top)


CONTEXT_CONTAINER_KINDS=('region','area','sector')


def validate(graph, bundle):
    """Return all independent defects; one invalid claim cannot erase siblings."""
    try:
        jsonschema.validate(graph, GRAPH_SCHEMA)
    except jsonschema.ValidationError as error:
        return [finding('graph', '/'.join(map(str,error.absolute_path)), 'schema', error.message)]
    issues = []
    index = index_graph(graph)
    anchors = {a['id']:a for a in bundle['anchors']}
    targets = set(bundle['targets'])
    primary_images={ref for ref in targets if anchors.get(ref,{}).get('kind')=='image'}
    existing = {e['key']:e for e in bundle.get('identities',[])}
    for collection in COLLECTIONS:
        seen = set()
        for item in graph[collection]:
            identifier = item_key(collection,item)
            if not identifier or identifier in seen:
                issues.append(finding(collection+':'+identifier,'id','duplicate_identifier','Every declaration needs one stable, unique identifier.'))
            seen.add(identifier)

    def evidence(owner, refs):
        if not refs or set(refs)-set(anchors):
            issues.append(finding(owner,'evidence','unknown_evidence','Cite supplied evidence identifiers.',refs))
            return ''
        return ' '.join(anchors[ref].get('text','') for ref in refs)

    reused_keys = set()
    for entity in graph['entities']:
        key = 'entity:'+entity['id']
        source = evidence(key,entity['evidence'])
        if bundle.get('definitionPolicy') in DEFINITION_POLICIES and 'definitionEvidence' not in entity:
            issues.append(finding(key,'evidence','missing_definition_scope',
                'Identify definitionEvidence explicitly. Mentions and overview links do not define a climb.',entity['evidence']))
        if set(definition_evidence(entity,bundle))-set(entity['evidence']):
            issues.append(finding(key,'evidence','unbound_definition',
                'Definition evidence must be among this subject\'s cited identity evidence.',entity.get('definitionEvidence',[])))
        if (not (entity['name'].strip() or entity['label'].strip())
                and not anonymous_identity_features(entity,graph,bundle)
                and not anonymous_identity_claims(entity,graph,bundle)) or entity['name'] and placeholder(entity['name']):
            issues.append(finding(key,'name','invalid_identity',
                'Use a source name or printed identifier, not a placeholder. An actually unnamed physical boulder or cliff '
                'needs a defining image region or a source-supported textual whereabouts claim. An unnamed climb needs '
                'a defining source line or textual whereabouts; a pitch also retains its route.',entity['evidence']))
        if entity['parentId'] is not None and entity['parentId'] not in index['entities']:
            issues.append(finding(key,'parentId','unknown_parent','Include the referenced physical parent.',entity['evidence']))
        visited, current = {entity['id']}, entity['parentId']
        while current in index['entities']:
            if current in visited:
                issues.append(finding(key,'parentId','containment_cycle','Physical containment must be acyclic.',entity['evidence'])); break
            visited.add(current); current = index['entities'][current]['parentId']
        parent = index['entities'].get(entity['parentId'])
        # The owner's compatibility registry still reads historical direct
        # sector/area parents. A newly interpreted source must use the physical
        # rock relationship required by climb delivery. Unknown context may
        # remain absent; a known container cannot stand in for the missing rock.
        # Either kind of rock may hold either kind of climb (RockSuite v2): a
        # route can be on a boulder and a problem on a cliff.
        physical_parents={'problem':('boulder','cliff'),'route':('boulder','cliff'),'pitch':('route',),
                          'boulder':('sector',),'cliff':('sector',)}.get(entity['kind'])
        if parent and (not valid_container_parent(entity['kind'],parent['kind'])
                       or (entity['kind'] in ('area','sector','boulder','place') and parent['kind'] in ('problem','route','pitch'))
                       or physical_parents is not None and parent['kind'] not in physical_parents):
            issues.append(finding(key,'parentId','invalid_containment','Regions are top-level; areas belong only to regions; sectors belong only to areas. Boulders and cliffs belong to sectors; '
                'a problem or route belongs to the boulder or cliff it is on, and a pitch to its route. A wall holding routes is a cliff, not an area, place or boulder. '
                'Preserve missing source context without inventing a parent.',entity['evidence']))
        if entity['existingKey'] is not None and entity['existingKey'] not in existing:
            issues.append(finding(key,'existingKey','unknown_existing_identity','Reuse only supplied existing source identities.',entity['evidence']))
        if entity.get('existingSourceSubjectId') and entity['existingSourceSubjectId'] not in {
                i['sourceSubjectId'] for i in bundle.get('sourceIdentities', [])}:
            issues.append(finding(key,'record','unknown_source_identity',
                'Reuse only a supplied, cited source identity; do not invent continuity across source versions.',entity['evidence']))
        if entity['existingKey']:
            if entity['existingKey'] in reused_keys:
                issues.append(finding(key,'existingKey','duplicate_existing_identity',
                    'Declare a physical subject once and reference its stable identifier.',entity['evidence']))
            reused_keys.add(entity['existingKey'])
        # A source identity is stable; its previously inferred kind/parent is
        # fallible. The independent semantic review must judge corrections.
        # Freezing old attributes here made a correct repair impossible.
        # A container the reading names from its context, reusing the version's supplied identity of that name (the area
        # "Farol Sul" a Cabo da Roca page sits in, 2026-11-22), is that identity: its name is the identity's own, cited
        # where that identity was read, not a new claim the page must print. Only the container kinds, only the
        # identity's exact name (normalised), and only a supplied identity.
        supplied=existing.get(entity['existingKey']) if entity['existingKey'] else None
        named_by_identity=(entity['kind'] in CONTEXT_CONTAINER_KINDS and supplied is not None and supplied.get('kind')==entity['kind']
                           and normalize(supplied.get('name') or '').casefold()==normalize(entity['name']).casefold())
        if source and not named_by_identity and all(anchors.get(ref,{}).get('kind')=='text' for ref in entity['evidence']):
            for name in ('name','label'):
                if entity[name] and normalize(entity[name]).casefold() not in normalize(source).casefold():
                    reason='The source citation does not contain this identity.'
                    if entity['kind'] in CONTEXT_CONTAINER_KINDS and name=='name':
                        reason+=(' A container this page only sits in reuses the supplied identity of that name (existingKey); '
                                 'when none is supplied, remove the container and keep its records on the parent the source supports.')
                    if name=='label':
                        reason+=' Use only the printed local identifier in label; keep the name separate and omit table headings.'
                    issues.append(finding(key,name,'identity_not_in_evidence',reason,entity['evidence']))
    for claim in graph['claims']:
        key = 'claim:'+claim['id']
        source = evidence(key,claim['evidence'])
        feature=index['features'].get(claim['featureId'])
        # A read-only photo can establish which subject a text value refers to.
        # It does not turn that value into an image extraction or authorize a
        # feature on a context image. Actual primary-image values still need
        # their feature; context pictures cannot bypass literal text checks.
        visual=bool(set(claim['evidence'])&primary_images or
                    feature and feature['anchorId'] in primary_images)
        text_source=' '.join(anchors[ref].get('text','') for ref in claim['evidence']
                             if anchors.get(ref,{}).get('kind')=='text')
        if claim['field'] in ('latitude','longitude'):
            issues.append(finding(key,'value','unpaired_geographic_coordinate',
                'Represent the complete cited coordinate pair as field=location with spatial role, reference system, axis order and explicit unknowns. Never inherit a sector point into a boulder.',claim['evidence']))
        if claim.get('existingObservationId') and claim['existingObservationId'] not in {
                i['observationId'] for i in bundle.get('sourceObservations', [])}:
            issues.append(finding(key,'record','unknown_source_observation',
                'Reuse only an observation supplied in the source history.',claim['evidence']))
        previous=next((i for i in bundle.get('sourceObservations',[]) if i['observationId']==claim.get('existingObservationId')),None)
        outgoing={'location':'spatial_observation','discipline':'climbing_discipline'}.get(claim['field'],claim['field'])
        if claim['field']=='source_attribute':
            import re
            from .semantics import identity
            outgoing='source_'+re.sub(r'[^\w]+','_',identity(claim['sourceField'])).strip('_')
        owner=next((i for i in graph['entities'] if i['id']==claim['subjectId']),{})
        if previous and (previous['field']!=outgoing or previous['sourceSubjectId']!=owner.get('existingSourceSubjectId')):
            issues.append(finding(key,'record','source_observation_continuity_mismatch',
                'An observation retains its subject and semantic field. Use the matching cited prior source identity or leave existingObservationId null.',claim['evidence']))
        if claim['field']=='location':
            if claim.get('spatial') is None:
                issues.append(finding(key,'value','missing_location_source',
                    'Retain the source coordinate text, reference system, role and explicit unknowns in spatial.',claim['evidence']))
            else:
                missing=spatial.literal_issues(claim['spatial'],text_source,visual=visual)
                if claim['spatial']['basis']=='map_link':
                    url=claim['spatial'].get('coordinateText')
                    captured={link[field] for ref in claim['evidence']
                        for link in anchors.get(ref,{}).get('sourceLinks',[])
                        for field in ('url','sourceHref') if link.get(field)}
                    if not url:
                        issues.append(finding(key,'value','missing_map_link',
                            'For spatial basis=map_link, retain the exact source URL in coordinateText, '
                            'even when it supplies no geographic coordinates.',claim['evidence']))
                    elif url in captured:
                        missing=[field for field in missing if field!='coordinateText']
                if claim['spatial']['basis']=='source_geometry':
                    # A marker of a map the cited original links to is its own literal geometry.
                    from .original_signals import marker_shapes
                    shape=(''.join((claim['spatial'].get('geometryText') or '').split()),
                           claim['spatial'].get('sourceCrs'))
                    if shape in {(''.join(g.split()),c) for g,c in marker_shapes(anchors,claim['evidence'])}:
                        missing=[field for field in missing if field not in ('geometryText','sourceCrs')]
                if missing:
                    issues.append(finding(key,'value','unsupported_location_metadata',
                        'Copy these source values literally from cited evidence, or use null: '+', '.join(missing),claim['evidence']))
        elif claim.get('spatial') is not None:
            issues.append(finding(key,'value','location_on_wrong_field',
                'Use field=location for geographic source observations; spatial is null on other facts.',claim['evidence']))
        if claim['field']=='discipline' and claim['value'] not in ('bouldering','sport','trad','multipitch','ice','mixed'):
            issues.append(finding(key,'value','unsupported_discipline',
                'Use one source-supported discipline: bouldering, sport, trad, multipitch, ice or mixed.',claim['evidence']))
        subject = index['entities'].get(claim['subjectId'])
        if subject is None:
            issues.append(finding(key,'subjectId','unknown_subject','Include the subject declaration.',claim['evidence']))
        elif not supports_definition(subject,set(claim['evidence'])&targets,bundle):
            issues.append(finding(key,'evidence','attribute_from_reference',
                'This claim lacks a declared defining target anchor for its subject. This does not establish '
                'that the source is an overview reference.',claim['evidence'],
                resolution='Inspect the actual target region. If it defines the climb through its own numbered '
                'topo line, detailed image, catalogue row or description, cite that target in the subject\'s '
                'definitionEvidence and evidence, retaining its supported attributes. A definition in read-only '
                'context does not replace the target\'s own definition. Only when the target is actually a '
                'summary or mention should its complete entry, including grade and qualifiers, become the '
                'area\'s climb_reference. Do not relabel a genuine topo grade as a reference to bypass validation.'))
        if not set(claim['evidence'])&targets:
            issues.append(finding(key,'evidence','context_only_attribute','Read-only context does not add extraction targets.',claim['evidence']))
        if claim['field']=='grade' and subject and subject['kind'] not in ('problem','route','pitch'):
            issues.append(finding(key,'field','grade_on_container','A climb grade belongs to a climb.',claim['evidence']))
        information_field = outgoing.removeprefix('source_') if claim['field']=='source_attribute' else claim['field']
        if subject and not climbing_information.applies(subject['kind'], information_field):
            issues.append(finding(key,'field','information_on_wrong_subject',
                'This field does not apply to this subject in the shared climbing model. '
                'Retain the source statement on the actual subject it describes; never inherit collective information onto every climb.',claim['evidence']))
        if claim['field'] in climbing_information.REFERENCE_FIELDS and claim['targetId'] is not None:
            related = index['entities'].get(claim['targetId'])
            if (claim['uncertain'] or not subject or not related or subject['kind'] != 'problem'
                    or related['kind'] != 'problem' or related['id'] == subject['id']
                    or not subject['parentId'] or related['parentId'] != subject['parentId']):
                issues.append(finding(key,'targetId','unsupported_problem_reference',
                    'Only an unambiguous, distinct problem on the same boulder may be linked. '
                    'Keep an unresolved or uncertain reference as narrative with targetId null.',claim['evidence']))
        if claim['field']=='grade' and claim['value'] and placeholder_grade(claim['value']):
            issues.append(finding(key,'value','placeholder_grade','Preserve an unreadable grade as uncertainty, not a grade.',claim['evidence']))
        if pitch_cells := pitch_grade_cells(claim, subject, anchors):
            issues.append(finding(key,'field','pitch_grade_sequence_on_route',
                'The cited multipitch catalogue Grade cell contains a sequence, not a single overall route grade.',
                pitch_cells, resolution='Preserve the complete literal cell as source_attribute with its original '
                'Grade heading and multipitch context. Do not choose its first or hardest grade, turn the sequence '
                'into overall-grade alternatives, or invent unnamed pitches. Individual pitch grades require '
                'independently supported pitch identities and boundaries.'))
        elif compound_grade_value(claim, subject) or compound_grade_cells(claim, subject, anchors):
            issues.append(finding(key,'value','compound_grade_requires_scope',
                'Several grade readings were stored as one unqualified climb grade.', claim['evidence'],
                resolution='Inspect the original source, including images and any conflicting Type label. '
                'Preserve the complete literal reading as source_attribute under its original grade heading. '
                'Do not select a first or hardest grade, infer pitches from punctuation, or erase qualifiers. '
                'Add individual grades, explicit alternatives or conditions only when their distinct '
                'source meaning is supported; a bare comma/semicolon list is not one overall grade.'))
        if (claim['targetId'] is not None or claim['field']=='climb_reference') and claim['targetId'] not in index['entities']:
            issues.append(finding(key,'targetId','unknown_reference',
                'targetId must name a declared related entity, not an evidence anchor. Use null for an ordinary '
                'attribute without a related entity; climb_reference requires its declared climb target.',claim['evidence']))
        if claim['featureId'] is not None and claim['featureId'] not in index['features']:
            issues.append(finding(key,'featureId','unknown_feature','Bind visual attributes to their source feature.',claim['evidence']))
        elif claim['featureId'] and index['features'][claim['featureId']]['kind']=='topo_reference':
            issues.append(finding(key,'featureId','unlocated_visual_attribute',
                'A retained topo reference does not locate a specific attribute. Cite its actual printed text or marking.',claim['evidence']))
        if visual and claim['featureId'] is None:
            issues.append(finding(key,'featureId','unlocated_visual_attribute','Identify the source feature supporting this image attribute.',claim['evidence']))
        if subject and subject['kind'] in ('problem','route','pitch') and bundle.get('sourceKey','').startswith('pdf:'):
            text_pages={anchors[ref]['pageId'] for ref in claim['evidence'] if ref in anchors and anchors[ref]['kind']=='text'}
            image_pages={a['pageId'] for a in anchors.values() if a['kind']=='image' and a['id'] in targets}
            feature=index['features'].get(claim['featureId'])
            if text_pages&image_pages and not (feature and feature['kind']=='annotation'
                    and claim['subjectId'] in feature['subjectIds']
                    and anchors.get(feature['anchorId'],{}).get('pageId') in text_pages):
                issues.append(finding(key,'featureId','unlocated_printed_attribute',
                    'This PDF text anchor spans multiple source entries. Link the claim to an annotation '
                    'enclosing its own printed entry on the same page. Reuse that entry annotation for its '
                    'attributes; a route line or a whole-page text anchor does not locate the printed value.',claim['evidence']))
        if claim['field']=='source_attribute' and not claim['sourceField'].strip():
            issues.append(finding(key,'sourceField','missing_heading','Retain the original source attribute heading.',claim['evidence']))
        if claim['value'] is None and not claim['uncertain'] and claim['field']!='climb_reference':
            issues.append(finding(key,'value','missing_value','A missing reading requires explicit source uncertainty.',claim['evidence']))
        if claim['alternatives'] and (not claim['uncertain'] or claim['value'] is not None):
            issues.append(finding(key,'alternatives','invented_preference','Preserve source alternatives without choosing a definitive value.',claim['evidence']))
        for alternative in claim['alternatives']:
            quoted=evidence(key,alternative['evidence'])
            if claim['field'] in LITERAL_FIELDS and alternative['value'] and all(anchors.get(ref,{}).get('kind')=='text' for ref in alternative['evidence']) and normalize(alternative['value']).casefold() not in normalize(quoted).casefold():
                issues.append(finding(key,'alternatives','unsupported_alternative','Each alternative must occur in its own source evidence.',alternative['evidence']))
        if source and claim['value'] and claim['field'] in LITERAL_FIELDS and not visual and normalize(claim['value']).casefold() not in normalize(text_source).casefold():
            issues.append(finding(key,'value','value_not_in_evidence','Preserve the exact supported value and its qualifications.',claim['evidence']))
    for feature in graph['features']:
        key = 'feature:'+feature['id']
        anchor = anchors.get(feature['anchorId'])
        if not anchor or anchor['kind']!='image' or feature['anchorId'] not in targets:
            issues.append(finding(key,'anchorId','invalid_image_anchor','A feature belongs to a target original image.',[feature['anchorId']]))
        try:
            geometry_bounds(feature['geometry'])
        except (ValueError,KeyError,TypeError):
            issues.append(finding(key,'geometry','invalid_geometry','Use normalized original-image coordinates.',[feature['anchorId']]))
        if set(feature['subjectIds'])-set(index['entities']):
            issues.append(finding(key,'subjectIds','unknown_subject','Include the linked source subjects.',[feature['anchorId']]))
        if set(feature['relatedFeatures'])-set(index['features']):
            issues.append(finding(key,'relatedFeatures','unknown_feature','Include the related line, symbol or legend.',[feature['anchorId']]))
        if feature['kind'] in ('topo_reference','rock_photo') and (feature['geometry']['type']!='box'
                or not feature['subjectIds'] or not feature['meaning'].strip()):
            issues.append(finding(key,'record','invalid_topo_reference',
                'Retain the diagram as a source-image box, link its supported physical subject, and state what the image represents. Rock photographs and diagrams are distinct.',
                [feature['anchorId']]))
    for coverage in graph['coverage']:
        key = 'coverage:'+coverage['anchorId']
        if coverage['anchorId'] not in targets:
            issues.append(finding(key,'classification','invalid_coverage',
                'This anchor is not an extraction target. Context anchors cannot have coverage records.',
                resolution='Remove this coverage entry. Use only the exact source.targets IDs; retain their supported records and source-based explanations.'))
        elif not coverage['reason'].strip():
            issues.append(finding(key,'classification','invalid_coverage','Account for a target anchor with a concrete source-based reason.'))
        if set(coverage['claimIds'])-set(index['claims']) or set(coverage['featureIds'])-set(index['features']):
            issues.append(finding(key,'references','invalid_coverage_reference','Reference only retained claims and features.'))
        elif any(coverage['anchorId'] not in index['claims'][c]['evidence'] for c in coverage['claimIds']) or any(
                coverage['anchorId'] != index['features'][f]['anchorId'] for f in coverage['featureIds']):
            issues.append(finding(key,'references','unrelated_coverage_reference','Coverage must reference records actually supported by this anchor.'))
        if coverage['classification']=='represented' and not (coverage['claimIds'] or coverage['featureIds'] or any(
                coverage['anchorId'] in e['evidence'] for e in graph['entities'])):
            issues.append(finding(key,'classification','empty_coverage','Represented evidence must identify its interpreted records.'))
        if coverage['classification']=='source_ambiguous' and not any(
                c['uncertain'] and coverage['anchorId'] in c['evidence'] for c in graph['claims']):
            issues.append(finding(key,'classification','unrepresented_source_ambiguity',
                'Expose the unreadable/conflicting reading as an explicit uncertain claim for human review.',[coverage['anchorId']]))
    for missing in sorted(targets-set(index['coverage'])):
        issues.append(finding('coverage:'+missing,'classification','missing_coverage','Account for this source evidence.',[missing]))
    from .local_number_identities import issues as local_number_issues
    issues.extend(local_number_issues(graph,bundle))
    return issues


def salvage(value):
    """Retain every schema-valid record; keep rejected bytes in the attempt log.

    Semantic defects remain in the graph for targeted repair. This function
    does not interpret, approve, fill defaults, or manufacture source content.
    """
    result=empty_graph()
    if not isinstance(value,dict): return result
    for collection,schema in zip(COLLECTIONS,(ENTITY,CLAIM,FEATURE,COVERAGE)):
        items=value.get(collection)
        if not isinstance(items,list): continue
        seen=set()
        for item in items:
            try: jsonschema.validate(item,schema)
            except jsonschema.ValidationError: continue
            key=item_key(collection,item)
            if key in seen: continue
            result[collection].append(item);seen.add(key)
    return result


def off_target(graph, bundle):
    """An unrelated context extraction is not a useful draft of the targets.

    Do not prune or reinterpret individual records. Retain the response for
    recovery, but avoid admitting hundreds of unrelated repair obligations.
    Partial target work and explicit non-factual target coverage remain valid.
    """
    targets=set(bundle.get('targets',[]))
    return bool(targets) and not any(
        set(item.get('evidence',[])) & targets or item.get('anchorId') in targets
        for collection in ('entities','claims','features','coverage')
        for item in graph.get(collection,[]))


def canonical_geometry(geometry, size=None):
    """Mechanical geometry fixes that never change what a feature marks.

    A box is its two extreme corners (models often send four); pixel
    coordinates on a known image become normalized; rounding overshoot just
    outside the frame is clamped. Anything else is left for validation.
    """
    try:
        points=[{'x':float(p['x']),'y':float(p['y'])} for p in geometry['points']]
    except (KeyError,TypeError,ValueError):
        return geometry
    if not points or not all(math.isfinite(v) for p in points for v in p.values()):
        return geometry
    width,height=size or (None,None)
    if width and height and any(p['x']>1.02 or p['y']>1.02 for p in points) and \
            all(-1<=p['x']<=width+1 and -1<=p['y']<=height+1 for p in points):
        points=[{'x':p['x']/width,'y':p['y']/height} for p in points]
    if all(-.02<=v<=1.02 for p in points for v in p.values()):
        points=[{'x':min(1.0,max(0.0,p['x'])),'y':min(1.0,max(0.0,p['y']))} for p in points]
    if geometry.get('type')=='box' and len(points)>2:
        xs,ys=[p['x'] for p in points],[p['y'] for p in points]
        points=[{'x':min(xs),'y':min(ys)},{'x':max(xs),'y':max(ys)}]
    return {**geometry,'points':points}


def bind_coverage(graph, bundle=None):
    """Compile evidence edges from the agent's explicit evidence citations.

This is an index, not a second interpretation. Never infer a new claim, source
anchor, feature or classification. Keeping a redundant handwritten edge list
in sync must not require another paid semantic repair.
"""
    result=copy.deepcopy(graph)
    sizes={a['id']:(a.get('originalWidth',a.get('width')),a.get('originalHeight',a.get('height')))
           for a in (bundle or {}).get('anchors',[]) if a.get('kind')=='image'}
    for feature in result['features']:
        if isinstance(feature.get('geometry'),dict):
            feature['geometry']=canonical_geometry(feature['geometry'],sizes.get(feature.get('anchorId')))
    if (bundle or {}).get('definitionPolicy') == DEFINITION_POLICY:
        # A numbered climb with its own drawn line on a target image is defined
        # there (POLICY). Declaring that image is bookkeeping, not a judgement.
        targets=set(bundle['targets'])
        for feature in result['features']:
            if feature['kind']=='route_line' and feature['anchorId'] in targets:
                for entity in result['entities']:
                    if entity['id'] in feature['subjectIds'] and entity['kind'] in ('problem','route','pitch') \
                            and 'definitionEvidence' in entity and feature['anchorId'] not in entity['definitionEvidence']:
                        entity['definitionEvidence']=[*entity['definitionEvidence'],feature['anchorId']]
        for entity in result['entities']:
            # A declared definition is also an identity citation. Preserve the
            # native declaration; do not invent scope or discard unknown IDs,
            # which must still fail the evidence validator.
            entity['evidence']=list(dict.fromkeys([*entity['evidence'],*entity.get('definitionEvidence',[])]))
    for entry in result['coverage']:
        anchor=entry['anchorId']
        entry['claimIds']=[c['id'] for c in result['claims'] if anchor in c['evidence']]
        entry['featureIds']=[f['id'] for f in result['features'] if anchor==f['anchorId']]
    return result


def salvage_json(text, collections=COLLECTIONS):
    """Recover complete array members from a truncated JSON graph response."""
    import json
    import re
    decoder=json.JSONDecoder()
    try: return json.loads(text)
    except ValueError: pass
    result={}
    for key in collections:
        match=re.search(r'"'+key+r'"\s*:\s*\[',text)
        if not match: continue
        items=[];position=match.end()
        while position < len(text):
            while position<len(text) and text[position] in ' \r\n\t,': position+=1
            try: item,end=decoder.raw_decode(text,position)
            except ValueError: break
            items.append(item);position=end
        result[key]=items
    return result


def salvage_review(value):
    """Keep complete verifier records; absent checks remain unverified."""
    result={key:[] for key in REVIEW_SCHEMA['properties']}
    if not isinstance(value,dict): return result
    for key,items in result.items():
        schema=REVIEW_SCHEMA['properties'][key]['items']
        for item in value.get(key,[]) if isinstance(value.get(key),list) else []:
            try: jsonschema.validate(item,schema)
            except jsonschema.ValidationError: continue
            items.append(item)
    return result


def identity_support(item):
    """Keep established fingerprints for unchanged subjects and geometry.

    Precise identity locators enrich the relationship review through the
    identity-context fingerprint, not every attribute or line already checked.
    """
    if 'citation' not in item:return item
    return {**item,'citation':{key:value for key,value in item['citation'].items()
            if key not in ('anchorId','sourceBlock','sourcePart')}}


def feature_requirements(item, index):
    """A photo/map is a shared resource; its child associations verify separately.

    Lines still depend on their climb and photograph. The reverse photograph
    -> every neighbouring line/climb edge made one rejected neighbour withhold
    every independently checked association on the same image.
    """
    subjects=item['subjectIds']; related=item['relatedFeatures']
    if item['kind'] in ('rock_photo','map_figure'):
        subjects=[s for s in subjects if index['entities'].get(s,{}).get('kind') not in ('problem','route','pitch')]
        child_kinds=('route_line','map_marker')
        related=[f for f in related if index['features'].get(f,{}).get('kind') not in child_kinds]
    return subjects,related


def dependencies(graph, bundle):
    from .claim_meanings import dependencies as field_dependencies
    from .feature_context import legend_dependencies
    from .geometry_review import dependencies as geometry_dependencies
    return geometry_dependencies(legend_dependencies(field_dependencies(source_dependencies(graph,bundle),graph,bundle),graph,bundle),graph,bundle)


def source_dependencies(graph, bundle):
    """A check depends on the source and transitive physical/feature relations."""
    if bundle.get('dependencyPolicy') in DEPENDENCY_POLICIES:
        return identity_dependencies(support_dependencies(graph,bundle),bundle,graph)
    index = index_graph(graph)
    from .image_variants import semantic_anchor
    anchors = {a['id']:semantic_anchor(a) for a in bundle['anchors']}
    identities = {e['key']:identity_support(e) for e in bundle.get('identities',[])}
    nodes = {prefix+':'+key: item for prefix,collection in
             (('entity','entities'),('claim','claims'),('feature','features'),('coverage','coverage'))
             for key,item in index[collection].items()}
    for anchor in bundle['targets']:
        nodes.setdefault('coverage:'+anchor,{'anchorId':anchor,'classification':'unaccounted','claimIds':[],'featureIds':[]})
    links = defaultdict(set)
    for key,item in nodes.items():
        kind = key.split(':',1)[0]
        if kind=='entity' and item['parentId']:
            links[key].add('entity:'+item['parentId'])
        elif kind=='claim':
            links[key].add('entity:'+item['subjectId'])
            if item['targetId']: links[key].add('entity:'+item['targetId'])
            if item['featureId']: links[key].add('feature:'+item['featureId'])
        elif kind=='feature':
            links[key].update('entity:'+s for s in item['subjectIds'])
            links[key].update('feature:'+f for f in item['relatedFeatures'])
        elif kind=='coverage':
            links[key].update('claim:'+c for c in item['claimIds'])
            links[key].update('feature:'+f for f in item['featureIds'])
            links[key].update('entity:'+e['id'] for e in graph['entities'] if item['anchorId'] in e['evidence'])
            # Completeness depends on everything attributed to this evidence,
            # including records omitted from the model's coverage list.
            links[key].update('claim:'+c['id'] for c in graph['claims'] if item['anchorId'] in c['evidence'])
            links[key].update('feature:'+f['id'] for f in graph['features'] if item['anchorId']==f['anchorId'])
    result = {}
    for target in nodes:
        seen, pending = set(), [target]
        while pending:
            current = pending.pop()
            if current in seen: continue
            seen.add(current); pending.extend(links[current]-seen)
        selected = {key:nodes.get(key) for key in sorted(seen)}
        refs = set()
        for item in selected.values():
            if item:
                refs.update(item.get('evidence',[]))
                if item.get('anchorId'): refs.add(item['anchorId'])
                for alternative in item.get('alternatives',[]): refs.update(alternative['evidence'])
        result[target] = digest({'recipe':RECIPE,'records':selected,
            **({'definitionPolicy':bundle['definitionPolicy']} if 'definitionPolicy' in bundle else {}),
            'evidence':{key:anchors.get(key) for key in sorted(refs)},
            'existing':{item['existingKey']:identities.get(item['existingKey']) for item in selected.values()
                        if item and item.get('existingKey')}})
    return identity_dependencies(result,bundle,graph)


def identity_dependencies(dependencies,bundle,graph=None):
    """New identity context needs relationship review, not fresh geometry work."""
    from . import identity_checks
    if bundle.get('identityContextPolicy')==identity_checks.POLICY and graph is not None:
        return identity_checks.dependencies(graph,bundle,dependencies)
    if bundle.get('identityContextPolicy')!='current-source-identities-v1':return dependencies
    return {target:digest({'identityContextPolicy':bundle['identityContextPolicy'],
                'identityContextSha256':bundle['identityContextSha256'],'dependency':value})
            if target.startswith(('entity:','coverage:')) else value
            for target,value in dependencies.items()}


def support_dependencies(graph,bundle):
    """Fingerprint what each semantic check actually reads.

    A line's relation to a neighbouring marking needs that marking's geometry,
    identity and meaning, not every other relationship reachable from it. The
    neighbour's own check verifies its relationships. Publication still requires
    the whole connected set of checks to be accepted, so a rejected neighbour
    withholds dependent facts without repeating unchanged semantic checks.

    Coverage retains the complete graph closure. Legacy packets keep their
    previous fingerprints; paid receipts and exact approval payloads stay valid.
    """
    from .image_variants import semantic_anchor
    index=index_graph(graph);anchors={a['id']:semantic_anchor(a) for a in bundle['anchors']}
    identities={e['key']:identity_support(e) for e in bundle.get('identities',[])}
    # Only the target keys were used from the legacy dependency traversal.
    # Hashing every legacy transitive closure first (then discarding every
    # value) stalls large guidebook readings under their source lock. Enumerate
    # the identical keys directly; every current fingerprint below is unchanged.
    complete_dependencies=dict.fromkeys(prefix+':'+key for prefix,collection in
        (('entity','entities'),('claim','claims'),('feature','features'),('coverage','coverage'))
        for key in index[collection])
    for anchor in bundle['targets']:complete_dependencies.setdefault('coverage:'+anchor,None)
    result={}
    for target in complete_dependencies:
        kind,_,ref=target.partition(':')
        if kind=='coverage':
            result[target]=coverage_set(graph,bundle,ref,anchors)
            continue
        selected={}
        from .support_scope import POLICY as SUPPORT_POLICY,LEGACY_POLICY,defining_subject
        support_policy=bundle.get('independentSupportPolicy')
        independent=support_policy in (LEGACY_POLICY,SUPPORT_POLICY) and kind in ('claim','feature')

        def entity(identifier):
            key='entity:'+identifier
            if key in selected:return
            item=index['entities'].get(identifier)
            selected[key]=(defining_subject(item,bundle)
                           if item and independent and support_policy==SUPPORT_POLICY else item)
            if item and item['parentId']:entity(item['parentId'])

        def feature(identifier,*,own=False):
            key=('feature:' if own else 'feature-support:')+identifier
            if key in selected:return
            item=index['features'].get(identifier)
            selected[key]=item if own or item is None else {k:v for k,v in item.items() if k!='relatedFeatures'}
            if item:
                for subject in item['subjectIds']:entity(subject)
                if own:
                    for related in item['relatedFeatures']:feature(related)

        if kind=='entity':entity(ref)
        elif kind=='feature':feature(ref,own=True)
        else:
            item=index['claims'][ref];selected[target]=item
            entity(item['subjectId'])
            if item['targetId']:entity(item['targetId'])
            if item['featureId']:feature(item['featureId'])
        refs=set()
        for item in selected.values():
            if item:
                refs.update(item.get('evidence',[]))
                if item.get('anchorId'):refs.add(item['anchorId'])
                for alternative in item.get('alternatives',[]):refs.update(alternative['evidence'])
        # New hyperlink destinations require identity/location/completeness
        # review. They do not change already checked printed grades, prose or
        # pixel geometry. Publication still waits for the dependent identity
        # and complete-coverage checks, including the new link evidence.
        link_sensitive = kind=='entity' or (kind=='claim' and
            index['claims'][ref]['field'] in ('location','source_attribute','climb_reference'))
        evidence = {key:anchors.get(key) for key in sorted(refs)}
        if not link_sensitive:
            evidence = {key:({field:value for field,value in anchor.items() if field!='sourceLinks'}
                             if anchor else anchor) for key,anchor in evidence.items()}
        # A retained packet keeps its original fingerprint policy. New graph
        # contents still invalidate their own checks, including rock photos.
        result[target]=digest({'recipe':RECIPE,'policy':bundle['dependencyPolicy'],'records':selected,
            **({'definitionPolicy':bundle['definitionPolicy']} if 'definitionPolicy' in bundle else {}),
            'evidence':evidence,
            'existing':{} if independent else {
                item['existingKey']:identities.get(item['existingKey']) for item in selected.values()
                if item and item.get('existingKey')}})
    return result


def coverage_set(graph, bundle, anchor_id, anchors):
    """Completeness of one anchor depends on WHICH records it supports, not their values.

    Correcting a grade or a line leaves the set of represented records, and so
    the anchor's completeness, unchanged; that record's own check covers the
    value. Adding, removing or re-linking a record changes the set and renews
    this check. The anchor's evidence and its coverage entry are included.
    """
    entry=next((c for c in graph['coverage'] if c['anchorId']==anchor_id),None)
    return digest({'recipe':RECIPE,'policy':COVERAGE_SET_POLICY,'anchor':anchors.get(anchor_id),
        'coverage':entry and {key:entry[key] for key in ('classification','reason')},
        'entities':sorted((e['id'],e['kind'],e['parentId']) for e in graph['entities'] if anchor_id in e['evidence']),
        'claims':sorted((c['id'],c['subjectId'],c['field'],c['sourceField']) for c in graph['claims'] if anchor_id in c['evidence']),
        'features':sorted((f['id'],f['kind'],tuple(f['subjectIds'])) for f in graph['features'] if f['anchorId']==anchor_id)})


def progress(previous_checks, current_checks, previous_findings, current_findings):
    """Word changes and candidate hash changes are not semantic progress."""
    accepted_before = {k for k,v in previous_checks.items() if v=='accepted'}
    accepted_after = {k for k,v in current_checks.items() if v=='accepted'}
    resolved = set(previous_findings)-set(current_findings)
    regressed = accepted_before-accepted_after
    return {'resolved':len(resolved),'newlyVerified':len(accepted_after-accepted_before),
            'regressions':len(regressed),
            'advanced':bool(resolved or accepted_after-accepted_before) and not regressed}
