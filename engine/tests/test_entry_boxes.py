import unittest

from rockingest_engine import entry_boxes, knowledge as k


def words(layout):
    """A text layer from (line text, x, y, height, textHeight) rows, one span per word."""
    text, spans = '', []
    for line, x, y, height, size in layout:
        for word in line.split():
            start = len(text)
            text += word + ' '
            width = .008 * len(word)
            # Small glyphs sit off the baseline, as "-" and "**" do in real PDFs.
            offset, glyph = (.004, .0017) if word in ('-', '**', '*') else (0, height)
            spans.append({'start': start, 'end': start + len(word), 'rotation': 0, 'textHeight': size,
                          'box': {'x': x, 'y': y + offset, 'width': width, 'height': glyph}})
            x += width + .006
        text += '\n'
    return {'text': text, 'spans': spans}


LAYOUT = [
    ('Boulder A', .55, .040, .010, 16),
    ('1. Pinch - 6a **', .55, .070, .010, 16),
    ('Sit start and straight exit', .55, .085, .009, 14),
    ('2. ? - V *', .55, .110, .010, 16),
    ('Traverse left', .55, .125, .009, 14),
    ('Boulder B', .55, .260, .010, 16),
    ('1. Crimp - 6b *', .55, .290, .010, 16),
    ('EXPO!', .55, .305, .009, 14),
    ('Left column caption', .05, .080, .009, 14),
]


def fixture():
    layer = words(LAYOUT)
    page = {'geometry': {'imageSha256': 'img', 'layers': [layer], 'imageRegions': [
        {'x': .05, 'y': .02, 'width': .40, 'height': .40}]}, 'width': 840, 'height': 1191}
    packet = {'sourceKey': 'pdf:3', 'targets': ['t', 'i'], 'anchors': [
        {'id': 't', 'kind': 'text', 'pageId': 'p', 'text': layer['text']},
        {'id': 'i', 'kind': 'image', 'pageId': 'p', 'imageSha256': 'img'}]}
    graph = {'entities': [
        {'id': 'a', 'kind': 'boulder', 'name': '', 'label': 'A', 'parentId': None, 'existingKey': None, 'evidence': ['t']},
        {'id': 'b', 'kind': 'boulder', 'name': '', 'label': 'B', 'parentId': None, 'existingKey': None, 'evidence': ['t']},
        {'id': 'a1', 'kind': 'problem', 'name': 'Pinch', 'label': '1', 'parentId': 'a', 'existingKey': None, 'evidence': ['t']},
        {'id': 'b1', 'kind': 'problem', 'name': 'Crimp', 'label': '1', 'parentId': 'b', 'existingKey': None, 'evidence': ['t']}],
        'claims': [], 'features': [], 'coverage': []}
    return packet, graph, {'p': page}


def claim(identifier, subject, field, value):
    return {'id': identifier, 'subjectId': subject, 'field': field, 'sourceField': '', 'value': value,
            'targetId': None, 'evidence': ['t'], 'featureId': None, 'uncertain': False, 'note': '', 'alternatives': []}


def box(feature):
    (left, top), (right, bottom) = ((p['x'], p['y']) for p in feature['geometry']['points'])
    return left, top, right, bottom


