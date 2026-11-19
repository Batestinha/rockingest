import unittest

from rockingest_engine import source_map_links as links


class MapLinkForms(unittest.TestCase):
    def kind(self, href, **expected):
        found = links.parse_link(href)
        self.assertIsNotNone(found, href)
        for key, value in expected.items():
            self.assertEqual(found[key], value, (href, key))
        self.assertEqual(found['href'], href)
        return found

    def test_a_my_map_link_names_its_map_in_every_form(self):
        for href in ('https://www.google.com/maps/d/edit?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345&usp=sharing',
                     'https://www.google.com/maps/d/viewer?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345',
                     'https://www.google.com/maps/d/u/0/viewer?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345&ll=40.1,-8.2&z=15',
                     'https://www.google.pt/maps/d/embed?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345'):
            self.kind(href, kind='my_map', mapId='1AbCdEfGhIjKlMnOpQrStUvWxYz012345')
        self.assertIsNone(links.parse_link('https://www.google.com/maps/d/viewer?mid=short'))

    def test_a_google_earth_view_is_a_view_centre_and_a_project_is_named_only(self):
        self.kind('https://earth.google.com/web/@40.12345678,-8.12345678,22.2a,279.5d,35y,96h,80t,0r/data=CgRCAggB',
                  kind='earth_view', point=[-8.12345678, 40.12345678])
        self.kind('https://earth.google.com/earth/d/1SomeProject_Id-123?usp=sharing', kind='earth_project',
                  projectId='1SomeProject_Id-123')
        self.kind('https://earth.google.com/web/search/40.1,-8.2/', kind='pin', point=[-8.2, 40.1])

    def test_a_place_link_carries_its_pin_not_its_camera(self):
        found = self.kind('https://www.google.com/maps/place/Some+Crag/@40.2,-8.3,17z/data=!3m1!4b1!4m6!3m5!1s0x0:0x1!8m2!3d40.2001!4d-8.3002',
                          kind='pin', semantics='place')
        self.assertEqual(found['point'], [-8.3002, 40.2001])
        self.kind("https://www.google.com/maps/place/40%C2%B012'00.0%22N+8%C2%B018'00.0%22W/@40.2,-8.3,17z",
                  kind='pin', point=[-8.3, 40.2])
        self.kind('https://www.google.com/maps/search/40.2001,+-8.3002', kind='pin', point=[-8.3002, 40.2001])
        self.kind('https://maps.google.com/?q=40.2001,-8.3002', kind='pin', point=[-8.3002, 40.2001])

    def test_a_camera_position_is_only_a_view(self):
        self.kind('https://www.google.com/maps/@40.2,-8.3,15z', kind='view', point=[-8.3, 40.2])

    def test_directions_keep_their_stops_in_order(self):
        found = self.kind('https://www.google.com/maps/dir/40.1,-8.1/40.2,-8.2/@40.15,-8.15,14z/data=!4m2!4m1!3e2',
                          kind='directions', travelMode='walking')
        self.assertEqual(found['waypoints'], [[-8.1, 40.1], [-8.2, 40.2]])
        found = self.kind('https://www.google.com/maps/dir/?api=1&origin=40.1,-8.1&waypoints=40.15,-8.15&destination=40.2,-8.2&travelmode=walking',
                          kind='directions', travelMode='walking')
        self.assertEqual(found['waypoints'], [[-8.1, 40.1], [-8.15, 40.15], [-8.2, 40.2]])

    def test_named_stops_take_the_coordinates_the_link_records_for_them(self):
        found = self.kind('https://www.google.com/maps/dir/Car+Park/The+Crag/@40.1,-8.1,15z/data=!4m14!4m13'
                          '!1m5!1m1!1s0x0:0x1!2m2!1d-8.1!2d40.1!1m5!1m1!1s0x0:0x2!2m2!1d-8.2!2d40.2!3e2', kind='directions')
        self.assertEqual(found['waypoints'], [[-8.1, 40.1], [-8.2, 40.2]])
        # One recorded point for two named stops says nothing about which is which.
        found = self.kind('https://www.google.com/maps/dir/Car+Park/The+Crag/data=!4m5!4m4!1m0!1m2!1d-8.2!2d40.2', kind='directions')
        self.assertEqual(found['waypoints'], [None, None])

    def test_short_links_are_never_resolved_here(self):
        self.kind('https://maps.app.goo.gl/AbCdEf123', kind='shortened', host='maps.app.goo.gl')
        self.kind('https://goo.gl/maps/xyz789', kind='shortened', host='goo.gl')
        self.assertIsNone(links.parse_link('https://goo.gl/abc'))

    def test_the_pinned_forms_still_come_from_the_source_coordinate_parser(self):
        self.kind('geo:40.2,-8.3', kind='pin', point=[-8.3, 40.2])
        self.kind('https://www.openstreetmap.org/?mlat=40.2&mlon=-8.3', kind='pin', point=[-8.3, 40.2])

    def test_track_files_and_ordinary_links(self):
        self.kind('https://example.org/files/walk-in.GPX', kind='track_file', format='gpx')
        self.kind('https://example.org/a/b/trail.kml?download=1', kind='track_file', format='kml')
        for href in ('https://example.org/', 'mailto:someone@example.org', '', 'https://www.google.com/search?q=crag',
                     'https://earth.google.com/web/@91.0,-8.0,1a', 'javascript:void(0)'):
            self.assertIsNone(links.parse_link(href), href)

    def test_relative_links_resolve_against_the_page(self):
        found = links.parse_link('/files/walk.gpx', 'https://guide.example.org/sectors/one')
        self.assertEqual(found['href'], 'https://guide.example.org/files/walk.gpx')


