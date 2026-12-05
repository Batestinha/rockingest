import datetime,importlib.util,json,os,pathlib,tempfile,unittest
from unittest.mock import patch
HERE=pathlib.Path(__file__).parent
spec=importlib.util.spec_from_file_location('board',HERE/'board-relay.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
A='a'*64;B='b'*64
class RelayTest(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.temp.name);self.board=self.root/'agent-board.md';self.lock=self.root/'.lock';self.lock.touch()
  self.base='# Agent board\n\n## Active\n\n## Messages\n\n## Done\n\n'
  self.board.write_text(self.base)
  self.t=m.now()
 def tearDown(self):self.temp.cleanup()
 def req(self,op,attempt=A,expected=None,outcome=None,clock=None):
  clock=clock or self.t
  if op=='acquire' and expected is None:expected=m.iso(clock+datetime.timedelta(hours=12))
  return m.make_request(attempt,op,expected,outcome,clock)
 def do(self,v,clock=None):return m.edit_board(v,self.board,self.lock,clock or self.t)
 def test_exact_claim_conflict_heartbeat_and_release_replay(self):
  x=self.req('acquire');a=self.do(x);self.assertEqual(a['state'],'acquired');m.validate_receipt(a,x)
  self.assertEqual(self.board.read_text().count(m.MARKER),1)
  h=self.req('heartbeat');b=self.do(h);self.assertEqual(b['boardLineSha256'],a['boardLineSha256'])
  y=self.req('acquire',B);self.assertEqual(self.do(y)['reason'],'shared_board_conflict')
  r=self.req('release',outcome='completed');c=self.do(r);self.assertEqual(c['state'],'released')
  self.assertEqual(self.board.read_text().count(m.MARKER),1);self.assertGreater(self.board.read_text().index(m.MARKER),self.board.read_text().index('## Done'))
  self.assertEqual(self.do(self.req('release',outcome='completed'))['boardLineSha256'],c['boardLineSha256'])
  self.assertEqual(self.do(self.req('release',outcome='blocked'))['reason'],'board_lease_absent_or_outcome_changed')
 def test_wabp_blocks_even_if_local_line_exists(self):
  self.board.write_text(self.base.replace('## Active','## Active\n- Agent X | local-only, no host activity | test'))
  self.assertEqual(self.do(self.req('acquire'))['state'],'acquired')
  old=self.board.read_text();self.board.write_text(old.replace('## Active','## Active\n- WABP | local-only but WABP release'))
  self.assertEqual(self.do(self.req('heartbeat'))['reason'],'shared_board_conflict')
  self.assertEqual(self.do(self.req('release',outcome='blocked'))['state'],'released')
  self.assertIn('WABP release',self.board.read_text())
 def test_ambiguous_and_stale_are_not_implicitly_authorized(self):
  self.board.write_text(self.base.replace('## Active','## Active\n- 2025-01-01 agent | ambiguous historical activity'))
  previous=self.board.read_bytes()
  self.assertEqual(self.do(self.req('acquire'))['reason'],'shared_board_conflict')
  self.assertEqual(self.board.read_bytes(),previous)
  self.assertEqual(self.do(self.req('acquire'),self.t+datetime.timedelta(seconds=80))['reason'],'relay_request_expired')
 def test_modified_owned_line_refuses_release(self):
  self.do(self.req('acquire'));self.board.write_text(self.board.read_text().replace('WABP priority','other wording'))
  with self.assertRaisesRegex(ValueError,'owned_board_line_changed'):self.do(self.req('release',outcome='blocked'))
 def test_durable_queue_deduplicates_pending_ack_and_rejects_crossed(self):
  q=m.Queue(self.root/'queue',uid=os.getuid());x=self.req('acquire');r=q.submit(x)
  duplicate=self.req('acquire');self.assertEqual(q.submit(duplicate),r);self.assertEqual(q.pull(),x)
  a=self.do(x);q.acknowledge(a);q.acknowledge(a)
  self.assertEqual(q.get(x),a);self.assertIsNone(q.pull())
  crossed=dict(a,attemptId=B)
  with self.assertRaisesRegex(ValueError,'wrong_request'):q.acknowledge(crossed)
  q.db.close();q=m.Queue(self.root/'queue',uid=os.getuid());self.assertEqual(q.get(x),a);q.db.close()
 def test_no_relay_timeout_durable_and_not_success(self):
  q=m.Queue(self.root/'queue',uid=os.getuid());v=q.submit(self.req('heartbeat'))
  result=q.timed_out(v);self.assertEqual(result['state'],'blocked');self.assertEqual(result['reason'],'fedora_board_ack_unavailable')
  self.assertIsNone(q.pull());self.assertIsNone(q.get(v));self.assertEqual(q.timed_out(v),result);q.db.close()
 def test_catalog_projection_never_emits_identity_or_hidden_model(self):
  c=self.root/'.codex';c.mkdir();p=c/'models_cache.json'
  payload={'client_version':'0.1.2','fetched_at':m.iso(self.t),'identity':'very-private-account','models':[{'slug':'public-model','visibility':'list','supported_reasoning_levels':[{'effort':'high'}],'description':'secret wording'},{'slug':'hidden-model','visibility':'hide'}]}
  p.write_text(json.dumps(payload));r=m.codex_cache(self.root,'0.1.2',self.t)
  self.assertEqual(r['models'],[{'model':'public-model','reasoningEfforts':['high']}]);self.assertNotIn('very-private',json.dumps(r));self.assertNotIn('hidden-model',json.dumps(r))
  self.assertEqual(m.codex_cache(self.root,'9.9.9',self.t)['models'],[])
 def test_real_board_style_task_correlation_not_age(self):
  active=[
   '- 2026-12-05 16:08Z | Codex wabp-native-main-deploy | WABP core PRs 253 and 254 to main, then WABP production release on strongsidecar. Hosted candidate first, serialized guarded activation after current host work.',
   '- 2026-12-05 16:02Z | Codex member-editions-humour | WABP branches. Local source and hosted checks first. Will coordinate Strongsidecar verification and release after current lane owner.',
   '- 2026-12-05 15:50Z | Codex pixel-fixture | One private Messenger fixture, Pixel and isolated local companion. Bounded account and delivery lookups.',
   '- 2026-12-04 01:12Z | Claude sidecar-86 | DONE: Event Manager 0.39.1 installed. Read-only follow-up. Nothing of mine running; WABP lanes free from my side.',
   '- 2026-12-03 16:25Z | Claude sidecar-f1 | WABP plugin install: Community Governor 0.2.0 + Admin Assistant 1.10.1, then Keep. No other bot restart until my DONE line.',
   '- 2026-12-03 01:00Z | Claude ambiguous | Taking heavy slot for production release 2.0.0.',
  ]
  messages=[
   '- 2026-12-03 17:35Z | Claude sidecar-f1 to all agents | CHANGE: my later installation is cancelled. You may activate your core release whenever it suits you.',
   '- 2026-12-03 16:31Z | Claude sidecar-f1 to all agents | INSTALLED: Community Governor 0.2.0 + Admin Assistant 1.10.1.',
   '- 2026-12-03 02:00Z | Claude other to Claude ambiguous | DONE: my 2.0.0 work finished.',
  ]
  lines=['## Active',*active,'## Messages',*messages,'## Done']
  self.assertEqual(m.conflicts(lines,A),[active[0],active[-1]])
  # A later same-owner active claim defeats an earlier completion.
  lines.insert(lines.index('## Messages')+1,'- 2026-12-03 18:00Z | Claude sidecar-f1 to all | Taking the heavy slot now.')
  self.assertEqual(m.conflicts(lines,A),[active[0],active[-2],active[-1]])
 def observed_queue(self):
  return json.loads((HERE/'test-fixtures/native-board-priority-observed-lines.json').read_bytes())
 def queue_board(self,messages,active=(),done=()):
  return ['## Active',*active,'## Messages',*messages,'## Done',*done]
 def test_actual_queued_release_claim_blocks_before_active_and_not_double_counted(self):
  v=self.observed_queue()
  messages=[v['grant'],v['request']]
  lines=self.queue_board(messages,done=[v['actualPreviousHandback']])
  self.assertEqual(m.conflicts(lines,A),[v['request']])
  self.assertEqual(m.conflicts(self.queue_board(messages,[v['active']]),A),[v['active']])
  # Same-minute grant identifies #263 but does not settle the queue.
  self.assertEqual(m.grant_anchors(m.board_entry(v['request']),m.queued_entries(lines)),{'#263'})
  self.board.write_text('# Agent board\n'+'\n'.join(lines)+'\n')
  before=self.board.read_bytes();self.assertEqual(self.do(self.req('acquire'))['reason'],'shared_board_conflict')
  self.assertEqual(self.board.read_bytes(),before)
 def test_queued_wabp_yields_only_at_safe_renewal_and_release_ack_unchanged(self):
  v=self.observed_queue();a=self.do(self.req('acquire'));self.assertEqual(a['state'],'acquired')
  old=self.board.read_text();self.board.write_text(old.replace('## Messages','## Messages\n'+v['request']))
  before=self.board.read_bytes();r=self.do(self.req('heartbeat'))
  self.assertEqual(r['reason'],'shared_board_conflict')
  self.assertEqual(r['boardLineSha256'],a['boardLineSha256'])
  self.assertEqual(self.board.read_bytes(),before)  # never interrupt/remove owned lease
  req=self.req('release',outcome='blocked');released=self.do(req)
  self.assertEqual(released['state'],'released')
  self.assertEqual(self.do(req)['boardLineSha256'],released['boardLineSha256'])
  self.assertIn(v['request'],self.board.read_text())
  self.assertEqual(self.do(self.req('acquire'))['reason'],'shared_board_conflict')
 def test_same_sender_task_and_actual_prior_handbacks(self):
  v=self.observed_queue()
  historical=[x for group in v['historicalCompletedRequests'] for x in group]
  # Actual old lane requests remain in Messages but each has affirmative
  # same-sender handling/handback; no age heuristic is necessary.
  self.assertEqual(m.conflicts(self.queue_board(historical,done=[v['actualPreviousHandback']]),A),[])
  # Exact actual 20:20 handback uses PR 262 rather than #262, normalize
  # both without conflating #263 or another sender's completion.
  q262='- 2026-12-05 20:18Z | Codex wabp-console-native-update | Requesting the shared release lane for WABP #262.'
  self.assertEqual(m.conflicts(self.queue_board([q262],done=[v['actualPreviousHandback']]),A),[])
  p=[v['grant'],v['request']]
  wrong='- 2026-12-05 20:55Z | Claude wabp-native-invariant | SLOT FREE: WABP PR 262 completed.'
  other='- 2026-12-05 20:55Z | Codex other to Claude wabp-native-invariant | SLOT FREE: WABP #263 completed.'
  later='- 2026-12-05 20:55Z | Claude wabp-native-invariant | SLOT FREE: WABP #263 completed; heavy lane is yours.'
  self.assertEqual(m.conflicts(self.queue_board(p+[wrong,other]),A),[v['request']])
  self.assertEqual(m.conflicts(self.queue_board(p+[later]),A),[])
 def test_matching_completed_or_withdrawn_message_but_not_build_done(self):
  q='- 2026-12-05 10:00Z | Claude wabp-release | Requesting the shared release lane for WABP #123.'
  build='- 2026-12-05 11:00Z | Claude wabp-release | BUILD DONE: WABP #123. Next activation pending.'
  self.assertEqual(m.conflicts(self.queue_board([q,build]),A),[q])
  completed='- 2026-12-05 12:00Z | Claude wabp-release | DONE: WABP #123 release verified.'
  withdrawn='- 2026-12-05 12:00Z | Claude wabp-release | WITHDRAWN: WABP #123 release.'
  returned='- 2026-12-05 12:00Z | Claude wabp-release | Returning the shared release lane now.'
  for x in (completed,withdrawn,returned):
   self.assertEqual(m.conflicts(self.queue_board([q,build,x]),A),[])
 def test_same_minute_exact_withdrawal_obeys_message_order(self):
  q='- 2026-12-05 10:00Z | Claude wabp-release | Requesting the shared release lane for WABP #123.'
  withdraw='- 2026-12-05 10:00Z | Claude wabp-release | WITHDRAWN: WABP #123 release.'
  self.assertEqual(m.conflicts(self.queue_board([withdraw,q]),A),[])
  self.assertEqual(m.conflicts(self.queue_board([q,withdraw]),A),[q])
 def test_unwithdrawn_request_has_no_age_expiry_and_future_promise_is_not_handback(self):
  q='- 2026-01-01 01:00Z | Claude wabp-release | Requesting the heavy release lane for WABP #123.'
  future='- 2026-01-01 02:00Z | Claude wabp-release | I will be returning the heavy lane after the release.'
  ask='- 2026-01-01 03:00Z | Claude wabp-release | Please signal when the lane is free.'
  planned='- 2026-01-01 04:00Z | Claude wabp-release | Handoff to Rockingest after my release.'
  self.assertEqual(m.conflicts(self.queue_board([q,future,ask,planned]),A),[q])
  withdraw='- 2026-01-01 05:00Z | Claude wabp-release | I withdraw my shared release lane request.'
  self.assertEqual(m.conflicts(self.queue_board([q,future,ask,planned,withdraw]),A),[])
 def test_distinct_request_crossed_completion_and_generic_fixture(self):
  a='- 2026-12-05 10:00Z | Claude wabp-release | Requesting the shared release lane for WABP #123.'
  b='- 2026-12-05 11:00Z | Claude wabp-release | Requesting the shared release lane for WABP #124.'
  cancel='- 2026-12-05 12:00Z | Claude wabp-release | I withdraw my shared release lane request.'
  self.assertEqual(m.conflicts(self.queue_board([b,a,cancel]),A),[a])
  fixture='- 2026-12-05 11:00Z | Codex wabp-settings-live-checks | Requesting the next safe slot for one short isolated WABP fixture run on strongsidecar. Local preparation only until handoff.'
  quoted='- 2026-12-05 11:00Z | Codex rockingest-test | Acknowledged WABP request: shared release lane. Local-only.'
  indirect='- 2026-12-05 11:00Z | Codex rockingest-test | Claude X is requesting the shared WABP release lane.'
  self.assertEqual(m.conflicts(self.queue_board([fixture,quoted,indirect]),A),[])
  repeated=a.replace('10:00Z','10:01Z')
  self.assertEqual(len(m.conflicts(self.queue_board([repeated,a]),A)),1)
 def test_attempt_can_resume_after_real_release_without_erasing_history(self):
  a=self.req('acquire');self.assertEqual(self.do(a)['state'],'acquired')
  later=self.t+datetime.timedelta(seconds=5)
  renewed=self.req('acquire',expected=m.iso(later+datetime.timedelta(hours=12)),clock=later)
  self.assertEqual(self.do(renewed,later)['state'],'acquired')
  self.assertEqual(self.do(self.req('release',outcome='blocked'))['state'],'released')
  self.assertEqual(self.do(self.req('acquire',clock=later),later)['state'],'acquired')
  self.assertEqual(self.do(self.req('release',outcome='completed',clock=later),later)['state'],'released')
  self.assertEqual(self.do(self.req('release',outcome='completed',clock=later),later)['state'],'released')
  self.assertEqual(self.board.read_text().count(m.MARKER),2)
 def test_authenticated_claude_control_projection_no_turn_or_pii(self):
  import subprocess
  def fake(argv,**kwargs):
   if argv[1:]==['auth','status']:
    return subprocess.CompletedProcess(argv,0,json.dumps({'loggedIn':True,'email':'private@example.invalid','orgId':'secret-id'}).encode(),b'')
   control=json.loads(kwargs['input']);self.assertEqual(control['type'],'control_request');self.assertEqual(control['request'],{'subtype':'initialize'})
   body={'type':'control_response','response':{'request_id':control['request_id'],'subtype':'success','response':{'claude_code_version':'2.1.337','account':{'email':'private@example.invalid'},'models':[{'value':'opus','resolvedModel':'claude-opus-5-5','supportedEffortLevels':['high']},{'value':'default','supportedEffortLevels':[]}]}}}
   return subprocess.CompletedProcess(argv,0,m.canonical({'type':'system','subtype':'ui_invalidate'})+m.canonical(body),b'')
  with patch.object(m,'installed_client',return_value=self.root/'claude'),patch.object(m.subprocess,'run',side_effect=fake):
   x=m.claude_control(self.root,'2.1.337',self.t)
  self.assertEqual(x['identityConfidence'],'local_authenticated_control_same_cli')
  self.assertEqual(x['models'][0],{'model':'claude-opus-5-5','label':'opus','concrete':True,'reasoningEfforts':['high']})
  self.assertFalse(x['models'][1]['concrete'])
  self.assertNotIn('private@example.invalid',json.dumps(x));self.assertNotIn('secret-id',json.dumps(x))
  def extra_turn(argv,**kwargs):
   r=fake(argv,**kwargs)
   if argv[1:]==['auth','status']:return r
   return subprocess.CompletedProcess(argv,0,r.stdout+m.canonical({'type':'assistant','message':'never expected'}),b'')
  with patch.object(m,'installed_client',return_value=self.root/'claude'),patch.object(m.subprocess,'run',side_effect=extra_turn):
   self.assertEqual(m.claude_control(self.root,'2.1.337',self.t)['visibility'],'model_catalog_unavailable')
 def test_logged_in_grok_model_list_has_no_credential_projection(self):
  import subprocess
  body=b'You are logged in with grok.com.\n\nDefault model: grok-4.7\n\nAvailable models:\n  * grok-4.7 (default)\n'
  with patch.object(m,'installed_client',return_value=self.root/'grok'),patch.object(m.subprocess,'run',return_value=subprocess.CompletedProcess([],0,body,b'')) as call:
   x=m.grok_models(self.root,'1.0.49',self.t);self.assertEqual(x['models'],[{'model':'grok-4.7','reasoningEfforts':[]}]);self.assertEqual(call.call_args.args[0][1:],['models'])
  with patch.object(m,'installed_client',return_value=self.root/'grok'),patch.object(m.subprocess,'run',return_value=subprocess.CompletedProcess([],0,body+b'account:private@example.invalid\n',b'')):
   self.assertEqual(m.grok_models(self.root,'1.0.49',self.t)['visibility'],'model_catalog_unavailable')
 def make_fake_codex(self,mode='valid'):
  path=self.root/'codex';trace=self.root/'methods.jsonl'
  body=r"""#!/usr/bin/python3
import sys,json,os,time
path=__TRACE__
mode=__MODE__
assert sys.argv[1:]==['app-server','--listen','stdio://']
assert 'OPENAI_API_KEY' not in os.environ
print('never export private stderr',file=sys.stderr,flush=True)
for line in sys.stdin:
 q=json.loads(line)
 with open(path,'a') as f:f.write(json.dumps(q)+'\n')
 name=q['method']
 if name=='initialized':continue
 if name=='initialize':result={}
 elif name=='account/read':result={'account':{'type':'apiKey' if mode=='unauth' else 'chatgpt','email':'private@example.invalid','token':'private-test-token'}}
 elif name=='model/list':
  if mode=='timeout':time.sleep(10);continue
  page=q['params']['cursor']
  entry={'model':'gpt-test-1' if page is None else 'gpt-test-2','supportedReasoningEfforts':[{'reasoningEffort':'high' if page is None else 'ultra'}],'description':'private-test-description'}
  result={'data':[entry],'nextCursor':'page-2' if page is None or mode=='cycle' else None}
  if mode=='missing_cursor':result.pop('nextCursor')
  if mode=='turn':print(json.dumps({'method':'turn/started','params':{}}),flush=True)
 else:raise AssertionError(name)
 print(json.dumps({'id':999 if mode=='wrong_id' and name=='model/list' else q['id'],'result':result}),flush=True)
"""
  path.write_text(body.replace('__TRACE__',repr(str(trace))).replace('__MODE__',repr(mode)));path.chmod(0o700)
  return path,trace
 def test_codex_actual_subprocess_paginated_metadata_only_and_projection(self):
  path,trace=self.make_fake_codex()
  with patch.object(m,'installed_client',return_value=path),patch.dict(m.os.environ,{'OPENAI_API_KEY':'must-not-inherit'}):
   result=m.codex_native(self.root,'0.174.0',self.t)
  self.assertEqual(result['visibility'],'fresh_local_authenticated_native_catalog')
  self.assertEqual(result['models'],[{'model':'gpt-test-1','reasoningEfforts':['high']},{'model':'gpt-test-2','reasoningEfforts':['ultra']}])
  packets=[json.loads(x) for x in trace.read_text().splitlines()]
  self.assertEqual([q['method'] for q in packets],['initialize','initialized','account/read','model/list','model/list'])
  self.assertEqual(packets[2]['params'],{'refreshToken':False})
  self.assertEqual([q['params'] for q in packets[3:]],[{'limit':100,'includeHidden':False,'cursor':None},{'limit':100,'includeHidden':False,'cursor':'page-2'}])
  self.assertNotIn('private',json.dumps(result));self.assertEqual(result['catalogSha256'],m.sha(m.canonical(result['models'])))
 def test_codex_incomplete_wrong_identity_events_and_timeout_not_a_catalogue(self):
  for mode in ('unauth','cycle','missing_cursor','wrong_id','turn','timeout'):
   with self.subTest(mode=mode):
    path,trace=self.make_fake_codex(mode)
    with patch.object(m,'installed_client',return_value=path):
     result=m.codex_native(self.root,'0.174.0',self.t,seconds=.4 if mode=='timeout' else 3)
    self.assertEqual(result['visibility'],'model_catalog_unavailable');self.assertEqual(result['models'],[])
    trace.unlink()
 def test_codex_fallback_explicit_and_stale_cache_never_fresh(self):
  c=self.root/'.codex';c.mkdir();file=c/'models_cache.json'
  payload={'client_version':'0.174.0','fetched_at':m.iso(self.t),'models':[{'slug':'cached','visibility':'list','supported_reasoning_levels':[]}], 'identity':'not-exported'}
  file.write_text(json.dumps(payload))
  with patch.object(m,'codex_native',return_value={'visibility':'model_catalog_unavailable','models':[]}):
   x=m.codex_models(self.root,'0.174.0',self.t)
   self.assertEqual(x['visibility'],'fresh_local_model_cache');self.assertEqual(x['catalogSource'],'codex_local_cache')
   self.assertEqual(x['nativeCatalogStatus'],'unavailable');self.assertNotIn('not-exported',json.dumps(x))
   stale=m.codex_models(self.root,'0.174.0',self.t+datetime.timedelta(days=2))
   self.assertEqual(stale['visibility'],'stale_or_client_mismatched_cache');self.assertEqual(stale['models'],[])
  with patch.object(m,'codex_native',return_value={'complete':True,'visibility':'fresh_local_authenticated_native_catalog','models':[{'model':'native'}]}),patch.object(m,'codex_cache',side_effect=AssertionError('cache should not be read')):
   self.assertEqual(m.codex_models(self.root,'0.174.0',self.t)['models'],[{'model':'native'}])
 def test_native_host_projection_distinct_account_not_cache_or_same_account(self):
  import observe
  row={'reportedVersion':'0.174.0','installed':True,'visibility':'fresh_local_authenticated_native_catalog',
       'catalogSource':'codex_app_server_model_list','complete':True,'metadataOnly':True,
       'fetchedAt':m.iso(self.t),'models':[{'model':'gpt-6.2-astra','reasoningEfforts':['ultra']}]}
  workstation={'observedAt':m.iso(self.t),'providers':{'openai':row},'accountIdentityBinding':'not_proven'}
  native=observe.project_workstation(workstation)['openai']
  self.assertEqual(native['models'],['gpt-6.2-astra']);self.assertIsNone(native['accountRef'])
  self.assertEqual(native['modelsSource'],'runtime_native');self.assertTrue(native['modelsComplete'])
  row['complete']=False;self.assertEqual(observe.project_workstation(workstation)['openai']['modelsStatus'],'unavailable')
  row.update(visibility='fresh_local_model_cache',catalogSource='codex_local_cache',models=[{'model':'cached'}])
  fallback=observe.project_workstation(workstation)['openai']
  self.assertEqual(fallback['modelsSource'],'local_cache');self.assertIsNone(fallback['accountRef'])
  row['visibility']='stale_or_client_mismatched_cache'
  self.assertIsNone(observe.project_workstation(workstation)['openai']['models'])
 def test_noncanonical_board_and_wrong_ack(self):
  self.board.write_text(self.base.replace('## Done','## Wrong'))
  with self.assertRaises(ValueError):self.do(self.req('acquire'))
  v=self.req('acquire')
  with self.assertRaises(ValueError):m.validate_receipt(m.receipt(v,'acquired',line=None,deadline=self.t),v)
if __name__=='__main__':unittest.main()