class EntryBoxTests(unittest.TestCase):
    def test_lines_join_off_baseline_glyphs_and_keep_columns_apart(self):
        packet, graph, pages = fixture()
        lines = entry_boxes.text_lines(pages['p']['geometry']['layers'][0], 840, 1191)
        texts = {line['text'] for line in lines}
        self.assertIn('1. Pinch - 6a **', texts)
        self.assertIn('Left column caption', texts)
        self.assertNotIn('Sit start and straight exit Left column caption', texts)

    def test_entry_is_its_numbered_line_and_smaller_continuation(self):
        packet, graph, pages = fixture()
        lines = entry_boxes.text_lines(pages['p']['geometry']['layers'][0], 840, 1191)
        groups = [[line['text'] for line in members] for members in entry_boxes.entries(lines)]
        self.assertIn(['1. Pinch - 6a **', 'Sit start and straight exit'], groups)
        self.assertIn(['2. ? - V *', 'Traverse left'], groups)
        self.assertIn(['1. Crimp - 6b *', 'EXPO!'], groups)

    def test_repeated_label_is_located_under_its_own_parent_heading(self):
        packet, graph, pages = fixture()
        graph['claims'] = [claim('g', 'b1', 'grade', '6b'), claim('h', 'b1', 'hazard', 'EXPO!'),
                           claim('q', 'a1', 'quality', '**')]
        located, receipt = entry_boxes.apply(graph, packet, pages)
        self.assertEqual(receipt['created'], 2)
        features = {f['id']: f for f in located['features']}
        self.assertEqual([c['featureId'] for c in located['claims']], ['entry-b1', 'entry-b1', 'entry-a1'])
        left, top, right, bottom = box(features['entry-b1'])
        self.assertTrue(top < .290 < .305 + .009 < bottom and left < .55)
        self.assertGreater(box(features['entry-a1'])[3], .085 + .009)
        self.assertLess(box(features['entry-a1'])[3], .110)
        self.assertEqual(graph['features'], [], 'input graph is not modified')

    def test_rough_box_snaps_to_complete_entry_and_photo_boxes_stay(self):
        packet, graph, pages = fixture()
        graph['features'] = [
            {'id': 'rough', 'anchorId': 'i', 'kind': 'annotation', 'label': '1', 'subjectIds': ['a1'],
             'relatedFeatures': [], 'meaning': '', 'geometry': {'type': 'box', 'points': [
                 {'x': .56, 'y': .072}, {'x': .60, 'y': .079}]}},
            {'id': 'photo', 'anchorId': 'i', 'kind': 'annotation', 'label': 'A', 'subjectIds': ['a'],
             'relatedFeatures': [], 'meaning': '', 'geometry': {'type': 'box', 'points': [
                 {'x': .10, 'y': .10}, {'x': .20, 'y': .20}]}}]
        located, receipt = entry_boxes.apply(graph, packet, pages)
        self.assertEqual(receipt['snapped'], 1)
        left, top, right, bottom = box(located['features'][0])
        self.assertTrue(left < .55 and top < .070 and bottom > .085 + .009 and bottom < .110)
        self.assertEqual(located['features'][1], graph['features'][1])

    def test_ambiguous_or_web_sources_are_left_to_the_model(self):
        packet, graph, pages = fixture()
        graph['entities'][3]['parentId'] = None
        graph['claims'] = [claim('g', 'b1', 'grade', '6b')]
        located, receipt = entry_boxes.apply(graph, packet, pages)
        self.assertEqual(located['claims'][0]['featureId'], 'entry-b1', 'the name still identifies one entry')
        graph['entities'][3]['name'] = ''
        located, receipt = entry_boxes.apply(graph, packet, pages)
        self.assertIsNone(located['claims'][0]['featureId'])
        web = {**packet, 'sourceKey': 'image:abc'}
        self.assertEqual(entry_boxes.apply(graph, web, pages)[0], graph)

    def test_route_line_on_a_target_image_declares_that_definition(self):
        packet = {'definitionPolicy': k.DEFINITION_POLICY, 'targets': ['photo'], 'anchors': []}
        graph = {'entities': [{'id': 'p', 'kind': 'problem', 'name': '', 'label': '3', 'parentId': None,
                               'existingKey': None, 'evidence': ['row'], 'definitionEvidence': ['row']}],
                 'claims': [], 'coverage': [], 'features': [
                     {'id': 'line', 'anchorId': 'photo', 'kind': 'route_line', 'label': '3', 'subjectIds': ['p'],
                      'relatedFeatures': [], 'meaning': '', 'geometry': {'type': 'polyline', 'points': []}}]}
        bound = k.bind_coverage(graph, packet)
        self.assertEqual(bound['entities'][0]['definitionEvidence'], ['row', 'photo'])
        self.assertEqual(bound['entities'][0]['evidence'], ['row', 'photo'])
        context = {**packet, 'targets': []}
        self.assertEqual(k.bind_coverage(graph, context)['entities'][0]['definitionEvidence'], ['row'])

    def test_geometry_slips_are_canonicalized_without_moving_the_feature(self):
        four = {'type': 'box', 'points': [{'x': .58, 'y': .445}, {'x': .82, 'y': .445},
                                          {'x': .82, 'y': .475}, {'x': .58, 'y': .475}]}
        self.assertEqual(k.canonical_geometry(four)['points'], [{'x': .58, 'y': .445}, {'x': .82, 'y': .475}])
        pixels = {'type': 'polyline', 'points': [{'x': 84, 'y': 119.1}, {'x': 420, 'y': 595.5}]}
        scaled = k.canonical_geometry(pixels, (840, 1191))['points']
        for point, expected in zip(scaled, [(.1, .1), (.5, .5)]):
            self.assertAlmostEqual(point['x'], expected[0]); self.assertAlmostEqual(point['y'], expected[1])
        over = {'type': 'point', 'points': [{'x': 1.004, 'y': -.001}]}
        self.assertEqual(k.canonical_geometry(over)['points'], [{'x': 1.0, 'y': 0.0}])
        wild = {'type': 'point', 'points': [{'x': 7, 'y': 3}]}
        self.assertEqual(k.canonical_geometry(wild), {'type': 'point', 'points': [{'x': 7.0, 'y': 3.0}]})
        graph = {'entities': [], 'claims': [], 'coverage': [], 'features': [
            {'id': 'f', 'anchorId': 'i', 'kind': 'annotation', 'label': '', 'subjectIds': [], 'relatedFeatures': [],
             'meaning': '', 'geometry': four}]}
        bound = k.bind_coverage(graph, {'anchors': [{'id': 'i', 'kind': 'image', 'width': 840, 'height': 1191}], 'targets': ['i']})
        self.assertEqual(len(bound['features'][0]['geometry']['points']), 2)
        self.assertEqual(len(graph['features'][0]['geometry']['points']), 4)


if __name__ == '__main__':
    unittest.main()
