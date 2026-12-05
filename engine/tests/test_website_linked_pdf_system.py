from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock,patch
from rockingest_engine import source_readers as reader
from rockingest_engine import website_linked_pdf_supplement as s

SOURCE='12345678-1234-4abc-89ab-123456789111'
EDITION='12345678-1234-4abc-89ab-123456789222'
PRINCIPAL='12345678-1234-4abc-89ab-123456789333'
GRANT='12345678-1234-4abc-89ab-123456789444'
ORIGINAL='a'*64;PACK='b'*64
SECTION='https://www.example.invalid/sector'
MANIFEST={'schema':s.SYSTEM_SCHEMA,'parentSourceId':SOURCE,'parentEditionId':EDITION,
          'section':SECTION,'sourceArchiveSha256':ORIGINAL,'documents':[]}
PARENT={'id':EDITION,'source_id':SOURCE,'sha256':ORIGINAL,'original_blob':ORIGINAL,
        'actor_id':None,'kind':'web','scope':'website','url':'https://example.invalid/'}

class Tests(TestCase):
    def test_ownerless_exact_canonical_scope_only(self):
        self.assertTrue(s.ownerless_website_parent(PARENT,MANIFEST))
        for key,value in [('id',SOURCE),('source_id',EDITION),('sha256',PACK),('original_blob',PACK),
                          ('url','https://other.invalid/'),('kind','file'),('scope','page'),('actor_id',PRINCIPAL)]:
            self.assertFalse(s.ownerless_website_parent({**PARENT,key:value},MANIFEST))
        for key,value in [('parentSourceId',EDITION),('parentEditionId',SOURCE),('section','https://other.invalid/a'),
                          ('schema',s.SCHEMA),('sourceArchiveSha256',PACK)]:
            self.assertFalse(s.ownerless_website_parent(PARENT,{**MANIFEST,key:value}))

    def test_platform_bound_authorization_not_caller_actor_or_cross_scope(self):
        with patch('rockingest_engine.system_submitter.principal',return_value=PRINCIPAL),patch('rockingest_engine.system_submitter.authorize',return_value=GRANT) as authorize:
            with self.assertRaisesRegex(ValueError,'platform_principal_mismatch'):
                s.issue_system_authorization(PARENT,MANIFEST,PACK,'not-principal')
            authorize.assert_not_called()
            proof=s.issue_system_authorization(PARENT,MANIFEST,PACK,PRINCIPAL)
            first=authorize.call_args.args
            self.assertEqual(first,(proof['binding'],proof['payloadSha256']))
            self.assertEqual(proof['binding']['sourceId'],SOURCE)
            self.assertEqual(proof['binding']['sourceDocumentId'],EDITION)
            self.assertEqual(proof['binding']['sourceSha256'],ORIGINAL)
            self.assertEqual(proof['binding']['supplementSha256'],PACK)
            self.assertEqual(s.issue_system_authorization(PARENT,MANIFEST,PACK,PRINCIPAL),proof)
            self.assertEqual(s.verify_system_authorization(PARENT,MANIFEST,PACK,proof),proof)
            self.assertEqual(authorize.call_args.args,(proof['binding'],proof['payloadSha256'],GRANT))
            for bad in ({**proof,'payloadSha256':PACK},{**proof,'binding':{**proof['binding'],'sourceId':'swapped'}},None):
                with self.assertRaises(ValueError):s.verify_system_authorization(PARENT,MANIFEST,PACK,bad)
            with self.assertRaises(ValueError):s.verify_system_authorization(PARENT,MANIFEST,'c'*64,proof)
            with self.assertRaises(ValueError):s.verify_system_authorization({**PARENT,'actor_id':PRINCIPAL},MANIFEST,PACK,proof)

    def test_real_component_entry_does_not_query_ownerless_by_digest_only(self):
        db=Mock();db.execute.return_value.fetchall.return_value=[{**PARENT,'actor_id':PRINCIPAL}]
        with patch('rockingest_engine.system_submitter.principal') as principal:
            state,out=reader.sector_component(db,Mock(),PACK,MANIFEST,PRINCIPAL)
            self.assertEqual(state,'blocked')
            self.assertEqual(out['reason'],'linked_pitch_supplement_system_parent_scope_invalid')
            principal.assert_not_called()
        sql,args=db.execute.call_args.args
        self.assertIn('v.id=%s AND v.source_id=%s',sql)
        self.assertEqual(args,(EDITION,SOURCE,ORIGINAL,ORIGINAL))
        db=Mock();db.execute.return_value.fetchall.return_value=[PARENT]
        with patch('rockingest_engine.system_submitter.principal',return_value=PRINCIPAL),patch('rockingest_engine.system_submitter.authorize') as authorize:
            with self.assertRaisesRegex(ValueError,'platform_principal_mismatch'):
                reader.sector_component(db,Mock(),PACK,MANIFEST,'different-actor')
            authorize.assert_not_called()

    def test_legacy_human_companion_has_same_uploader_predicate(self):
        db=Mock();db.execute.return_value.fetchall.return_value=[]
        manifest={k:v for k,v in MANIFEST.items() if not k.startswith('parent')};manifest['schema']=s.SCHEMA
        with patch('rockingest_engine.system_submitter.principal') as principal:
            state,out=reader.sector_component(db,Mock(),PACK,manifest,PRINCIPAL)
            self.assertEqual(state,'blocked');self.assertEqual(out['reason'],'companion_source_missing')
            principal.assert_not_called()
        sql,args=db.execute.call_args.args
        self.assertIn('s.actor_id=%s',sql);self.assertEqual(args,(ORIGINAL,ORIGINAL,PRINCIPAL))
