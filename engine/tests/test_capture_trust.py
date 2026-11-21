"""A site that leaves an intermediate out of its chain is verified with that intermediate pinned (16k, 2026-11-21).

Jamor (IPDJ) serves only its leaf, issued by HARICA "GEANT TLS ECC 1"; the capture failed website_tls_untrusted daily
since 11-12. The intermediate is pinned by SHA-256 and trusted only as a link to a root of the ordinary bundle."""
import datetime
import hashlib
import ssl
import unittest
from pathlib import Path
from unittest.mock import patch

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

from rockingest_engine import capture

TRUST = Path(capture.__file__).with_name('trust') / 'harica-geant-tls-ecc-1.pem'
LEAF = Path(__file__).with_name('fixtures') / 'jamor-leaf.pem'
WHEN = datetime.datetime(2026, 11, 21, 17, 0, tzinfo=datetime.timezone.utc)  # inside the leaf's validity (to 2026-12-12)
HOST = 'jamorparatodos.ipdj.gov.pt'


def bundle():
    return x509.load_pem_x509_certificates(Path(certifi.where()).read_bytes())


def verify(leaf, intermediates=()):
    """Verify against the ordinary bundle only, the pinned intermediate offered as an untrusted link (as the capture's
    context uses it, partial chains off): the chain must end at a bundle root."""
    verifier = PolicyBuilder().store(Store(bundle())).time(WHEN).build_server_verifier(x509.DNSName(HOST))
    return verifier.verify(leaf, list(intermediates))


class PinnedIntermediate(unittest.TestCase):
    def setUp(self):
        capture._tls['context'] = None
        self.addCleanup(capture._tls.update, context=None)

    def test_the_pin_matches_the_file_and_the_certificate_it_names(self):
        self.assertEqual(hashlib.sha256(TRUST.read_bytes()).hexdigest(), capture.TRUSTED_INTERMEDIATES[TRUST.name])
        intermediate = x509.load_pem_x509_certificate(TRUST.read_bytes())
        self.assertIn('GEANT TLS ECC 1', intermediate.subject.rfc4514_string())
        self.assertIn('HARICA TLS ECC Root CA 2021', intermediate.issuer.rfc4514_string())

    def test_jamors_leaf_verifies_with_the_pinned_intermediate_and_not_without(self):
        leaf = x509.load_pem_x509_certificate(LEAF.read_bytes())
        intermediate = x509.load_pem_x509_certificate(TRUST.read_bytes())
        chain = verify(leaf, [intermediate])
        self.assertIn('HARICA TLS ECC Root CA 2021', chain[-1].subject.rfc4514_string(), 'ends at the bundle root')
        self.assertIn('GEANT TLS ECC 1', chain[1].subject.rfc4514_string())
        with self.assertRaises(VerificationError):
            verify(leaf)

    def test_an_unrelated_untrusted_leaf_still_fails(self):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
        forged = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                  .serial_number(x509.random_serial_number()).not_valid_before(WHEN - datetime.timedelta(days=1))
                  .not_valid_after(WHEN + datetime.timedelta(days=30))
                  .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
                  .sign(key, hashes.SHA256()))
        with self.assertRaises(VerificationError):
            verify(forged, [x509.load_pem_x509_certificate(TRUST.read_bytes())])

    def test_the_capture_client_verifies_with_the_pinned_context(self):
        context = capture.tls_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertFalse(context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN, 'the intermediate is a link, never an anchor')
        subjects = [dict(x[0] for x in c['subject']).get('commonName') for c in context.get_ca_certs()]
        self.assertIn('GEANT TLS ECC 1', subjects)
        self.assertIn('HARICA TLS ECC Root CA 2021', subjects)

    def test_a_changed_pinned_file_is_left_out(self):
        with patch.dict(capture.TRUSTED_INTERMEDIATES, {TRUST.name: '0' * 64}):
            subjects = [dict(x[0] for x in c['subject']).get('commonName') for c in capture.tls_context().get_ca_certs()]
        self.assertNotIn('GEANT TLS ECC 1', subjects)


if __name__ == '__main__':
    unittest.main()
