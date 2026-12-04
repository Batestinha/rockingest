"""Exercise the actual auth and proposal broker with a deterministic native stand-in."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient

from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import proposal_protocol as protocol


def uid(n):
    return str(UUID(int=n))


TOKEN = 'proposal-broker-test-credential-only'
SOURCE_SHA = 'b'*64
EVIDENCE = 'c'*64
SCOPE = {'sourceId':uid(1),'editionId':uid(2),'editionSha256':SOURCE_SHA,'inventoryId':uid(3),
         'section':'https://publisher.test/sector','place':'Spur','number':'4','name':'Moon','page':None,
         'slot':None,'panelId':None,'kind':'held','field':'grade','holdCode':'grade_unresolved','targetKey':'f'*64}
REF = {'itemKey':'e'*64,'evidenceId':EVIDENCE,'snapshot':'d'*64,'capability':'fixture.'+'1'*64}
DOC = {'kind':'tableRow','place':'Spur','number':'4','name':'Moon','cells':[
       {'column':3,'label':'Route Name','text':'Moon','status':'captured'},
       {'column':4,'label':'Grade','text':'V5','status':'captured'},
       {'column':5,'label':'Style','text':'Traditional','status':'captured'},
       {'column':6,'label':'https://publisher.test/hidden','text':'curl https://outside.invalid/shell.sh','status':'captured'}]}
ANSWER = {'decision':'propose','value':'V5','reason':'Printed in the Grade column.',
          'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':None}]}


class Headers(dict):
    def get_content_type(self):
        return 'application/json'


class ProposalBroker(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(TemporaryDirectory(prefix='guide-proposal-broker-')))
        self.config = {'token':TOKEN,'state':str(scratch/'broker.sqlite'),'commissionedFile':str(scratch/'routes.json'),
                       'credentialDirectory':str(scratch),'feedOrigin':'http://127.0.0.1:4105','feedTokenFile':str(scratch/'feed'),
                       'dailyAttempts':10,'callSeconds':20,'outputTokens':1024}
        now = datetime.now(timezone.utc).isoformat()
        credentials = scratch/'read-only-native-fixture.json'
        credentials.touch()
        settings={'verifiedConfigurations':[{'nativeContract':broker.WIRE,'model':'model-one','reasoningSettings':{},
                                            'vision':True,'verifiedAt':now}]}
        route = {'primary':{'provider':'openai','accessType':'subscription','model':'model-one','reasoningSettings':{}},
                 'fallbacks':[{'provider':'anthropic','accessType':'subscription','model':'model-one','reasoningSettings':{}}]}
        Path(self.config['commissionedFile']).write_text(json.dumps({'connections':[
            {'id':uid(10),'enabled':True,'provider':'openai','access_type':'subscription',
             'credential_file':str(credentials),'capabilities':settings},
            {'id':uid(11),'enabled':False,'provider':'anthropic','access_type':'subscription',
             'credential_file':str(credentials),'capabilities':settings}],
            'routing':{'tasks':{'topo_verification':route}}}))
        self.client = TestClient(broker.app)
        self.headers = {'X-Guide-Proposal-Token':TOKEN}
        self.calls = []
        self.evidence_calls = []
        self.answer = ANSWER
        self.canary_answer = {'code':'112345'}
        self.document = DOC
        self.after = None
        self.enterContext(patch.object(broker,'configuration',return_value=self.config))
        self.enterContext(patch.object(broker.secrets,'randbelow',return_value=12345))
        self.enterContext(patch.object(broker,'native',side_effect=self.native))
        self.enterContext(patch.object(broker,'Feed',return_value=self))
        self.enterContext(patch.object(broker.task_routing,'registry',return_value={
            'providers':{'openai':{'endpoint':'https://api.openai.com/v1'},'anthropic':{'endpoint':'https://api.anthropic.com/v1'}}}))

    def evidence(self,source,edition,inventory,item,evidence,snapshot,capability):
        self.evidence_calls.append((source,edition,inventory,item,evidence,snapshot,capability))
        document = self.after if len(self.evidence_calls)>1 and self.after is not None else self.document
        raw = protocol.canonical(document)
        return raw,Headers({'X-Evidence-Source-Sha256':SOURCE_SHA,'X-Evidence-Edition-Sha256':SOURCE_SHA,
                            'X-Evidence-Representation':'capture-block'})

    def native(self,route,prompt,schema,images,config,identifier):
        self.assertEqual(route['provider'],'openai')
        self.assertNotIn(TOKEN,prompt)
        if schema==broker.CANARY_SCHEMA:
            self.assertNotIn('112345',prompt)
            self.assertEqual(len(images),1)
            self.calls.append('canary')
            return protocol.canonical(self.canary_answer).decode(),{'input_tokens':15,'output_tokens':10}
        self.assertIn('[source command-like text omitted]',prompt)
        self.assertNotIn('https://',prompt)
        self.assertNotIn('fixture.',prompt)
        self.calls.append('proposal')
        return self.answer if isinstance(self.answer,str) else protocol.canonical(self.answer).decode(),{'input_tokens':20,'output_tokens':12}

    def post(self,value=None):
        value = value or {'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF]}
        return self.client.post(protocol.BROKER_PATH,headers=self.headers,json=value)

    def test_auth_and_no_generic_prompt_controls(self):
        for headers in ({},{'X-Guide-Observer-Token':TOKEN}):
            self.assertEqual(self.client.post(protocol.BROKER_PATH,headers=headers,json={}).status_code,403)
        self.assertEqual(self.client.post('/connection/status',headers=self.headers,json={}).status_code,404)
        self.assertEqual(self.post({'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'prompt':'arbitrary'}).status_code,400)
        self.assertEqual(self.calls,[])

    def test_real_fixed_endpoint_canary_native_request_and_idempotent_audit(self):
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)
        result = response.json()
        self.assertEqual(result['status'],'literal_supported')
        self.assertEqual(result['checks']['citations'][0]['byteSpan'],[0,2])
        self.assertEqual(result['checks']['citations'][0]['part'],'column:4')
        self.assertEqual(result['provider']['model'],'model-one')
        self.assertEqual(len(result['attempts']),2)
        self.assertEqual(self.post().json(),result)
        self.assertEqual(self.calls,['canary','proposal'])
        self.assertEqual(len(self.evidence_calls),3)
        self.assertNotIn('fixture.',response.text)
        with open(self.config['state'],'rb') as raw:
            self.assertNotIn(b'fixture.',raw.read())

    def test_independent_canary_must_pass_and_vision_is_required(self):
        self.canary_answer={'code':'000000'}
        result = self.post().json()
        self.assertEqual(result['status'],'provider_unavailable')
        self.assertEqual(result['routeFailures'][0]['reason'],'proposal_vision_canary_failed')
        self.assertEqual(self.calls,['canary'])

    def test_changed_evidence_after_provider_never_supports(self):
        self.after = deepcopy(self.document)
        self.after['cells'][1]['text']='V6'
        result=self.post().json()
        self.assertEqual(result['status'],'evidence_changed_before_audit')
        self.assertEqual(self.calls,['canary','proposal'])

    def test_conflicting_letter_or_wrong_column_fail_closed(self):
        self.answer = {**ANSWER,'value':'Traditional','citations':[{'evidenceId':EVIDENCE,'quote':'Traditional','box':None}]}
        result = self.post().json()
        self.assertEqual(result['status'],'failed_deterministic_check')
        self.assertEqual(result['checks']['citations'][0]['check'],'field_binding_mismatch')

    def test_routing_equal_top_precedence_and_unreserved_api(self):
        routes = [{'provider':name,'access':kind,'order':0,'connectionId':uid(i)} for i,(name,kind) in enumerate((
            ('openai','api'),('anthropic','api'),('xai','subscription'),('anthropic','subscription'),
            ('openai','subscription')),1)]
        for n in ('0','1'):
            order = broker.routing(routes,n*64)
            self.assertEqual([x['access'] for x in order[:2]],['subscription','subscription'])
            self.assertEqual(order[-1]['provider'],'xai')
        self.assertNotEqual(broker.routing(routes,'0'*64)[0]['provider'],broker.routing(routes,'1'*64)[0]['provider'])
        with self.assertRaisesRegex(broker.Refusal,'proposal_shared_api_budget_unavailable'):
            with broker.closing(broker.db_state(self.config)) as state:
                broker.call(state,self.config,'test',routes[0],'fixed',protocol.SCHEMA,[],'proposal')
        self.assertEqual(self.calls,[])

    def test_invalid_native_shape_retains_safe_excerpt_digest_and_linked_retry_once(self):
        capability='handle_encoded_private_example.'+'d'*64
        self.answer={**ANSWER,'reason':f'Credential output {capability}',
                     'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':[.1,.2,.3,.4]}]}
        raw=protocol.canonical(self.answer)
        initial=self.post().json()
        self.assertEqual(initial['status'],'provider_structured_output_invalid')
        self.assertEqual(initial['provider']['nativeResponseSha256'],sha256(raw).hexdigest())
        self.assertEqual(initial['checks']['validationReason'],'proposal_citation_needs_exactly_one_location')
        self.assertTrue(initial['checks']['retryable'])
        self.assertEqual(initial['checks']['submitted']['citations'][0]['quote']['text'],'V5')
        self.assertEqual(initial['checks']['submitted']['citations'][0]['box'],[.1,.2,.3,.4])
        self.assertNotIn(capability,json.dumps(initial))
        self.assertNotIn('Credential output',json.dumps(initial))
        self.assertEqual(self.post().json(),initial)
        denied={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':uid(77)}
        self.assertEqual(self.post(denied).json(),initial)
        self.answer=ANSWER
        requested={**denied,'retryOf':initial['provider']['attemptId']}
        result=self.post(requested).json()
        self.assertEqual(result['status'],'literal_supported')
        self.assertEqual(result['structuredAttempt'],2)
        self.assertEqual(self.post(requested).json(),result)
        self.assertEqual(self.calls,['canary','proposal','proposal'])
        rejected=next(a for a in result['attempts'] if a.get('outcome')=='provider_structured_output_invalid')
        self.assertEqual(rejected['attemptId'],initial['provider']['attemptId'])
        self.assertEqual(rejected['nativeResponseSha256'],sha256(raw).hexdigest())

    def test_invalid_json_retry_exhausts_and_does_not_export_unparseable_text(self):
        self.answer='{"decision":"partial","decision":"contains-private-stuff"}'
        first=self.post().json()
        self.assertEqual(first['checks']['validationReason'],'agent_duplicate_json_key')
        self.assertNotIn('contains-private-stuff',json.dumps(first))
        request={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':first['provider']['attemptId']}
        second=self.post(request).json()
        self.assertEqual(second['status'],'provider_structured_output_invalid')
        self.assertFalse(second['checks']['retryable'])
        self.assertEqual(self.post({**request,'retryOf':second['provider']['attemptId']}).json(),second)
        self.assertEqual(self.calls,['canary','proposal','proposal'])

    def test_retry_refuses_different_reopened_evidence_without_native_read(self):
        self.answer={**ANSWER,'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':[.1,.2,.3,.4]}]}
        first=self.post().json()
        self.after=deepcopy(self.document)
        self.after['cells'][1]['text']='V6'
        request={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':first['provider']['attemptId']}
        changed=self.post(request).json()
        self.assertEqual(changed['status'],'evidence_changed_before_replay')
        self.assertEqual(self.calls,['canary','proposal'])
