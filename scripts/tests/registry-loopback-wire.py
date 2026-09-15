"""Synthetic packet-boundary test, only inside disposable network containers."""
import http.server
import http.client
import json
import socket
import sys
import urllib.error
import urllib.request

ADDRESS = '169.254.74.1'
BODY = b'isolated-registry-network-fixture'
if sys.argv[1] in {'server', 'peer-server'}:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length', str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)
        def log_message(self, *args):
            pass
    bind = ADDRESS if sys.argv[1] == 'server' else '10.254.74.3'
    http.server.ThreadingHTTPServer((bind, 5055), Handler).serve_forever()
else:
    mode = sys.argv[1]
    translated = mode.startswith('nat-')
    expected = mode.removeprefix('nat-')
    assert expected in {'allow', 'deny'}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        if translated:
            connection = http.client.HTTPConnection(ADDRESS, 5056, timeout=1, source_address=(ADDRESS, 0))
            try:
                connection.request('GET', '/')
                response = connection.getresponse()
                assert response.status == 200 and response.read() == BODY
            finally:
                connection.close()
        else:
            with opener.open(f'http://{ADDRESS}:5055/', timeout=1) as response:
                assert response.status == 200 and response.read() == BODY
        assert expected == 'allow', 'non-loopback request crossed the registry boundary'
    except (TimeoutError, socket.timeout) as error:
        assert expected == 'deny', repr(error)
    except urllib.error.URLError as error:
        # Route failure or refused socket is not evidence of the drop policy.
        assert expected == 'deny' and isinstance(error.reason, (TimeoutError, socket.timeout)), repr(error)
    print(json.dumps({'expected': expected, 'translated': translated, 'passed': True}))