class PageLinks(unittest.TestCase):
    def test_a_button_link_keeps_the_text_of_its_inner_spans(self):
        html = ('<div><a href="https://www.google.com/maps/d/edit?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345">'
                '<span><span>Location</span></span></a>'
                '<a href="https://earth.google.com/web/@40.1,-8.1,1a"><span>Explore</span></a>'
                '<a href="https://example.org/other">Other</a></div>')
        found = links.links_in(html, 'https://guide.example.org/sectors/one')
        self.assertEqual([(l['kind'], l['text']) for l in found], [('my_map', 'Location'), ('earth_view', 'Explore')])

    def test_a_link_is_never_dropped_for_having_no_text(self):
        found = links.links_in('<a href="https://maps.app.goo.gl/AbC1"><img src="pin.png"></a>'
                               '<a aria-label="Parking" href="geo:40.1,-8.1"></a>', 'https://guide.example.org/')
        self.assertEqual([(l['kind'], l['text']) for l in found], [('shortened', ''), ('pin', 'Parking')])

    def test_base_elements_iframes_and_repeated_links(self):
        html = ('<base href="https://other.example.org/maps/"><a href="walk.gpx">Walk</a><a href="walk.gpx">Walk</a>'
                '<iframe src="https://www.google.com/maps/d/embed?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345"></iframe>')
        found = links.links_in(html, 'https://guide.example.org/page')
        self.assertEqual([(l['kind'], l['href']) for l in found], [
            ('track_file', 'https://other.example.org/maps/walk.gpx'),
            ('my_map', 'https://www.google.com/maps/d/embed?mid=1AbCdEfGhIjKlMnOpQrStUvWxYz012345')])

    def test_documents_a_page_links_by_their_own_address(self):
        html = ('<a href="/files/topo.PDF">Topo</a><a href="https://cdn.example.org/media/x~mv2.jpeg">Sector photo</a>'
                '<a href="https://cdn.example.org/media/y.webp#top">Map</a><a href="https://cdn.example.org/y.png?w=200">Proxy</a>'
                '<img src="https://cdn.example.org/embedded.jpg"><iframe src="https://guide.example.org/doc.pdf"></iframe>'
                '<a href="https://guide.example.org/page.html">Page</a>')
        found = links.links_in(html, 'https://guide.example.org/sectors/one')
        self.assertEqual([(l['kind'], l['format'], l['href'], l['text']) for l in found], [
            ('document', 'pdf', 'https://guide.example.org/files/topo.PDF', 'Topo'),
            ('document', 'jpg', 'https://cdn.example.org/media/x~mv2.jpeg', 'Sector photo'),
            ('document', 'webp', 'https://cdn.example.org/media/y.webp#top', 'Map')])

    def test_an_unclosed_anchor_still_counts(self):
        found = links.links_in('<p><a href="https://maps.google.com/?q=40.2,-8.3">Car park', 'https://guide.example.org/')
        self.assertEqual([(l['kind'], l['text']) for l in found], [('pin', 'Car park')])


