import importlib.util
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import ssl

HERE=Path(__file__).resolve().parent
def load(name):
    spec=importlib.util.spec_from_file_location(name,HERE/(name+'.py'))
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
stock=load('registry-base')
lookup=load('registry-lookup')
release=load('release')
REPOS=(release.ENGINE_REPO,release.AUTOMATION_REPO)
class LookupTest(TestCase):
    def setUp(self):
        self.raw=stock.encoded({'schemaVersion':2,'mediaType':stock.OCI_MANIFEST})
        self.digest=stock.digest(self.raw)
        self.ref=REPOS[0]+':candidate'
        self.good=(200,{'docker-content-digest':self.digest,'content-type':stock.OCI_MANIFEST},self.raw)
    def get(self,steps,ref=None,absent=False):
        client=object.__new__(stock.Registry)
        with patch.object(stock,'Registry',return_value=client),patch.object(client,'metadata',side_effect=steps) as meta,patch.object(client,'close') as close:
            try:
                result=lookup.lookup(stock,ref or self.ref,allowed_repositories=REPOS,allow_absent=absent)
            finally:
                close.assert_called_once()
            return result,meta.call_args_list
    def test_exact_bytes_and_second_head(self):
        actual,calls=self.get([self.good]*3)
        self.assertEqual(actual,REPOS[0]+'@'+self.digest)
        self.assertEqual([x.args for x in calls],[
            ('HEAD','/v2/topomare/rockingest-engine-qualified/manifests/candidate'),
            ('GET','/v2/topomare/rockingest-engine-qualified/manifests/'+self.digest),
            ('HEAD','/v2/topomare/rockingest-engine-qualified/manifests/candidate')])
    def test_only_http404_absent(self):
        self.assertIsNone(self.get([(404,{},b'')],absent=True)[0])
        for value in ((401,{},b''),(403,{},b''),(500,{},b''),ssl.SSLError('unknown ca')):
            with self.assertRaises((ValueError,ssl.SSLError)):
                self.get([value],absent=True)
        with self.assertRaisesRegex(ValueError,'registry_tag_absent'):
            self.get([(404,{},b'')])
    def test_bad_digest_and_tag_race(self):
        wrong=(200,dict(self.good[1]),self.raw+b' ')
        with self.assertRaisesRegex(ValueError,'differs from its address'):
            self.get([self.good,wrong],absent=True)
        with self.assertRaisesRegex(ValueError,'changed_during_lookup'):
            self.get([self.good,self.good,(200,{'docker-content-digest':'sha256:'+'a'*64},b'')],absent=True)
        with self.assertRaisesRegex(ValueError,'immutable_reference_changed'):
            self.get([self.good],REPOS[0]+'@sha256:'+'a'*64)
    def test_release_rejects_other_repository_before_connecting(self):
        with patch.object(release,'direct',side_effect=lambda p:p.read_bytes()),patch.object(release.sp,'run',side_effect=AssertionError('docker fallback')):
            with self.assertRaisesRegex(ValueError,'repository_not_allowed'):
                release.registry_lookup(stock.REGISTRY+'/topomare/rockingest-api-qualified:tag',allow_absent=True)
