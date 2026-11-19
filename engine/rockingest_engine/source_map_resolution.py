"""Short map links a source prints or links, resolved once through a bounded fetch policy.

A guide's QR code or link is often a short one (maps.app.goo.gl/...). Only the redirect knows
the map address, and so the coordinates. This uses the capture service's own fetch policy, as
the retired QR capture did (qr-map-capture-v1):
- the link must be a recognized short map link, and every hop must stay on a map host and resolve
  to a public address;
- at most five redirects, no cookies, no credentials, 8 MiB per response, requests 0.25 s apart,
  and a generic user agent that carries nothing about the source's owner.
The chain stops at the first address that is itself a map link, which is never requested. A
consent or app page beyond it adds nothing and is not fetched. The redirect chain (address,
status, safe headers) is sealed as evidence, and the receipt binds it to the exact link.
"""
from urllib.parse import urlsplit

POLICY = 'map-link-resolution-v1'
SHORT_HOSTS = frozenset({'maps.app.goo.gl', 'goo.gl', 'g.co'})
MAP_HOSTS = SHORT_HOSTS | frozenset({'google.com', 'www.google.com', 'maps.google.com', 'google.pt', 'www.google.pt', 'maps.google.pt',
                                     'maps.apple.com', 'openstreetmap.org', 'www.openstreetmap.org'})
AGENT = 'Rockingest/1 (resolves map links its sources print)'
MOST_REDIRECTS = 5
MOST_RESPONSE_BYTES = 8 * 1024 * 1024
REQUEST_SPACING_SECONDS = .25
MOST_FETCH_SECONDS = 60
MOST_LINKS = 64  # short links one source version may have resolved
MOST_EVIDENCE_BYTES = 262144


class _Arrived(Exception):
    def __init__(self, url):
        super().__init__(url)
        self.url = url


def resolve(href, *, client=None, resolver=None, sleeper=None):
    """Follow one short map link's redirects to its map address.

    Returns {'policy', 'requested', 'final', 'link' (the parsed map link), 'responses', 'failure'}.
    'failure' is None when a map address was reached."""
    from climbing_web_capture.fetcher import FetchError, ResponseTooLargeError, SafeHttpFetcher
    from climbing_web_capture.url_safety import UnsafeUrlError, UrlPolicy
    from .source_map_links import parse_link
    found = parse_link(href)
    if not found or found['kind'] != 'shortened' or urlsplit(href).hostname not in SHORT_HOSTS:
        raise ValueError('map link resolution only accepts recognized short map links')
    responses = []

    def arrived(next_url):
        reached = parse_link(next_url)
        if reached and reached['kind'] != 'shortened':
            raise _Arrived(next_url)
        return None
    outcome = {'policy': POLICY, 'requested': href, 'final': None, 'link': None, 'responses': responses, 'failure': None}
    options = {'resolver': resolver} if resolver is not None else {}
    try:
        with SafeHttpFetcher(policy=UrlPolicy.for_start_url(href, MAP_HOSTS, **options), user_agent=AGENT,
                             max_response_bytes=MOST_RESPONSE_BYTES, max_redirects=MOST_REDIRECTS,
                             minimum_request_interval_seconds=REQUEST_SPACING_SECONDS, client=client,
                             max_fetch_seconds=MOST_FETCH_SECONDS, retain_cookies=False,
                             **({'sleeper': sleeper} if sleeper is not None else {})) as fetcher:
            fetcher.fetch(href, redirect_validator=arrived, response_observer=lambda r: responses.append(
                {'url': r['url'], 'status': r['status'], 'headers': r['headers']}))
        outcome['failure'] = {'code': 'no_map_redirect', 'retryable': False}
    except _Arrived as reached:
        outcome['final'] = reached.url
        outcome['link'] = parse_link(reached.url)
    except UnsafeUrlError:
        outcome['failure'] = {'code': 'unsafe_destination', 'retryable': False}
    except ResponseTooLargeError:
        outcome['failure'] = {'code': 'response_too_large', 'retryable': False}
    except FetchError:
        outcome['failure'] = {'code': 'bounded_fetch_failed', 'retryable': True}
    return outcome


def sealed(outcome):
    """The redirect evidence as an immutable blob: (sha256, the evidence)."""
    from . import blobs
    from .db import canonical
    evidence = {'schemaVersion': 'rockingest-map-link-resolution.v1', 'policy': POLICY, 'requested': outcome['requested'],
                'responses': outcome['responses'], 'final': outcome['final'], 'failure': outcome['failure'],
                'limits': {'allowedHosts': sorted(MAP_HOSTS), 'maxRedirects': MOST_REDIRECTS, 'maxResponseBytes': MOST_RESPONSE_BYTES,
                           'requestSpacingSeconds': REQUEST_SPACING_SECONDS, 'maxFetchSeconds': MOST_FETCH_SECONDS,
                           'cookies': False, 'credentials': False}}
    data = canonical(evidence)
    if len(data) > MOST_EVIDENCE_BYTES:
        raise ValueError('map_link_resolution_evidence_bound')
    return blobs.put(data), evidence


def resolve_all(links, *, resolve_one=resolve, seal=sealed):
    """Resolve each distinct short map link once: href -> what its receipt entry records."""
    results = {}
    for href in sorted({link['href'] for link in links})[:MOST_LINKS]:
        try:
            outcome = resolve_one(href)
        except ValueError as error:
            results[href] = {'policy': POLICY, 'failure': {'code': 'not_a_short_map_link', 'retryable': False},
                             'detail': str(error)[:200]}
            continue
        sha, _ = seal(outcome)
        results[href] = {'policy': POLICY, 'final': outcome['final'], 'link': outcome['link'], 'failure': outcome['failure'],
                         'redirects': [{'url': r['url'], 'status': r['status']} for r in outcome['responses']],
                         'evidenceSha256': sha}
    return results
