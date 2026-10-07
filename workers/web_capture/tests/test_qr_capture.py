import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import httpx

from climbing_web_capture.qr_capture import capture_link
from climbing_web_capture.storage import ContentAddressedStore


class QrCaptureTest(unittest.TestCase):
    def request(self,url="https://maps.app.goo.gl/source"):
        return {"id":"request","attempt_count":1,"request_json":{"requestedUrl":url,"payloadSha256":hashlib.sha256(url.encode()).hexdigest()}}

    def run_capture(self,handler,request=None,resolver=None):
        with tempfile.TemporaryDirectory() as directory:
            client=httpx.Client(transport=httpx.MockTransport(handler),follow_redirects=False,trust_env=False)
            try:
                result=capture_link(request or self.request(),config=SimpleNamespace(user_agent="QualifiedQrCapture/1"),
                    store=ContentAddressedStore(Path(directory)),client=client,
                    resolver=resolver or (lambda host,port:["93.184.216.34"]))
                manifest=Path(result["manifestStoragePath"])
                self.assertEqual(hashlib.sha256(manifest.read_bytes()).hexdigest(),result["manifestSha256"])
                self.assertEqual(manifest.stat().st_mode&0o222,0)
                self.assertEqual(json.loads(manifest.read_text()),result["manifest"])
                return result
            finally:
                client.close()

    def test_exact_redirect_response_evidence_and_no_cookie_or_authority_forwarding(self):
        requests=[]
        def handler(request):
            requests.append(request)
            self.assertNotIn("cookie",request.headers)
            self.assertNotIn("authorization",request.headers)
            if len(requests)==1:
                return httpx.Response(302,headers={"Location":"https://maps.google.com/?q=38.5,-9.25","Set-Cookie":"session=secret"})
            return httpx.Response(200,headers={"Content-Type":"text/html"},content=b"<script>untrusted()</script>")
        result=self.run_capture(handler)
        self.assertIsNone(result["failure"])
        self.assertEqual(result["location"]["coordinates"],[-9.25,38.5])
        self.assertEqual([response["status"] for response in result["manifest"]["responses"]],[302,200])
        self.assertEqual(result["manifest"]["responseSha256"],hashlib.sha256(b"<script>untrusted()</script>").hexdigest())
        self.assertNotIn("secret",json.dumps(result))
        self.assertEqual(len(requests),2)

    def test_camera_center_stays_unresolved_after_successful_capture(self):
        def handler(request):
            return httpx.Response(302,headers={"Location":"https://maps.google.com/?center=38.5,-9.25"}) if request.url.host=="maps.app.goo.gl" else httpx.Response(200,content=b"camera")
        result=self.run_capture(handler)
        self.assertIsNone(result["failure"])
        self.assertEqual(result["location"]["status"],"unresolved")
        self.assertIn("camera_center_is_not_destination",result["location"]["issues"])

    def test_private_redirect_and_arbitrary_host_fail_before_destination_request(self):
        for destination in ("http://127.0.0.1/secret","https://maps.google.com/?q=38,-9","https://attacker.test/"):
            seen=[]
            result=self.run_capture(lambda request:(seen.append(str(request.url)) or httpx.Response(302,headers={"Location":destination})),
                resolver=lambda host,port:["10.0.0.2"] if host=="maps.google.com" else ["93.184.216.34"])
            self.assertEqual(result["failure"],{"code":"unsafe_destination","retryable":False})
            self.assertEqual(len(seen),1)
            self.assertIsNone(result["location"])

    def test_oversize_and_redirect_loop_are_bounded_and_retained(self):
        oversized=self.run_capture(lambda request:httpx.Response(200,headers={"Content-Length":str(9*1024*1024)}))
        self.assertEqual(oversized["failure"]["code"],"response_too_large")
        loop=self.run_capture(lambda request:httpx.Response(302,headers={"Location":"https://maps.app.goo.gl/again"}))
        self.assertEqual(loop["failure"]["code"],"bounded_fetch_failed")
        self.assertEqual(len(loop["manifest"]["responses"]),6)

    def test_arbitrary_qr_url_does_not_authorize_capture(self):
        with self.assertRaisesRegex(ValueError,"recognized"):
            self.run_capture(lambda request:self.fail("Network request must not occur"),self.request("https://example.test/"))


if __name__=="__main__":
    unittest.main()
