import json
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx

from rockingest_engine import source_map_resolution as resolution

PUBLIC = lambda host, port: ['93.184.216.34']  # noqa: E731


def run(handler, href='https://maps.app.goo.gl/source', resolver=PUBLIC):
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False)
    try:
        return resolution.resolve(href, client=client, resolver=resolver, sleeper=lambda seconds: None)
    finally:
        client.close()


class ShortLinks(unittest.TestCase):
    # Ported from the retired web-capture QR tests (qr-map-capture-v1), on the engine's resolver.
    def test_the_redirect_is_the_evidence_and_the_map_address_is_never_requested(self):
        requests = []

        def handler(request):
            requests.append(request)
            self.assertNotIn('cookie', request.headers)
            self.assertNotIn('authorization', request.headers)
            return httpx.Response(302, headers={'Location': 'https://maps.google.com/?q=38.5,-9.25', 'Set-Cookie': 'session=secret'})
        outcome = run(handler)
        self.assertIsNone(outcome['failure'])
        self.assertEqual((outcome['link']['kind'], outcome['link']['point']), ('pin', [-9.25, 38.5]))
        self.assertIn(outcome['final'], ('https://maps.google.com/?q=38.5,-9.25', 'https://maps.google.com/?q=38.5%2C-9.25'))
        self.assertEqual([r['status'] for r in outcome['responses']], [302])
        self.assertEqual(len(requests), 1, 'no consent or app page beyond the map address is fetched')
        self.assertNotIn('secret', json.dumps(outcome))

    def test_a_camera_centre_is_a_view_not_a_destination(self):
        outcome = run(lambda request: httpx.Response(302, headers={'Location': 'https://maps.google.com/?center=38.5,-9.25'}))
        self.assertIsNone(outcome['failure'])
        self.assertEqual(outcome['link']['kind'], 'view')

    def test_a_short_link_through_another_short_link_reaches_its_map(self):
        def handler(request):
            if request.url.host == 'goo.gl':
                return httpx.Response(301, headers={'Location': 'https://maps.app.goo.gl/next'})
            return httpx.Response(302, headers={'Location': 'https://www.google.com/maps/place/X/@40,-8,17z/data=!3d40.1!4d-8.2'})
        outcome = run(handler, href='https://goo.gl/maps/first')
        self.assertEqual(outcome['link']['point'], [-8.2, 40.1])
        self.assertEqual([r['url'] for r in outcome['responses']], ['https://goo.gl/maps/first', 'https://maps.app.goo.gl/next'])

    def test_private_redirect_and_arbitrary_host_fail_before_the_destination_request(self):
        for destination in ('http://127.0.0.1/secret', 'https://maps.google.com/?q=38,-9', 'https://attacker.test/'):
            seen = []
            outcome = run(lambda request: (seen.append(str(request.url)) or httpx.Response(302, headers={'Location': destination})),
                          resolver=lambda host, port: ['10.0.0.2'] if host == 'maps.google.com' else ['93.184.216.34'])
            self.assertEqual(outcome['failure'], {'code': 'unsafe_destination', 'retryable': False}, destination)
            self.assertEqual(len(seen), 1)
            self.assertIsNone(outcome['link'])

    def test_oversize_loops_and_pages_that_are_not_redirects_are_bounded(self):
        oversized = run(lambda request: httpx.Response(200, headers={'Content-Length': str(9 * 1024 * 1024)}))
        self.assertEqual(oversized['failure']['code'], 'response_too_large')
        loop = run(lambda request: httpx.Response(302, headers={'Location': 'https://maps.app.goo.gl/again'}))
        self.assertEqual(loop['failure']['code'], 'bounded_fetch_failed')
        self.assertEqual(len(loop['responses']), resolution.MOST_REDIRECTS + 1)
        page = run(lambda request: httpx.Response(200, headers={'Content-Type': 'text/html'}, content=b'<script>x()</script>'))
        self.assertEqual(page['failure']['code'], 'no_map_redirect')

    def test_an_arbitrary_url_never_authorizes_a_request(self):
        for href in ('https://example.test/', 'https://maps.google.com/?q=38,-9', 'https://goo.gl/abc'):
            with self.assertRaisesRegex(ValueError, 'recognized short map links'):
                run(lambda request: self.fail('Network request must not occur'), href=href)


class Sealing(unittest.TestCase):
    def test_each_distinct_link_is_resolved_once_and_its_chain_sealed(self):
        from rockingest_engine import blobs
        calls = []

        def one(href):
            calls.append(href)
            if href.endswith('bad'):
                raise ValueError('map link resolution only accepts recognized short map links')
            return {'policy': resolution.POLICY, 'requested': href, 'final': 'https://maps.google.com/?q=1,2',
                    'link': {'kind': 'pin', 'point': [2.0, 1.0], 'semantics': 'explicit_pin', 'href': 'https://maps.google.com/?q=1,2'},
                    'responses': [{'url': href, 'status': 302, 'headers': {'location': 'https://maps.google.com/?q=1,2'}}], 'failure': None}
        links = [{'href': 'https://maps.app.goo.gl/a'}, {'href': 'https://maps.app.goo.gl/a'}, {'href': 'https://maps.app.goo.gl/bad'}]
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': directory}):
            results = resolution.resolve_all(links, resolve_one=one)
            evidence = json.loads(blobs.read(results['https://maps.app.goo.gl/a']['evidenceSha256']))
        self.assertEqual(calls, ['https://maps.app.goo.gl/a', 'https://maps.app.goo.gl/bad'])
        self.assertEqual(results['https://maps.app.goo.gl/a']['link']['point'], [2.0, 1.0])
        self.assertEqual(results['https://maps.app.goo.gl/a']['redirects'], [{'url': 'https://maps.app.goo.gl/a', 'status': 302}])
        self.assertEqual(results['https://maps.app.goo.gl/bad']['failure']['code'], 'not_a_short_map_link')
        self.assertEqual((evidence['requested'], evidence['limits']['cookies']), ('https://maps.app.goo.gl/a', False))


if __name__ == '__main__':
    unittest.main()
