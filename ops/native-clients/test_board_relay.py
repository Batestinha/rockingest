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
 def test_noncanonical_board_and_wrong_ack(self):
  self.board.write_text(self.base.replace('## Done','## Wrong'))
  with self.assertRaises(ValueError):self.do(self.req('acquire'))
  v=self.req('acquire')
  with self.assertRaises(ValueError):m.validate_receipt(m.receipt(v,'acquired',line=None,deadline=self.t),v)
if __name__=='__main__':unittest.main()
