import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs,interpretation as engine,field_reconciliation as contract
from rockingest_engine import field_reconciliation_work as execution,interpretation_reconcile
from rockingest_engine.completion_policy import POLICY, settle_blocked, reopen_settled, reopen_on_routing_change, block_orphaned, rerun_unresolved_comparisons
from rockingest_engine.db import add_unit,audit,canonical,connect,digest,uid


def engine_progress(db,version_id):
    from rockingest_engine.interpretation_progress import snapshot
    return snapshot(db,version_id)


# These tests are about settle mode (a reading that cannot finish publishes its unaccepted records as uncertain). Since
# df4484a (2026-11-20) the default is hold ('held:<reason>', nothing published as uncertain), so they say which mode.
SETTLE = patch('rockingest_engine.interpretation_budget.settlement_mode', new=lambda db: 'settle')


class FieldReconciliationTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted

    def test_a_climb_whose_definition_returns_is_active_again(self):
        """2026-11-20: dead readings with a live successor become superseded (source_definition_retired). If the source
        defines one again, even unchanged, discovery brings it back; a row an identity split superseded stays as it is."""
        from rockingest_engine import climb_discovery as discovery,climb_work as work
        row,packet=self.comparison(anonymous_rock=True)
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        review=self.next_work(str(row['id']));self.execute(review['id'],self.review(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=(SELECT source_id FROM versions WHERE id=%s)',
                (work.POLICY,row['version_id']))
            saved=db.execute('SELECT input_snapshot FROM interpretation_reconciliations WHERE interpretation_id=%s',
                (row['id'],)).fetchone()['input_snapshot'][0]
            original=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(saved['interpretationId'],)).fetchone()
            original_graph=engine.graph_for(db,original);original_packet=json.loads(blobs.read(original['evidence_blob']))
            discovery.register(db,original,original_graph,original_packet)
            job=db.execute('SELECT w.* FROM climb_work w JOIN climb_work_origins o ON o.work_id=w.id WHERE o.root_id=%s',
                (original['id'],)).fetchone()
            self.assertIsNotNone(job)
            db.execute("UPDATE climb_work SET state='superseded',blocker=%s WHERE id=%s",
                       (Jsonb(['source_definition_retired:'+uid()]),job['id']))
            discovery.register(db,original,original_graph,original_packet)  # the same definition, unchanged
            back=db.execute('SELECT state,blocker,generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()
            self.assertEqual((back['state'],back['blocker']),('pending',[]),'a returning definition is active again')
            self.assertEqual(back['generation'],job['generation']+1,'and judged again')
            db.execute("UPDATE climb_work SET state='superseded',blocker=%s WHERE id=%s",
                       (Jsonb(['source_identity_revised:'+uid()]),job['id']))
            discovery.register(db,original,original_graph,original_packet)
            self.assertEqual(db.execute('SELECT state FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['state'],'superseded',
                             'an identity split keeps its own rules')

    def test_field_comparison_context_never_discovers_climbs_and_old_origins_wake_once(self):
        from rockingest_engine import climb_discovery as discovery,climb_work as work
        row,packet=self.comparison(anonymous_rock=True)
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        review=self.next_work(str(row['id']));self.execute(review['id'],self.review(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=(SELECT source_id FROM versions WHERE id=%s)',
                (work.POLICY,row['version_id']))
            graph=engine.graph_for(db,row)
            discovery.register(db,row,graph,packet)
            self.assertFalse(db.execute('SELECT 1 FROM climb_work WHERE version_id=%s',(row['version_id'],)).fetchone(),
                             'Copied physical context is not original climb discovery')
            saved=db.execute('SELECT input_snapshot FROM interpretation_reconciliations WHERE interpretation_id=%s',
                (row['id'],)).fetchone()['input_snapshot'][0]
            original=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(saved['interpretationId'],)).fetchone()
            original_graph=engine.graph_for(db,original);original_packet=json.loads(blobs.read(original['evidence_blob']))
            discovery.register(db,original,original_graph,original_packet)
            job=db.execute('SELECT w.* FROM climb_work w JOIN climb_work_origins o ON o.work_id=w.id WHERE o.root_id=%s',
                (original['id'],)).fetchone()
            self.assertIsNotNone(job,'The defining original still discovers its climb')
            local=next(e['id'] for e in graph['entities'] if e['kind']=='problem')
            db.execute('INSERT INTO climb_work_origins(root_id,local_id,work_id,input_sha256) VALUES(%s,%s,%s,%s)',
                (row['id'],local,job['id'],'a'*64))
            db.execute("UPDATE climb_discovery_heads SET policy='climb-entry-discovery-v1' WHERE root_id=%s",(row['id'],))
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',
                (row['id'],)).fetchall()
            discovery.register(db,row,graph,packet);discovery.register(db,row,graph,packet)
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],job['generation']+1)
            self.assertTrue(db.execute('SELECT 1 FROM climb_work_origins WHERE root_id=%s',(row['id'],)).fetchone(),
                            'Historical discovery provenance is retained')
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',
                (row['id'],)).fetchall(),'No independent check is rewritten')
            pending={};needed={}
            discovery.obligations(db,job,pending,needed)
            self.assertIn(str(original['id']),needed[str(job['subject_id'])])
            self.assertNotIn(str(row['id']),needed[str(job['subject_id'])])
            unit=add_unit(db,row['version_id'],'review_interpretation','comparison-remains-enrichment',{'rootId':str(row['id'])})
            item=db.execute('SELECT * FROM units WHERE id=%s',(unit,)).fetchone()
            self.assertEqual(work.eligible_units(db,[item]),[item],
                             'After cohort rollout, ordinary field reconciliation remains eligible')

    def test_native_proposal_and_review_have_strict_object_schemas(self):
        def strict(value):
            if isinstance(value,dict):
                if value.get('type')=='object':
                    self.assertEqual(set(value['required']),set(value['properties']))
                    self.assertIs(value['additionalProperties'],False)
                for nested in value.values():strict(nested)
            elif isinstance(value,list):
                for nested in value:strict(nested)
        strict(contract.PROPOSAL_OUTPUT);strict(contract.REVIEW)
        from rockingest_engine.provider import artifact_transport
        self.assertFalse(artifact_transport('topo_extraction',contract.PROPOSAL_OUTPUT,True))

    def test_multiple_readings_reuse_known_identity_without_losing_citations(self):
        _,packet=self.comparison();value=self.proposal(packet)
        other=copy.deepcopy(value['claims'][0]);other['id']='second-resolution'
        other['subjectId']=packet['reconciliation']['readings'][1]['claim']['subjectId']
        value['claims'].append(other)
        for reading in value['readings']:reading['claimIds'].append(other['id'])
        before=copy.deepcopy(packet['reconciliation']['readings'])
        graph=contract.proposal_graph(value,packet)
        keys=[e['existingKey'] for e in graph['entities']]
        self.assertEqual(len(keys),len(set(keys)))
        self.assertEqual(len({c['subjectId'] for c in graph['claims']}),1)
        self.assertEqual(packet['reconciliation']['readings'],before)
        for entity in graph['entities']:
            expected={anchor for old in packet['reconciliation']['subjects'] if old['existingKey']==entity['existingKey']
                      for anchor in old['evidence']}
            self.assertEqual(set(entity['evidence']),expected)

    def test_competing_parent_contexts_keep_the_existing_read_only_binding(self):
        _,packet=self.comparison();value=self.proposal(packet)
        context=packet['reconciliation'];subject=context['readings'][1]['claim']['subjectId']
        next(e for e in context['subjects'] if e['id']==subject)['parentId']=None
        other=copy.deepcopy(value['claims'][0]);other.update(id='second-resolution',subjectId=subject)
        value['claims'].append(other)
        graph=contract.proposal_graph(value,packet);entities={e['id']:e for e in graph['entities']}
        entity=entities[graph['claims'][0]['subjectId']]
        known=next(e for e in packet['identities'] if e['key']==entity['existingKey'])
        self.assertIsNotNone(known['parent_key'])
        self.assertEqual(entities[entity['parentId']]['existingKey'],known['parent_key'])
        self.assertIsNone(next(e for e in context['subjects'] if e['id']==subject)['parentId'])

    def comparison(self,protected=False,extra_context=False,anonymous_rock=False):
        first,work,packet,graph=self.fixture(unnamed_rock=anonymous_rock)
        self.execute(work,graph)
        review=self.next_work(first);self.execute(review['id'],self.accepted(review))
        second,page=uid(),uid();other=copy.deepcopy(packet)
        other['anchors'][0].update(id='t2',pageId=page,text=(
            'A rock beside the western stream. 3. Alicate de Crimpar - 6b+.' if anonymous_rock else
            'Boulder C. 3. Alicate de Crimpar - 6b+.'))
        sha=blobs.put(other['anchors'][0]['text'].encode());other['anchors'][0]['sourceSha256']=sha
        other.update(targets=['t2'],sourceKey='second-edition')
        if extra_context:
            extra='Second edition qualification for the compared field.'
            other['anchors'].append({'id':'context-extra','kind':'text','text':extra,'pageId':page,
                                     'sourceSha256':blobs.put(extra.encode())})
        alternate=copy.deepcopy(graph)
        for entity in alternate['entities']:
            entity['evidence']=['t2']
            if 'definitionEvidence' in entity:entity['definitionEvidence']=['t2']
        for claim in alternate['claims']:claim['evidence']=['t2']
        alternate['claims'][0].update(evidence=['t2'],value='6b+')
        alternate['coverage'][0]['anchorId']='t2'
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            if anonymous_rock:
                from rockingest_engine.interpretation_publish import projected_identities
                known=projected_identities(root,graph,packet)
                for entity in alternate['entities']:entity['existingKey']=known[entity['id']]['key']
            version=root['version_id'];capture=add_unit(db,version,'page','second-edition',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                (page,version,capture,'Second edition',other['anchors'][0]['text'],sha,sha))
            db.execute('INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,2)',
                (second,version,'second-edition',blobs.put(canonical(other)),Jsonb([page])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            work=engine.work(db,row,'understand',other)
        self.execute(work,alternate);review=self.next_work(second);self.execute(review['id'],self.accepted(review))
        with connect() as db:
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,version))
            if protected:
                fact=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' ORDER BY id LIMIT 1",(version,)).fetchone()
                db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                    VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                    (uid(),uid(),fact['id'],uid(),fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            self.assertTrue(interpretation_reconcile.prepare(db,version))
            row=db.execute('''SELECT i.* FROM interpretation_units i JOIN interpretation_reconciliations r
                ON r.interpretation_id=i.id WHERE i.version_id=%s''',(version,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            self.assertFalse(interpretation_reconcile.prepare(db,version))
            engine.activate(db,row)
        return row,packet

    def proposal(self,packet,outcome='conflict'):
        context=packet['reconciliation'];readings=context['readings']
        claim={**readings[0]['claim'],'id':'resolution','value':None,'uncertain':True,
               'spatial':None,'existingObservationId':None,
               'note':'The original editions disagree.','evidence':[r['claim']['evidence'][0] for r in readings],
               'alternatives':[{'value':r['claim']['value'],'evidence':r['claim']['evidence']} for r in readings]}
        return {'inputDigest':context['inputDigest'],'outcome':outcome,'claims':[claim],
                'readings':[{'id':r['id'],'disposition':'replaced','claimIds':['resolution'],
                            'reason':'Preserved in the explicit source alternatives.'} for r in readings],
                'contextRequests':[],'reason':'Original editions disagree.'}

    def review(self,work,accepted=True,targets=None):
        with connect() as db:
            proposal=db.execute('SELECT * FROM reconciliation_proposals WHERE id=%s',(work['input']['proposalId'],)).fetchone()
            value=json.loads(blobs.read(proposal['payload_blob']))
        return {'inputDigest':value['inputDigest'],'proposalDigest':digest(value),
                'checks':[{'target':target,'status':'accepted' if accepted else 'rejected',
                           'reason':'Checked every original reading and its source evidence.'}
                          for target in (targets if targets is not None else work['input']['targets'])]}

    def test_conflict_requires_every_reading_review_and_publishes_only_compared_field(self):
        row,packet=self.comparison();proposal=self.proposal(packet)
        with connect() as db:
            untouched=db.execute("SELECT id,fact_sha256,ready,superseded FROM facts WHERE version_id=%s AND field<>'grade' ORDER BY id",(row['version_id'],)).fetchall()
        result=self.execute(self.next_work(str(row['id']))['id'],proposal)
        self.assertFalse(result.get('formatFailure'),result)
        work=self.next_work(str(row['id']))
        reading_targets=[t for t in work['input']['targets'] if t.startswith('reading:')]
        self.assertEqual(len(reading_targets),2)
        self.execute(work['id'],self.review(work,targets=[reading_targets[0]]))
        with connect() as db:self.assertFalse(engine.completion(db,row['version_id']))
        work=self.next_work(str(row['id']));self.assertNotIn(reading_targets[0],work['input']['targets'])
        self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')
            self.assertEqual(untouched,db.execute("SELECT id,fact_sha256,ready,superseded FROM facts WHERE version_id=%s AND field<>'grade' ORDER BY id",(row['version_id'],)).fetchall())
            facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual(len(facts),1);self.assertTrue(facts[0]['uncertain'])
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))
            self.assertTrue(engine.completion(db,row['version_id']))

    def test_comparison_keeps_unnamed_rock_whereabouts_as_checked_read_only_context(self):
        row,packet=self.comparison(anonymous_rock=True);proposal=self.proposal(packet)
        context_ids={c['id'] for c in packet['reconciliation']['identityClaims']}
        self.assertTrue(context_ids)
        with connect() as db:
            untouched=db.execute("SELECT id,fact_sha256,ready,superseded FROM facts WHERE version_id=%s AND field<>'grade' ORDER BY id",(row['version_id'],)).fetchall()
        original=copy.deepcopy(packet)
        graph=contract.proposal_graph(proposal,packet)
        self.assertTrue(context_ids&{c['id'] for c in graph['claims']})
        self.assertEqual(packet,original)
        forged=copy.deepcopy(proposal);forged['claims'][0]['id']=next(iter(context_ids))
        for reading in forged['readings']:reading['claimIds']=[forged['claims'][0]['id']]
        with self.assertRaisesRegex(ValueError,'identity_context_mutation'):
            contract.proposal_graph(forged,packet)
        self.execute(self.next_work(str(row['id']))['id'],proposal)
        work=self.next_work(str(row['id']))
        identity_targets=['claim:'+id for id in context_ids if 'claim:'+id in work['input']['targets']]
        self.assertTrue(identity_targets)
        self.execute(work['id'],self.review(work,targets=[t for t in work['input']['targets'] if t not in identity_targets]))
        work=self.next_work(str(row['id']));self.assertTrue(set(identity_targets)<=set(work['input']['targets']))
        self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')
            self.assertEqual(untouched,db.execute("SELECT id,fact_sha256,ready,superseded FROM facts WHERE version_id=%s AND field<>'grade' ORDER BY id",(row['version_id'],)).fetchall())
            outputs=db.execute('SELECT f.field FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s',(row['id'],)).fetchall()
            self.assertEqual([r['field'] for r in outputs],['grade'])

    def test_page_handoff_refresh_leaves_reconciliation_review_alone(self):
        # Production 2026-10-25: a reconciliation review (no page revision) went
        # through the page pre-review check, which saved structural findings with
        # a null revision. The failed insert rolled back every scheduling pass.
        row,packet=self.comparison();proposal=self.proposal(packet)
        self.execute(self.next_work(str(row['id']))['id'],proposal)
        work=self.next_work(str(row['id']))
        self.assertEqual(work['kind'],'review_interpretation')
        with connect() as db:
            self.assertEqual(engine.refresh_pending_handoffs(db,row['version_id']),{})
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work['id'],)).fetchone()['receipt'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_findings WHERE interpretation_id=%s',(row['id'],)).fetchone()['n'],0)

    def test_started_comparison_counts_against_the_fresh_root_bound(self):
        row,packet=self.comparison()
        with connect() as db:
            for ordinal in (90,91):
                db.execute("INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,'[]',%s)",
                           (uid(),row['version_id'],'reconcile:extra-'+str(ordinal),row['evidence_blob'],ordinal))
            with patch.object(engine,'activate') as started:
                engine.admit_fresh(db,row['version_id'])
            self.assertEqual(started.call_count,1)

    def test_equivalent_resolution_may_cite_one_of_two_identical_readings(self):
        # Production 2026-10-25: the engine marked the uncited reading's anchor
        # represented with no records and rejected its own graph.
        row,packet=self.comparison();proposal=self.proposal(packet,outcome='equivalent')
        first=packet['reconciliation']['readings'][0]['claim']
        proposal['claims'][0].update(value=first['value'],uncertain=False,alternatives=[],evidence=first['evidence'][:1])
        graph=contract.proposal_graph(proposal,packet)
        self.assertEqual([c['anchorId'] for c in graph['coverage']],first['evidence'][:1])

    def test_ancestor_typed_differently_by_two_readings_uses_published_kind(self):
        row,packet=self.comparison();proposal=self.proposal(packet)
        context=packet['reconciliation'];subjects={s['id']:s for s in context['subjects']}
        claim=proposal['claims'][0];chain=[];ref=subjects[claim['subjectId']]['parentId']
        while ref:chain.append(subjects[ref]);ref=subjects[ref]['parentId']
        ancestor=next(s for s in chain if s.get('existingKey'))
        twin=copy.deepcopy(ancestor);twin.update(id=ancestor['id']+'-other',kind='area' if ancestor['kind']!='area' else 'sector')
        context['subjects'].append(twin)
        second=copy.deepcopy(claim);second['id']='resolution-2'
        local=copy.deepcopy(subjects[claim['subjectId']]);local.update(id=claim['subjectId']+'-other',parentId=twin['id'])
        context['subjects'].append(local);second['subjectId']=local['id']
        proposal['claims'].append(second)
        for reading in proposal['readings']:reading['claimIds']=['resolution','resolution-2']
        graph=contract.proposal_graph(proposal,packet)
        published={i['key']:i['kind'] for i in packet['identities']}
        bound=[e for e in graph['entities'] if e.get('existingKey')==ancestor['existingKey']]
        self.assertEqual([e['kind'] for e in bound],[published.get(ancestor['existingKey'],ancestor['kind'])])

    def test_contract_refresh_keeps_a_published_single_citation_resolution_complete(self):
        # Production 2026-10-26: refresh_contract validated a published closure
        # against every comparison target, reopened it and looped until budget.
        row,packet=self.comparison();proposal=self.proposal(packet,outcome='equivalent')
        first=packet['reconciliation']['readings'][0]['claim']
        proposal['claims'][0].update(value=first['value'],uncertain=False,alternatives=[],evidence=first['evidence'][:1])
        self.execute(self.next_work(str(row['id']))['id'],proposal)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')
            engine.refresh_contract(db,row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')
            self.assertIsNone(db.execute("SELECT id FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),)).fetchone())

    def test_content_findings_go_to_a_bounded_repair_not_a_format_retry(self):
        # Production 2026-10-26: content defects (compound grade, invented
        # preference) went to a structure-only format repair that must preserve
        # them, so the comparison blocked after two calls that could not help.
        row,packet=self.comparison();proposal=self.proposal(packet,outcome='qualified')
        proposal['claims'][0].update(value='6a, 6b',uncertain=False,alternatives=[])
        self.execute(self.next_work(str(row['id']))['id'],proposal)
        for attempt in (1,2):
            work=self.next_work(str(row['id']))
            self.assertEqual(work['kind'],'repair_interpretation')
            self.assertEqual(work['input']['validationRepairs'],attempt)
            self.assertIn('compound_grade_requires_scope',{f['code'] for f in work['input']['findings']})
            self.execute(work['id'],proposal)
        with connect() as db:
            self.assertEqual(db.execute('SELECT technical_blocker FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['technical_blocker'],
                             'reconciliation_response_invalid')

    def test_broken_decision_rules_reach_a_repair_that_names_the_rule(self):
        # Production 2026-11-02: these were sent to format repair, which must
        # preserve contents and returned the same answer byte for byte.
        row,packet=self.comparison();valid=self.proposal(packet)
        broken=copy.deepcopy(valid);broken['claims'][0]['uncertain']=False
        self.execute(self.next_work(str(row['id']))['id'],broken)
        work=self.next_work(str(row['id']))
        self.assertEqual(work['kind'],'repair_interpretation')
        self.assertEqual(work['input']['validationRepairs'],1)
        finding=work['input']['findings'][0]
        self.assertEqual(finding['code'],'reconciliation_conflict_not_explicit')
        self.assertIn('uncertain',finding['reason'])
        request=execution.native_request(work,packet)
        self.assertEqual(request['structuredInput']['previousResponse'],broken)
        self.assertEqual(request['structuredInput']['findings'][0]['code'],finding['code'])
        # A corrected answer continues to the independent review.
        self.execute(work['id'],valid)
        self.assertEqual(self.next_work(str(row['id']))['kind'],'review_interpretation')

    def test_every_decision_rule_has_repair_guidance(self):
        import inspect,re
        raised=set(re.findall(r"raise ValueError\('(reconciliation_[a-z_]+)'\)",inspect.getsource(contract.proposal_graph)))
        self.assertTrue(raised)
        self.assertEqual(raised-set(contract.RULE_REASONS),set())

    def identity_review_awaiting_decision(self):
        row,packet=self.comparison();value=self.proposal(packet,'identity_review');value['claims']=[]
        for reading in value['readings']:reading.update(disposition='identity_review',claimIds=[])
        self.execute(self.next_work(str(row['id']))['id'],value)
        work=self.next_work(str(row['id']))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
        return row,work,sorted({s['interpretationId'] for s in comparison['input_snapshot']})

    def spend(self,identifier):
        with connect() as db:
            db.execute("""UPDATE interpretation_units SET state='complete',completed_at=now(),settled_revision_id=revision_id,
                settled_reason='interpretation_budget_exhausted' WHERE id=%s""",(identifier,))

    def rechecks(self,identifier):
        with connect() as db:
            return db.execute("SELECT count(*) n FROM audit WHERE action='interpretation.claim_recheck_requested' AND resource_id=%s",(identifier,)).fetchone()['n']

    def test_spent_sources_are_not_reopened_and_the_comparison_settles(self):
        # Production 2026-11-02: each recheck reopened a spent root, which blocked
        # and republished at once, changing the inputs of every comparison citing it.
        row,work,sources=self.identity_review_awaiting_decision()
        self.assertGreater(len(sources),1)
        for identifier in sources:self.spend(identifier)
        self.execute(work['id'],self.review(work))
        with connect() as db:
            state=db.execute('SELECT state,technical_blocker FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual((state['state'],state['technical_blocker']),('blocked','reconciliation_sources_spent'))
            settle_blocked(db,row['version_id'])
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'unresolved')
            for identifier in sources:
                source=db.execute('SELECT state,settled_reason FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
                self.assertEqual((source['state'],source['settled_reason']),('complete','interpretation_budget_exhausted'))
        for identifier in sources:self.assertEqual(self.rechecks(identifier),0)

    def test_only_sources_with_allowance_are_asked_to_recheck(self):
        row,work,sources=self.identity_review_awaiting_decision()
        self.spend(sources[0])
        self.execute(work['id'],self.review(work))
        self.assertEqual(self.rechecks(sources[0]),0)
        self.assertEqual(self.rechecks(sources[1]),1)
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'dependencies')
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(sources[0],)).fetchone()['state'],'complete')

    def test_surplus_acceptances_do_not_discard_a_review(self):
        # Production 2026-11-02: one extra or repeated acceptance among about 30
        # checks sent the whole review to a format repair that returned it unchanged.
        row,packet=self.comparison();self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']))
        value=self.review(work)
        value['checks'].append(dict(value['checks'][0]))
        value['checks'].append({'target':'coverage:not-requested','status':'accepted','reason':'Also fine.'})
        self.execute(work['id'],value)
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'resolved')
            details=db.execute("SELECT details FROM audit WHERE action='interpretation.review' AND resource_id=%s ORDER BY id DESC LIMIT 1",(row['id'],)).fetchone()['details']
            self.assertEqual(sorted(details['ignoredChecks']),sorted([value['checks'][0]['target'],'coverage:not-requested']))

    def test_surplus_rejections_and_contradictions_are_not_dropped(self):
        check=lambda target,status:{'target':target,'status':status,'reason':'Checked.'}
        for checks in ([check('a','accepted'),check('other','rejected')],
                       [check('a','accepted'),check('a','rejected')]):
            with self.subTest(checks=checks),self.assertRaises(ValueError):
                contract.scoped_review({'checks':checks},['a'])

    def test_rerun_covers_only_unresolved_comparisons_with_a_fresh_attempt(self):
        identifier,work,_,graph=self.fixture();self.execute(work,graph)
        row,packet=self.comparison();first=self.next_work(str(row['id']))
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(first['id'],)).fetchone()
            engine.recover_technical_failure(db,unit,'agent_model_unavailable');settle_blocked(db,row['version_id'])
            before=db.execute('SELECT generation,input_fact_ids FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            db.execute("""INSERT INTO interpretation_recovery_plans(interpretation_id,dependency_sha256,strategy_sha256,work_id)
                VALUES(%s,'d','s',%s)""",(row['id'],first['id']))
            db.execute("""UPDATE interpretation_units SET settled_revision_id=revision_id,settled_reason='interpretation_budget_exhausted',
                state='complete',completed_at=now() WHERE id=%s""",(identifier,))
            self.assertEqual(rerun_unresolved_comparisons(db,row['version_id']),[str(row['id'])])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason'],comparison['status']),('pending',None,'pending'))
            self.assertEqual(comparison['generation'],before['generation']+1)
            self.assertIsNotNone(current['budget_from'])
            self.assertIsNone(db.execute('SELECT 1 FROM interpretation_recovery_plans WHERE interpretation_id=%s',(row['id'],)).fetchone())
            root=db.execute('SELECT state,settled_reason FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual((root['state'],root['settled_reason']),('complete','interpretation_budget_exhausted'))
            self.assertEqual(rerun_unresolved_comparisons(db,row['version_id']),[])
            engine.admit_fresh(db,row['version_id'])
            fresh=db.execute("SELECT id FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(str(row['id']),)).fetchone()
            self.assertIsNotNone(fresh);self.assertNotEqual(str(fresh['id']),str(first['id']))

    def test_protected_fact_and_decision_survive_reconciliation(self):
        row,packet=self.comparison(protected=True)
        with connect() as db:
            before=db.execute('''SELECT f.*,d.id AS decision_id FROM facts f JOIN decisions d ON d.fact_id=f.id
                WHERE f.version_id=%s''',(row['version_id'],)).fetchone()
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            after=db.execute('''SELECT f.*,d.id AS decision_id FROM facts f JOIN decisions d ON d.fact_id=f.id
                WHERE f.version_id=%s''',(row['version_id'],)).fetchone()
            self.assertEqual(before,after)
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))

    def test_scope_omissions_empty_results_and_invented_subjects_are_rejected(self):
        _,packet=self.comparison();original=self.proposal(packet)
        self.assertTrue(contract.proposal_graph(original,packet)['claims'])
        for change in ('omitted','empty','field','subject','certain_conflict'):
            value=copy.deepcopy(original)
            if change=='omitted':value['readings'].pop()
            elif change=='empty':value['claims']=[]
            elif change=='field':value['claims'][0]['field']='height'
            elif change=='subject':value['claims'][0]['subjectId']='invented'
            else:value['claims'][0]['uncertain']=False
            with self.subTest(change=change),self.assertRaises(ValueError):contract.proposal_graph(value,packet)

    def resolved_comparison(self,protected=False):
        row,packet=self.comparison(protected=protected)
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
        self.assertEqual(comparison['status'],'resolved')
        return row,comparison

    def republish_sources(self,db,comparison):
        # As the end of a comparison republishes them (field_reconciliation_work.refresh, completion_policy.settle_blocked):
        # restore=True, past the once-per-input re-projection marker (8795ed09).
        from rockingest_engine.interpretation_publish import reconcile
        for identifier in sorted({s['interpretationId'] for s in comparison['input_snapshot']}):
            reconcile(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone(),force=True,restore=True)

    def comparisons(self,db,version):
        return db.execute('SELECT count(*) n FROM interpretation_reconciliations WHERE version_id=%s',(version,)).fetchone()['n']

    def live(self,db,version):
        return db.execute("""SELECT id,value FROM facts WHERE version_id=%s AND field='grade' AND ready
            AND NOT superseded AND NOT removed ORDER BY id""",(version,)).fetchall()

    @SETTLE
    def test_republished_readings_reuse_the_checked_comparison_without_a_model_call(self):
        row,comparison=self.resolved_comparison();version=row['version_id']
        with connect() as db:
            before=self.live(db,version)
            self.republish_sources(db,comparison)
            self.assertGreater(len(self.live(db,version)),len(before))
            self.assertFalse(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),1)
            self.assertEqual(self.live(db,version),before)
            count="SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.reconciliation_reused'"
            self.assertEqual(db.execute(count,(row['id'],)).fetchone()['n'],1)
            # A second pass has nothing left to do and records nothing.
            self.assertFalse(contract.prepare(db,version))
            self.assertEqual(db.execute(count,(row['id'],)).fetchone()['n'],1)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL",(version,)).fetchone())

    def revise_source(self,db,comparison,target,change,value):
        """A source revision republishes the compared claim as a new fact."""
        saved=comparison['input_snapshot'][0]
        revision=db.execute('SELECT * FROM interpretation_revisions WHERE id=%s',(saved['revisionId'],)).fetchone()
        graph=json.loads(blobs.read(revision['graph_blob']))
        change(next(c for c in graph['claims'] if 'claim:'+c['id']==saved['target']),graph)
        identifier=uid();fact=uid()
        work=add_unit(db,comparison['version_id'],'review_interpretation','revision-fixture:'+identifier,{})
        db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(work,))
        db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
            VALUES(%s,%s,%s,%s,%s,'[]')""",(identifier,saved['interpretationId'],saved['revisionId'],work,blobs.put(canonical(graph))))
        cols=[c['column_name'] for c in db.execute("SELECT column_name FROM information_schema.columns WHERE table_name='facts' ORDER BY ordinal_position").fetchall()]
        values={'id':fact,'unit_id':work,'ready':True,'superseded':False,'value':Jsonb(value)}
        db.execute('INSERT INTO facts('+','.join(cols)+') SELECT '+','.join('%s' if c in values else c for c in cols)+' FROM facts WHERE id=%s',
                   (*[values[c] for c in cols if c in values],saved['factId']))
        db.execute("""INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
            VALUES(%s,%s,'changed',%s,%s)""",(saved['interpretationId'],target,fact,identifier))
        return fact

    def test_a_source_revision_with_the_same_value_needs_no_new_comparison(self):
        row,comparison=self.resolved_comparison();version=row['version_id']
        saved=comparison['input_snapshot'][0]
        def rename(claim,graph):
            for item in graph['coverage']:
                item['claimIds']=['renamed-claim' if ref==claim['id'] else ref for ref in item['claimIds']]
            claim['id']='renamed-claim'
        with connect() as db:
            before=self.live(db,version)
            value=db.execute('SELECT value FROM facts WHERE id=%s',(saved['factId'],)).fetchone()['value']
            fact=self.revise_source(db,comparison,'claim:renamed-claim',rename,value)
            self.assertFalse(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),1)
            self.assertEqual(self.live(db,version),before)
            self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact,)).fetchone()['superseded'])

    def new_reading(self,db,comparison,value):
        """A source publishes a value no comparison has seen, on a revision of its own."""
        def change(claim,graph):claim['value']=value
        return self.revise_source(db,comparison,comparison['input_snapshot'][0]['target'],change,value)

    def test_a_new_value_is_compared_against_the_standing_result_only(self):
        row,comparison=self.resolved_comparison();version=row['version_id']
        with connect() as db:
            standing=[str(f['id']) for f in self.live(db,version)]
            self.republish_sources(db,comparison)
            fact=self.new_reading(db,comparison,'7a')
            self.assertTrue(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),2)
            latest=db.execute("""SELECT * FROM interpretation_reconciliations WHERE version_id=%s AND status='pending'""",(version,)).fetchone()
            self.assertEqual(sorted(latest['input_fact_ids']),sorted([*standing,fact]))

    def test_a_subject_field_stops_comparing_at_its_limit_and_settles(self):
        row,comparison=self.resolved_comparison();version=row['version_id']
        with connect() as db:
            before=self.live(db,version)
            self.republish_sources(db,comparison)
            fact=self.new_reading(db,comparison,'7a')
            with patch.object(contract,'MAX_SUBJECT_COMPARISONS',1):
                self.assertFalse(contract.prepare(db,version))
                self.assertFalse(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),2)
            latest=db.execute("""SELECT r.status,i.state,i.settled_reason FROM interpretation_reconciliations r
                JOIN interpretation_units i ON i.id=r.interpretation_id WHERE r.version_id=%s AND r.interpretation_id<>%s""",(version,row['id'])).fetchone()
            self.assertEqual(latest,{'status':'unresolved','state':'complete','settled_reason':'reconciliation_subject_exhausted'})
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL",(version,)).fetchone())
            # Readings stay in review, and the run can finish.
            self.assertEqual(sorted(str(f['id']) for f in self.live(db,version)),sorted([*(str(f['id']) for f in before),fact]))

    def test_stated_value_ignores_explanations_but_not_what_is_stated(self):
        def qualified(value,explanation,*alternatives):
            return {'type':'source_alternatives','value':value,'explanation':explanation,
                    'alternatives':[{'value':item,'evidence':['t'+explanation]} for item in alternatives]}
        same=contract.stated_value
        self.assertEqual(same(qualified(None,'Impresso: Proj.')),same(qualified(None,'A fonte imprime «Proj.»')))
        self.assertEqual(same(qualified('IV?','one','IV','V')),same(qualified('IV?','two','V','IV')))
        self.assertNotEqual(same(qualified('IV?','same')),same(qualified('IV','same')))
        self.assertNotEqual(same(qualified(None,'same','IV')),same(qualified(None,'same','V')))
        # A plain value and a qualified one stay different: the qualifier may matter.
        self.assertNotEqual(same('IV'),same(qualified('IV','same')))
        self.assertEqual(same('6a +'),same('6a +'))

    def test_differently_explained_readings_of_one_value_need_no_comparison(self):
        row,comparison=self.resolved_comparison();version=row['version_id']
        with connect() as db:
            standing=self.live(db,version);self.assertEqual(len(standing),1)
            value=dict(standing[0]['value']);self.assertEqual(value['type'],'source_alternatives')
            fact=self.new_reading(db,comparison,{**value,'explanation':'The same value, worded differently.'})
            self.assertFalse(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),1)
            # Neither reading is withdrawn: nothing compared them.
            self.assertEqual({str(f['id']) for f in self.live(db,version)},{str(standing[0]['id']),fact})
            different=self.new_reading(db,comparison,{**value,'value':'7a'})
            self.assertTrue(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),2)
            self.assertIn(different,db.execute("""SELECT input_fact_ids FROM interpretation_reconciliations
                WHERE version_id=%s AND status='pending'""",(version,)).fetchone()['input_fact_ids'])

    def test_reuse_never_withdraws_a_protected_reading(self):
        row,comparison=self.resolved_comparison(protected=True);version=row['version_id']
        with connect() as db:
            protected=db.execute("""SELECT f.id FROM facts f JOIN decisions d ON d.fact_id=f.id WHERE f.version_id=%s""",(version,)).fetchone()['id']
            self.republish_sources(db,comparison)
            self.assertFalse(contract.prepare(db,version))
            self.assertFalse(contract.prepare(db,version))
            self.assertEqual(self.comparisons(db,version),1)
            state=db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(protected,)).fetchone()
            self.assertEqual(state,{'ready':True,'superseded':False})

    def test_stale_input_cannot_supersede_a_new_source_revision(self):
        row,packet=self.comparison()
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']));value=self.review(work)
        with connect() as db:
            resolution=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(resolution['input_fact_ids'][0],))
        self.execute(work['id'],value)
        with connect() as db:
            current=db.execute('SELECT state,technical_blocker FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            # Changed inputs wait on automatic source work, never on a person.
            self.assertEqual(current,{'state':'waiting_dependencies','technical_blocker':None})
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertIsNone(comparison['resolved_at']);self.assertEqual(comparison['status'],'dependencies')
            execution.refresh(db,row['version_id'])
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'superseded')
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'excluded')

    def test_stale_comparison_waits_before_purchasing_another_response(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(comparison['input_fact_ids'][0],))
        with patch('rockingest_engine.provider.invoke',return_value={'output':self.proposal(packet),'provider':{'fixture':True}}) as invoke:
            result=execution.perform(work,{'configuration':{}})
        invoke.assert_not_called();self.assertTrue(result['inputsChanged'])
        with connect() as db:
            execution.commit(db,work,result)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'waiting_dependencies')
            self.assertIsNone(db.execute('SELECT active_proposal_id FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['active_proposal_id'])

    def test_stale_comparison_preserves_a_retained_paid_response(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        paid={'output':self.proposal(packet),'provider':{'attemptId':'retained-paid-response'}}
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            db.execute('UPDATE facts SET removed=true WHERE id=%s',(comparison['input_fact_ids'][0],))
        with patch('rockingest_engine.provider.retained_response',return_value=paid),patch('rockingest_engine.provider.invoke') as invoke:
            result=execution.perform(work,{'configuration':{}})
        invoke.assert_not_called();self.assertEqual(result['provider'],paid['provider'])
        self.assertEqual(result['value'],paid['output'])
        with connect() as db:
            execution.commit(db,work,result)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'waiting_dependencies')

    def replaced_comparison(self):
        """Three original readings, with two independently accepted resolutions."""
        original,comparison=self.resolved_comparison();version=original['version_id']
        packet,graph=fixtures.sample();page=uid();root=uid()
        packet['anchors'][0].update(id='t3',pageId=page,text='Boulder C. 3. Alicate de Crimpar - 7a.')
        sha=blobs.put(packet['anchors'][0]['text'].encode());packet['anchors'][0]['sourceSha256']=sha
        packet.update(targets=['t3'],sourceKey='third-edition')
        for entity in graph['entities']:entity['evidence']=['t3']
        graph['claims'][0].update(evidence=['t3'],value='7a');graph['coverage'][0]['anchorId']='t3'
        with connect() as db:
            capture=add_unit(db,version,'page','third-edition',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,3,%s,%s,%s,%s)',
                (page,version,capture,'Third edition',packet['anchors'][0]['text'],sha,sha))
            db.execute('INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,4)',
                (root,version,'third-edition',blobs.put(canonical(packet)),Jsonb([page])))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            work=engine.work(db,row,'understand',packet)
        self.execute(work,graph);review=self.next_work(root);self.execute(review['id'],self.accepted(review))
        with connect() as db:
            self.assertTrue(contract.prepare(db,version))
            successor=db.execute("SELECT i.* FROM interpretation_units i JOIN interpretation_reconciliations r ON r.interpretation_id=i.id WHERE r.version_id=%s AND r.status='pending'",(version,)).fetchone()
            packet=json.loads(blobs.read(successor['evidence_blob']));engine.activate(db,successor)
        proposal=self.proposal(packet)
        proposal['claims'][0]['alternatives']=[a for r in packet['reconciliation']['readings']
            for a in (r['claim']['alternatives'] or [{'value':r['claim']['value'],'evidence':r['claim']['evidence']}])]
        self.execute(self.next_work(str(successor['id']))['id'],proposal)
        review=self.next_work(str(successor['id']));self.execute(review['id'],self.review(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(successor['id'],)).fetchone()['status'],'resolved')
            original=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(original['id'],)).fetchone()
            obsolete=contract.queue(db,original,'repair_interpretation',json.loads(blobs.read(original['evidence_blob'])),cycle='contract-upgrade')
        return original,successor,obsolete

    def test_replaced_resolution_cannot_reenter_work_after_a_contract_upgrade(self):
        old,new,work=self.replaced_comparison()
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(old['id'],)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(old['id'],)).fetchall()
            facts=self.live(db,old['version_id'])
            execution.retire_replaced(db,old['version_id'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(old['id'],)).fetchone()['state'],'excluded')
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(old['id'],)).fetchone()['status'],'superseded')
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt']
            self.assertFalse(receipt['acceptedCoverage'])
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(old['id'],)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(old['id'],)).fetchall())
            self.assertEqual(facts,self.live(db,old['version_id']))
            execution.retire_replaced(db,old['version_id']);engine.refresh_contract(db,old['version_id'])
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.reconciliation_retired'",(old['id'],)).fetchone()['n'],1)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(str(old['id']),)).fetchone())

    def test_reconciliation_retirement_requires_replaced_outputs_and_verified_successor(self):
        old,new,work=self.replaced_comparison()
        with connect() as db:
            db.execute("UPDATE interpretation_reconciliations SET status='pending' WHERE interpretation_id=%s",(new['id'],))
            execution.retire_replaced(db,old['version_id'])
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])
            db.execute("UPDATE interpretation_reconciliations SET status='resolved' WHERE interpretation_id=%s",(new['id'],))
            outputs=db.execute('SELECT output_fact_ids FROM interpretation_reconciliations WHERE interpretation_id=%s',(old['id'],)).fetchone()['output_fact_ids']
            db.execute('UPDATE facts SET superseded=false,ready=false WHERE id=%s',(outputs[0],))
            execution.retire_replaced(db,old['version_id'])
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])

    def test_reconciliation_retirement_preserves_already_attempted_work(self):
        old,new,work=self.replaced_comparison()
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,0,'fact_correction',%s,'fixture','fixture',1,'{}','fixture','failed')''',(uid(),work,uid()))
            execution.retire_replaced(db,old['version_id'])
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(old['id'],)).fetchone()['state'],'repairing')

    @SETTLE
    def test_budget_exhaustion_settles_automatically_with_unverified_facts_marked(self):
        # Production 2026-10-26..11-01: one exhausted Cabo root stayed blocked
        # and held 38 comparisons; ingestion must never wait for manual input.
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,row['version_id']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(row['version_id'],)).fetchone()
            engine.commit(db,review,version,{'budgetSettled':{'calls':16,'budget':16}})
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(after['state'],'blocked')
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s AND uncertain AND ready',(row['version_id'],)).fetchone()['n'],0)
            self.assertEqual(settle_blocked(db,row['version_id']),[identifier])
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(after['state'],'complete');self.assertIsNone(after['technical_blocker'])
            self.assertEqual(after['settled_reason'],'interpretation_budget_exhausted')
            self.assertEqual(str(after['settled_revision_id']),str(after['revision_id']))
            unverified=db.execute('SELECT * FROM facts WHERE version_id=%s AND uncertain AND ready AND NOT superseded',(row['version_id'],)).fetchall()
            self.assertTrue(unverified);self.assertTrue(all(f['verification_note'] for f in unverified))
            self.assertEqual(settle_blocked(db,row['version_id']),[])
            self.assertTrue(engine.completion(db,row['version_id']))
            stage=engine_progress(db,row['version_id'])['stages']['interpretation']
            self.assertEqual((stage['settled'],stage['outstanding'],stage['blocked']),(1,0,0))

    def test_under_the_default_an_exhausted_reading_is_held_and_publishes_nothing_uncertain(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,row['version_id']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(row['version_id'],)).fetchone()
            engine.commit(db,review,version,{'budgetSettled':{'calls':16,'budget':16}})
            settle_blocked(db,row['version_id'])
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(after['settled_reason'],'held:interpretation_budget_exhausted')
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s AND uncertain AND ready AND NOT superseded',
                                        (row['version_id'],)).fetchone()['n'],0)

    def test_reopening_a_settled_root_clears_its_settlement(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,row['version_id']))
            version=db.execute('SELECT * FROM versions WHERE id=%s',(row['version_id'],)).fetchone()
            engine.commit(db,review,version,{'budgetSettled':{'calls':16,'budget':16}})
            settle_blocked(db,row['version_id'])
            db.execute("UPDATE interpretation_units SET state='verifying' WHERE id=%s",(identifier,))
            self.assertIsNone(db.execute('SELECT settled_reason FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['settled_reason'])

    def test_qualified_corrected_and_equivalent_decisions_require_review(self):
        for outcome in ('qualified','corrected','equivalent'):
            with self.subTest(outcome=outcome):
                row,packet=self.comparison();proposal=self.proposal(packet,outcome)
                proposal['claims'][0].update(value='6b',uncertain=False,alternatives=[],note='Native checked qualification.')
                self.execute(self.next_work(str(row['id']))['id'],proposal)
                with connect() as db:
                    self.assertIsNone(db.execute('SELECT resolved_at FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['resolved_at'])
                work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
                with connect() as db:
                    self.assertEqual(db.execute('SELECT status,outcome FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone(),
                                     {'status':'resolved','outcome':outcome})

    def test_replaying_a_committed_review_keeps_one_publication(self):
        row,packet=self.comparison();self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']));result=self.execute(work['id'],self.review(work))
        with connect() as db:
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            execution.commit(db,work,result)
            self.assertTrue(result['replayed'])
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())

    def test_stable_reading_identity_does_not_depend_on_fact_uuid(self):
        row,_=self.comparison()
        with connect() as db:
            item=db.execute('''SELECT f.*,p.interpretation_id,p.target,p.revision_id publication_revision_id,p.dependency_sha256
                FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE f.version_id=%s AND f.field='grade' LIMIT 1''',(row['version_id'],)).fetchone()
            original=contract.reading(db,item,{})[0]
            # A duplicate publication has identical immutable provenance and a different row ID.
            replacement=uid()
            replacement_work=add_unit(db,row['version_id'],'review_interpretation','republication-fixture',{})
            cols=[c['column_name'] for c in db.execute("SELECT column_name FROM information_schema.columns WHERE table_name='facts' ORDER BY ordinal_position").fetchall()]
            substitutions={'id':replacement,'unit_id':replacement_work}
            db.execute('INSERT INTO facts('+','.join(cols)+') SELECT '+','.join('%s' if c in substitutions else c for c in cols)+' FROM facts WHERE id=%s',
                       (*[substitutions[c] for c in cols if c in substitutions],item['id']))
            self.assertEqual(original['id'],contract.reading(db,{**item,'id':replacement},{})[0]['id'])

    def test_identity_review_rechecks_reach_the_subject_identity_and_its_parents(self):
        row,packet=self.comparison();value=self.proposal(packet,'identity_review');value['claims']=[]
        for reading in value['readings']:reading.update(disposition='identity_review',claimIds=[])
        self.execute(self.next_work(str(row['id']))['id'],value)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            for saved in comparison['input_snapshot']:
                source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(saved['interpretationId'],)).fetchone()
                graph=engine.graph_for(db,source)
                claim=next(c for c in graph['claims'] if 'claim:'+c['id']==saved['target'])
                entities={e['id']:e for e in graph['entities']};expected=set();ref=claim['subjectId']
                while ref:
                    expected.add('entity:'+ref);ref=entities[ref]['parentId']
                recheck=db.execute("""SELECT details FROM audit WHERE action='interpretation.claim_recheck_requested'
                    AND resource_id=%s ORDER BY id DESC LIMIT 1""",(source['id'],)).fetchone()['details']
                self.assertLessEqual(expected|{saved['target']},set(recheck['targets']))
                self.assertFalse(recheck['candidateChanged'])
                checks={c['target']:c['status'] for c in db.execute('SELECT target,status FROM interpretation_checks WHERE interpretation_id=%s',(source['id'],)).fetchall()}
                self.assertTrue(all(checks[t]=='pending' for t in expected if t in checks))

    def test_claim_rechecks_without_an_identity_question_leave_identities_accepted(self):
        row,_=self.comparison()
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            saved=comparison['input_snapshot'][0]
            source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(saved['interpretationId'],)).fetchone()
            engine.request_claim_recheck(db,source['id'],[saved['target']],'Reassess the value.',str(uid()),technical=True)
            recheck=db.execute("""SELECT details FROM audit WHERE action='interpretation.claim_recheck_requested'
                AND resource_id=%s ORDER BY id DESC LIMIT 1""",(source['id'],)).fetchone()['details']
            self.assertIn(saved['target'],recheck['targets'])
            self.assertFalse([t for t in recheck['targets'] if t.startswith('entity:')])

    def test_finished_comparison_without_a_candidate_is_not_rechecked_or_logged_every_pass(self):
        row,_=self.comparison()
        with connect() as db:
            db.execute("UPDATE interpretation_units SET state='complete',revision_id=NULL,settled_reason='repeated_recovery_plan' WHERE id=%s",(row['id'],))
            engine.refresh_identity_citations(db,row['version_id'])
            engine.refresh_identity_citations(db,row['version_id'])
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='interpretation.identity_citations_checked' AND resource_id=%s",(row['id'],)).fetchone()['n'],0)

    def test_a_comparison_without_a_proposal_does_not_unextract_its_pages(self):
        from rockingest_engine.interpretation_views import page_status
        row,_=self.comparison()
        with connect() as db:
            pages=[p for p in page_status(db,row['version_id']) if str(p['id']) in row['page_ids']]
            self.assertTrue(pages)
            self.assertTrue(all(p['extracted'] and not p['extracting'] for p in pages))
            self.assertFalse(any(p['checked'] for p in pages))

    def test_identity_dependency_rechecks_resume_automatically_without_new_budget(self):
        row,packet=self.comparison();value=self.proposal(packet,'identity_review');value['claims']=[]
        with connect() as db:
            budgets={str(s['id']):s['budget_from'] for s in db.execute('SELECT id,budget_from FROM interpretation_units WHERE version_id=%s',(row['version_id'],)).fetchall()}
        for reading in value['readings']:reading.update(disposition='identity_review',claimIds=[])
        self.execute(self.next_work(str(row['id']))['id'],value)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertEqual(comparison['status'],'dependencies')
            reviews=db.execute("SELECT details FROM audit WHERE action='interpretation.review' AND resource_id=%s",(row['id'],)).fetchall()
            self.assertFalse(reviews[0]['details']['complete'])
            sources=sorted({s['interpretationId'] for s in comparison['input_snapshot']})
            for identifier in sources:
                self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['budget_from'],budgets[identifier])
        for identifier in sources:
            work=self.next_work(identifier);self.execute(work['id'],self.accepted(work))
        with connect() as db:
            execution.refresh(db,row['version_id'])
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'superseded')
            self.assertTrue(contract.prepare(db,row['version_id']))
            reopened=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual(reopened['state'],'pending')
            engine.activate(db,reopened)
        self.execute(self.next_work(str(row['id']))['id'],value)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT technical_blocker FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['technical_blocker'],'repeated_recovery_plan')

    @SETTLE
    def test_malformed_response_is_retained_and_format_attempts_are_bounded(self):
        row,_=self.comparison();work=self.next_work(str(row['id']))
        with patch('rockingest_engine.field_reconciliation_work.contract.proposal_graph',side_effect=AssertionError('not a valid proposal')):
            result=self.execute(work['id'],{'malformed':True})
        self.assertTrue(result['formatFailure'])
        first_blob=result['rawResponseBlob']
        for _ in range(2):
            work=self.next_work(str(row['id']));self.assertEqual(work['kind'],'format_interpretation')
            self.assertEqual(work['input']['rawResponseBlob'],first_blob)
            self.execute(work['id'],{'malformed':True})
        with connect() as db:
            self.assertEqual(db.execute('SELECT technical_blocker FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['technical_blocker'],'reconciliation_response_invalid')
            self.assertFalse(engine.completion(db,row['version_id']))
        self.assertIsNone(self.next_work(str(row['id'])))
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertFalse(db.execute('SELECT bool_or(ready) r FROM facts WHERE id=ANY(%s::uuid[])',(comparison['input_fact_ids'],)).fetchone()['r'])
            self.assertEqual(settle_blocked(db,row['version_id']),[str(row['id'])])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason']),('complete','reconciliation_response_invalid'))
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'unresolved')
            # Both source readings return to review unchanged; no new comparison is started.
            readings=db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) AND ready AND NOT superseded',(comparison['input_fact_ids'],)).fetchall()
            self.assertEqual(len(readings),len(comparison['input_fact_ids']))
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))
            self.assertTrue(engine.completion(db,row['version_id']))
            stage=engine_progress(db,row['version_id'])['stages']['reconciliation']
            self.assertEqual((stage['settled'],stage['outstanding']),(1,0))

    def test_native_context_request_expands_only_retained_original_evidence(self):
        row,packet=self.comparison(extra_context=True);value=self.proposal(packet,'evidence_required')
        value['claims']=[];value['contextRequests']=['context-extra']
        for item in value['readings']:item.update(disposition='needs_evidence',claimIds=[])
        self.execute(self.next_work(str(row['id']))['id'],value)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        work=self.next_work(str(row['id']))
        self.assertEqual(work['kind'],'repair_interpretation')
        expanded=json.loads(blobs.read(work['input']['evidenceBlob']))
        self.assertEqual({a['id'] for a in expanded['anchors']}-{a['id'] for a in packet['anchors']},{'context-extra'})
        proposal=self.proposal(expanded);proposal['claims'][0]['evidence'].append('context-extra')
        self.execute(work['id'],proposal)
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'complete')

    def test_progress_separates_semantic_results_from_provider_success_and_completion(self):
        from rockingest_engine.interpretation_views import progress
        row,packet=self.comparison()
        with connect() as db:
            v2=progress(db,row['version_id']);v3=progress(db,row['version_id'],schema_version=3)
            self.assertEqual(v2['schemaVersion'],2);self.assertNotIn('completion',v2)
            self.assertEqual(v3['stages']['interpretation']['verified'],2)
            self.assertEqual(v3['stages']['reconciliation']['verified'],0)
            self.assertFalse(v3['completion']['complete']);self.assertIsNone(v3['completion']['receipt'])
        self.execute(self.next_work(str(row['id']))['id'],self.proposal(packet))
        work=self.next_work(str(row['id']));self.execute(work['id'],self.review(work))
        with connect() as db:
            self.assertTrue(engine.completion(db,row['version_id']))
            self.assertFalse(progress(db,row['version_id'],schema_version=3)['completion']['complete'])
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s',(row['version_id'],))
            finished=progress(db,row['version_id'],schema_version=3)
            self.assertTrue(finished['completion']['complete']);self.assertTrue(finished['completion']['receipt'])
            self.assertEqual(finished['stages']['reconciliation']['sourceConflicts'],1)
            add_unit(db,row['version_id'],'page','discovered-late',{})
            self.assertFalse(progress(db,row['version_id'],schema_version=3)['completion']['complete'])

    def test_waiting_comparison_does_not_wait_on_an_excluded_source(self):
        row,packet=self.comparison()
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            sources=sorted({s['interpretationId'] for s in comparison['input_snapshot']})
            db.execute("UPDATE interpretation_reconciliations SET status='dependencies' WHERE interpretation_id=%s",(row['id'],))
            db.execute("UPDATE interpretation_units SET state='waiting_dependencies' WHERE id=%s",(row['id'],))
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),))
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s",(sources[0],))
            execution.refresh(db,row['version_id'])
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'superseded')

    def test_settled_source_reading_is_current_comparison_input(self):
        row,packet=self.comparison()
        with connect() as db:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertTrue(execution.inputs_current(db,comparison))
            source=comparison['input_snapshot'][0]['interpretationId']
            db.execute('UPDATE interpretation_checks SET status=%s WHERE interpretation_id=%s',('pending',source))
            self.assertFalse(execution.inputs_current(db,comparison))
            db.execute('UPDATE interpretation_units SET settled_revision_id=revision_id WHERE id=%s',(source,))
            self.assertTrue(execution.inputs_current(db,comparison))

    def test_repeatedly_changing_inputs_stop_rerunning_a_comparison(self):
        row,packet=self.comparison()
        with connect() as db:
            db.execute("""UPDATE interpretation_reconciliations SET status='superseded',generation=%s
                WHERE interpretation_id=%s""",(contract.MAX_GENERATIONS,row['id']))
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),))
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s",(row['id'],))
            # Refresh republished the sources, so their readings are candidates again.
            db.execute("UPDATE facts f SET ready=true FROM interpretation_reconciliations r WHERE r.interpretation_id=%s AND f.id=ANY(SELECT jsonb_array_elements_text(r.input_fact_ids)::uuid)",(row['id'],))
            self.assertFalse(contract.prepare(db,row['version_id']))
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason']),('complete','reconciliation_inputs_unstable'))
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'unresolved')
            self.assertFalse(contract.prepare(db,row['version_id']))

    @SETTLE
    def test_model_rejection_settles_a_source_root_like_an_exhausted_allowance(self):
        # Production 2026-11-01: OpenAI stopped serving the routed model to the
        # subscription (model_not_found); every call failed and work waited hourly.
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,row['version_id']))
            unit=db.execute('SELECT * FROM units WHERE id=%s',(review['id'],)).fetchone()
            self.assertTrue(engine.recover_technical_failure(db,unit,'agent_model_unavailable'))
            self.assertIsNotNone(db.execute('SELECT receipt FROM units WHERE id=%s',(review['id'],)).fetchone()['receipt'])
            self.assertEqual(settle_blocked(db,row['version_id']),[identifier])
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual((after['state'],after['settled_reason']),('complete','agent_model_unavailable'))
            self.assertTrue(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s AND ready AND uncertain',(row['version_id'],)).fetchone()['n'])
            self.assertTrue(engine.completion(db,row['version_id']))

    def test_model_rejection_settles_a_comparison_as_unresolved(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work['id'],)).fetchone()
            self.assertTrue(engine.recover_technical_failure(db,unit,'agent_model_unavailable'))
            settle_blocked(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason']),('complete','agent_model_unavailable'))
            self.assertEqual(db.execute('SELECT status FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()['status'],'unresolved')
            self.assertFalse(interpretation_reconcile.prepare(db,row['version_id']))

    def test_model_rejection_retries_while_another_route_remains(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db, patch('rockingest_engine.provider_admission.remaining_routes',return_value=True):
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work['id'],)).fetchone()
            self.assertFalse(engine.recover_technical_failure(db,unit,'agent_model_unavailable'))
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work['id'],)).fetchone()['receipt'])
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['state'],'blocked')

    def test_work_settled_on_a_model_rejection_reopens_once_routing_works(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,root['version_id']))
            unit=db.execute('SELECT * FROM units WHERE id=%s',(review['id'],)).fetchone()
            engine.recover_technical_failure(db,unit,'agent_model_unavailable');settle_blocked(db,root['version_id'])
            self.assertEqual(reopen_settled(db,root['version_id'],['agent_model_unavailable']),[identifier])
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(after['state'],'verifying')
            self.assertIsNone(after['settled_reason']);self.assertIsNone(after['settled_revision_id'])
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchone())
            self.assertFalse(engine.completion(db,root['version_id']))
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work['id'],)).fetchone()
            engine.recover_technical_failure(db,unit,'agent_model_unavailable');settle_blocked(db,row['version_id'])
            self.assertEqual(reopen_settled(db,row['version_id'],['agent_model_unavailable']),[str(row['id'])])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason'],comparison['status']),('pending',None,'pending'))
            # It gets fresh work, not the settled run's finished work (production 2026-11-01).
            engine.admit_fresh(db,row['version_id'])
            fresh=db.execute("SELECT * FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(str(row['id']),)).fetchone()
            self.assertIsNotNone(fresh);self.assertNotEqual(str(fresh['id']),str(work['id']))
            self.assertFalse(db.execute('SELECT bool_or(ready) r FROM facts WHERE id=ANY(%s::uuid[])',(list(comparison['input_fact_ids']),)).fetchone()['r'])
            self.assertEqual(reopen_settled(db,row['version_id'],['agent_model_unavailable']),[])

    @SETTLE
    def test_a_sign_in_or_routing_change_reopens_work_settled_for_lack_of_a_route(self):
        identifier,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(identifier)
        with connect() as db:
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s',(POLICY,root['version_id']))
            db.execute('DELETE FROM routing_epoch')
            self.assertEqual(reopen_on_routing_change(db),[])
            unit=db.execute('SELECT * FROM units WHERE id=%s',(review['id'],)).fetchone()
            engine.recover_technical_failure(db,unit,'provider_routes_unavailable');settle_blocked(db,root['version_id'])
            self.assertEqual(db.execute('SELECT settled_reason FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['settled_reason'],'provider_routes_unavailable')
            # Nothing changed: nothing reopens, however often maintenance runs.
            self.assertEqual(reopen_on_routing_change(db),[])
            settings=db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration']
            settings.setdefault('routing',{}).setdefault('tasks',{})['fixture_task']={'primary':None,'fallbacks':[]}
            db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(settings),))
            # The class shares one database: other tests' roots settled for lack of a route are reopened too.
            self.assertIn(identifier,reopen_on_routing_change(db))
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'verifying')
            db.rollback()

    def test_an_active_comparison_without_work_settles_instead_of_waiting(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db:
            db.execute("UPDATE units SET receipt='{}',completed_at=now()-interval '1 hour' WHERE id=%s",(work['id'],))
            db.execute("UPDATE interpretation_units SET activated_at=now()-interval '1 hour' WHERE id=%s",(row['id'],))
            self.assertEqual(block_orphaned(db,row['version_id']),[str(row['id'])])
            settle_blocked(db,row['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual((current['state'],current['settled_reason']),('complete','active_without_work'))
            # Work that just finished, or is still open, is never treated as orphaned.
            other,_=self.comparison();open_work=self.next_work(str(other['id']))
            db.execute("UPDATE interpretation_units SET activated_at=now()-interval '1 hour' WHERE id=%s",(other['id'],))
            self.assertEqual(block_orphaned(db,other['version_id']),[])
            db.rollback()

    def test_other_waits_are_not_treated_as_model_rejection(self):
        row,packet=self.comparison();work=self.next_work(str(row['id']))
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work['id'],)).fetchone()
            self.assertFalse(engine.recover_technical_failure(db,unit,'subscription_rate_limited'))
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work['id'],)).fetchone()['receipt'])
