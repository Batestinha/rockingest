"""Original legends reach image work before new symbol features exist."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs,interpretation as engine,source_retrieval as retrieval
from rockingest_engine.db import canonical,connect,digest,uid


def anchor(identifier,text,kind='text',headings=()):
    return {'id':identifier,'kind':kind,'text':text,'pageId':identifier,'headings':list(headings)}


class LegendContextTests(unittest.TestCase):
    def packet(self):return {'targets':['photo'],'anchors':[anchor('photo','','image')],'identities':[]}

    def test_first_image_draft_gets_complete_original_legends_without_an_existing_symbol(self):
        packet=self.packet();before=copy.deepcopy(packet)
        legend=anchor('legend','An asterisk marks a fixed anchor, not its condition.',headings=['Legendas'])
        result=retrieval.legend_context(packet,[legend])
        self.assertIn(legend,result['anchors'])
        self.assertEqual(result['targets'],['photo'])
        self.assertEqual(result['legendSourceContext'],['legend'])
        self.assertEqual(packet,before)
        self.assertEqual(result,retrieval.legend_context(result,[legend]))

    def test_english_legend_heading_is_retrieval_context_without_claiming_applicability(self):
        result=retrieval.legend_context(self.packet(),[
            anchor('legend','Blue marks aid routes only in this edition.',headings=['Route legend']),
            anchor('other','Legendary routes in this area.',headings=['Legendary climbs'])])
        self.assertEqual(result['legendSourceContext'],['legend'])
        self.assertNotIn('other',[a['id'] for a in result['anchors']])
        self.assertNotIn('claims',result)

    def test_text_only_work_does_not_acquire_unrelated_image_legends(self):
        packet={'targets':['text'],'anchors':[anchor('text','Area access')]}
        self.assertEqual(retrieval.legend_context(packet,[anchor('legend','Red stars.',headings=['Legends'])]),packet)

    def test_bounded_context_preserves_cited_source_and_defers_whole_paragraphs(self):
        packet=self.packet();cited=anchor('cited','Complete original qualification. '*30)
        packet['anchors'].append(cited)
        legend=anchor('legend','A complete legend paragraph.',headings=['Legends'])
        result=retrieval.legend_context(packet,[legend],graph={'claims':[{'evidence':['cited']}]},maximum=100)
        self.assertIn(cited,result['anchors'])
        self.assertNotIn(legend,result['anchors'])
        self.assertEqual(result['legendContextDeferred'],['legend'])

    def test_uncited_context_cannot_crowd_out_the_original_legend(self):
        packet=self.packet();packet['anchors'].append(anchor('extra','Uncited background. '*100))
        legend=anchor('legend','A red asterisk marks a fixed anchor.',headings=['Legends'])
        result=retrieval.legend_context(packet,[legend],maximum=400)
        self.assertIn(legend,result['anchors'])
        self.assertNotIn('extra',[a['id'] for a in result['anchors']])
        self.assertEqual(result['legendContextDeferred'],[])
        self.assertEqual(result['targets'],packet['targets'])

    def test_a_legacy_legend_already_in_context_is_preserved_without_the_new_marker(self):
        packet=self.packet();legend=anchor('legend','The whole original legend.',headings=['Legends'])
        packet['anchors'] += [anchor('extra','Uncited background. '*100),legend]
        result=retrieval.legend_context(packet,[],maximum=400)
        self.assertIn(legend,result['anchors'])
        self.assertEqual(result['legendSourceContext'],['legend'])

    def test_later_ranked_retrieval_keeps_legend_text_and_primary_targets(self):
        packet=self.packet();legend=anchor('legend','Red asterisks mark fixed anchors.',headings=['Legends'])
        supplied=retrieval.legend_context(packet,[legend])
        result=retrieval.enrich(supplied,[anchor('other','A photograph of a wall. '*100)],maximum=400)
        self.assertIn(legend,result['anchors'])
        self.assertEqual(result['targets'],packet['targets'])


class LegendHandoffPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture

    def legacy(self):
        root,work,packet,graph=self.fixture(with_topo=True)
        for key in ('legendContextPolicy','legendSourceContext','legendContextDeferred'):packet.pop(key,None)
        paragraph={'id':'global-original-legend','kind':'text','text':'Red asterisks identify fixed anchors, without specifying their condition.',
                   'headings':['Legends'],'pageId':packet['anchors'][0]['pageId'],'sourceSha256':digest('global-original-legend')}
        with connect() as db:
            blob=blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blob,root))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',to_jsonb(%s::text)) WHERE id=%s",(blob,work))
            db.execute("INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,'text',%s)",
                       (paragraph['id'],root,paragraph['pageId'],digest(paragraph),Jsonb(paragraph)))
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        return root,unit,packet,graph,paragraph

    def test_normal_unpaid_handoff_supplies_legend_to_first_native_call_without_creating_checks(self):
        root,unit,packet,graph,paragraph=self.legacy()
        with connect() as db:
            changed=engine.refresh_pending_handoffs(db,unit['version_id'],unit_id=unit['id'])
            following=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(unit['id'])],)).fetchone()
            old=db.execute('SELECT * FROM units WHERE id=%s',(unit['id'],)).fetchone()
            self.assertEqual(old['input'],unit['input'])
            self.assertFalse(old['receipt']['acceptedCoverage'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',(root,)).fetchone()['n'],0)
        with patch('rockingest_engine.provider.invoke',return_value={'output':graph,'provider':{'attemptId':uid()}}) as provider:
            engine.perform(following,{'configuration':{}})
        source=provider.call_args.kwargs['structured_input']['source']
        self.assertEqual(source['targets'],packet['targets'])
        self.assertEqual(next(a['text'] for a in source['anchors'] if a['id']==paragraph['id']),paragraph['text'])

    def test_a_paid_attempt_retains_its_exact_original_input(self):
        root,unit,packet,graph,paragraph=self.legacy()
        with connect() as db:
            db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                reasoning_settings,prompt_sha256,state,selection) VALUES(%s,%s,0,'topo_extraction',%s,'openai','fixture',1,'{}',%s,'failed','{}')""",
                (uid(),unit['id'],uid(),digest('paid-legend-handoff-fixture')))
            self.assertEqual(engine.refresh_pending_handoffs(db,unit['version_id'],unit_id=unit['id']),{})
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(unit['id'],)).fetchone()['input'],unit['input'])
