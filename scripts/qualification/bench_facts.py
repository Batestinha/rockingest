"""Facts a graph would publish, without a database: the shape gold_eval.score expects.

Mirrors the field mapping of interpretation_publish.publish for every record in
the graph, as if all checks were accepted. Subject keys and paths come from the
publisher's own projected_identities. Bench extractions are first-pass graphs,
so no acceptance or definition-evidence filtering applies (the same for every
model under comparison).
"""
import re

from rockingest_engine import knowledge as k, semantics
from rockingest_engine.interpretation_publish import projected_identities


def facts(row, graph, packet):
    """row needs id and version_id (the root's interpretation unit)."""
    index = k.index_graph(graph)
    projections = projected_identities(row, graph, packet)
    result = []

    def emit(ref, field, value):
        projection = projections.get(ref)
        if projection:
            result.append({'field': field, 'value': value, 'subject_key': projection['key'],
                           'path': projection['path']})

    for ref, item in index['entities'].items():
        if item['name']: emit(ref, 'name', item['name'])
        if item['label']: emit(ref, 'source_label', item['label'])
        if item['parentId'] and item['parentId'] in projections:
            emit(ref, 'subject_relation', {'relation': 'parent', 'targetKey': projections[item['parentId']]['key']})
    for item in graph['claims']:
        if item['subjectId'] not in index['entities']: continue
        value, field = item['value'], item['field']
        if field == 'climb_reference':
            # The publisher emits the relation and a climb_reference fact naming the linked subject.
            linked = projections.get(item['targetId'])
            if not linked: continue
            emit(item['subjectId'], 'subject_relation', {'relation': 'climb_reference', 'targetKey': linked['key']})
            target = next((e for e in graph['entities'] if e['id'] == item['targetId']), {})
            value = {'subjectKey': linked['key'], 'kind': target.get('kind'), 'name': target.get('name'),
                     **({'summary': value} if value else {})}
        elif field == 'location':
            value, field = item['spatial'], 'spatial_observation'
        elif field == 'discipline':
            value, field = {'disciplines': [item['value']]}, 'climbing_discipline'
        elif item['uncertain']:
            value = {'type': 'source_alternatives', 'value': value, 'alternatives': item['alternatives'],
                     'explanation': item['note']}
        if field == 'source_attribute':
            field = 'source_' + re.sub(r'[^\w]+', '_', semantics.identity(item['sourceField'])).strip('_')
        emit(item['subjectId'], field, value)
    for item in graph['features']:
        subjects = [s for s in item['subjectIds'] if s in index['entities']]
        if not subjects or item['kind'] == 'annotation': continue
        anchor = next((a for a in packet['anchors'] if a['id'] == item['anchorId']), {})
        field = {'route_line': 'topo_line', 'map_marker': 'map_position',
                 'topo_reference': 'topo_reference'}.get(item['kind'], 'topo_feature')
        emit(subjects[0], field, {'type': 'topo_feature', 'kind': item['kind'], 'label': item['label'],
                                  'meaning': item['meaning'], 'imageSha256': anchor.get('imageSha256'),
                                  'geometry': item['geometry']})
    return result