class QrCodesAndShortLinks(unittest.TestCase):
    SHORT = 'https://maps.app.goo.gl/AbC123'

    def found(self, codes, bounded=False, complete=True):
        image = {'image': 'img-sha', 'pages': [{'pageId': 'asset-1', 'number': 7, 'containerPageId': 'page-1'}], 'codes': codes}
        return {'captured': [], 'original': None, 'pages': [], 'qrBounded': bounded,
                'qr': [{'policy': 'opencv-qr-bounded-v2', 'complete': True, 'opencv': '5.0.0', 'chunk': 0, 'images': [image]}]
                if complete else [{'policy': 'opencv-qr-bounded-v2', 'complete': False, 'error': 'opencv_unavailable: x'}],
                'qrPages': {'asset-1': {'id': 'asset-1', 'number': 7, 'url': None, 'title': ''},
                            'page-1': {'id': 'page-1', 'number': 3, 'url': 'https://guide.example.org/sector', 'title': 'Seal Bay'}}}

    def code(self, payload, decoded=True):
        return {'region': {'x': .1, 'y': .2, 'width': .1, 'height': .1}, 'polygon': [[.1, .2], [.2, .2], [.2, .3], [.1, .3]],
                'recipe': 'original', 'decoded': decoded, 'payload': payload, 'payloadSha256': 'sha' if payload else None,
                'issues': [] if decoded else ['undecodable_qr']}

    def test_a_code_is_a_link_of_the_page_that_shows_it_with_where_it_is_printed(self):
        receipt = links.links(self.found([self.code('geo:40.1,-8.2'), self.code('Thanks for climbing'),
                                          self.code(None, decoded=False)]), resolve=False)
        (page,) = receipt['pages']
        self.assertEqual((page['pageId'], page['title'], page['url'], page['containerPageId']),
                         ('asset-1', 'Seal Bay', 'https://guide.example.org/sector', 'page-1'))
        pin, words = page['links']
        # A printed map link is that link, read like any other; its QR details sit beside it.
        self.assertEqual((pin['kind'], pin['point'], pin['qr']['payload']), ('pin', [-8.2, 40.1], 'geo:40.1,-8.2'))
        self.assertEqual(pin['qr']['region'], {'x': .1, 'y': .2, 'width': .1, 'height': .1})
        # Other words are kind 'qr', which no position reader counts.
        self.assertEqual((words['kind'], words['href'], words['qr']['payload']), ('qr', None, 'Thanks for climbing'))
        # A shape that decodes to nothing is never a link: photographs hold such shapes.
        self.assertEqual(receipt['qr']['undecoded'], 1)
        self.assertEqual(receipt['qr']['detections'][0]['pageId'], 'asset-1')
        self.assertEqual({k: receipt['qr'][k] for k in ('complete', 'images', 'codes', 'chunks')},
                         {'complete': True, 'images': 1, 'codes': 2, 'chunks': 1})
        self.assertNotIn('resolution', receipt)

    def test_an_image_whose_shapes_decode_to_nothing_adds_no_page(self):
        receipt = links.links(self.found([self.code(None, decoded=False)]), resolve=False)
        self.assertEqual((receipt['pages'], receipt['qr']['undecoded'], receipt['linkCount']), ([], 1, 0))

    def test_images_left_unread_make_the_qr_reading_incomplete(self):
        self.assertFalse(links.links(self.found([], bounded=True), resolve=False)['qr']['complete'])
        incomplete = links.links(self.found([], complete=False), resolve=False)['qr']
        self.assertEqual((incomplete['complete'], incomplete['issues']), (False, ['opencv_unavailable: x']))

    def test_a_short_link_printed_or_linked_is_resolved_once_into_the_map_link_it_leads_to(self):
        calls = []

        def resolve_all(short):
            calls.append(sorted({link['href'] for link in short}))
            return {self.SHORT: {'policy': 'map-link-resolution-v1', 'final': 'https://maps.google.com/?q=40.1,-8.2',
                                 'link': {'kind': 'pin', 'point': [-8.2, 40.1], 'semantics': 'explicit_pin', 'href': 'https://maps.google.com/?q=40.1,-8.2'},
                                 'failure': None, 'redirects': [{'url': self.SHORT, 'status': 302}], 'evidenceSha256': 'e' * 64},
                    'https://maps.app.goo.gl/Gone': {'policy': 'map-link-resolution-v1', 'final': None, 'link': None,
                                                     'failure': {'code': 'no_map_redirect', 'retryable': False}, 'redirects': [], 'evidenceSha256': 'f' * 64}}
        found = self.found([self.code(self.SHORT)])
        receipt = links.links(found, resolve_all=resolve_all)
        (page,) = receipt['pages']
        (resolved,) = page['links']
        self.assertEqual((resolved['kind'], resolved['point'], resolved['shortened']['href']), ('pin', [-8.2, 40.1], self.SHORT))
        self.assertEqual((resolved['shortened']['evidenceSha256'], resolved['qr']['payload']), ('e' * 64, self.SHORT))
        self.assertEqual({k: receipt['resolution'][k] for k in ('links', 'resolved')}, {'links': 2, 'resolved': 1})
        self.assertEqual(calls, [[self.SHORT]])
        # A linked short link resolves in place; one whose redirect leads nowhere stays a short link saying why.
        pages = [{'pageId': 'p', 'number': 1, 'url': 'u', 'title': 't', 'links': [
            {'kind': 'shortened', 'host': 'maps.app.goo.gl', 'href': self.SHORT, 'text': 'Parking'},
            {'kind': 'shortened', 'host': 'maps.app.goo.gl', 'href': 'https://maps.app.goo.gl/Gone', 'text': 'Crag'}]}]
        links.resolve_short_links(pages, resolve_all)
        parking, crag = pages[0]['links']
        self.assertEqual((parking['kind'], parking['text'], parking['href']), ('pin', 'Parking', 'https://maps.google.com/?q=40.1,-8.2'))
        self.assertEqual((crag['kind'], crag['resolution']['failure']['code']), ('shortened', 'no_map_redirect'))


if __name__ == '__main__':
    unittest.main()
