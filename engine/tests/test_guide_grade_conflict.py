"""Comparative grade review is not a grade conversion or a publication offer."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from fastapi import HTTPException
from rockingest_engine import guide_grade_conflict as producer, guide_capture_coverage as capture
from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import grade_conflict as grade, grade_conflict_study as study, proposal_protocol as protocol, website_assessment as website


def response(manifest):
    return {'decision':'abstain','reason':'source_conflict','provisionalEvidenceId':None,
            'observations':[{k:r[k] for k in ('evidenceId','name','number','literal')}
                            for r in manifest['sourceProof']['readings']]}


class NativeShape(TestCase):
    def test_five_requested_literals_and_unresolved_precedence(self):
        ids=[letter*64 for letter in 'abcde']
        manifest={'scopeSha256':'f'*64,'sourceProof':{'acceptedOwner':{},'readings':[
            {'evidenceId':i,'number':'20','name':'Invented','literal':v} for i,v in zip(ids,['6a']*4+['6b?'],strict=True)]}}
        answer=response(manifest)
        result,checks=grade.audit({},answer,manifest)
        self.assertEqual(result,answer)
        self.assertEqual(checks['subtitle'],'in conflict')
        self.assertEqual(checks['literalExtraction'],'complete')
        self.assertEqual(checks['sourcePrecedence'],'unresolved')
        self.assertIsNone(checks['effectiveGrade'])
        self.assertEqual(checks['ownerDisposition'],'refused')
        for update in ({'literal':'6b'}, {'number':'21'}, {'name':'Another'}, {'evidenceId':'0'*64}):
            invalid=deepcopy(answer);invalid['observations'][-1].update(update)
            self.assertIsNone(grade.audit({},invalid,manifest)[0],update)
        unknown=deepcopy(answer);unknown['observations'][-1]['literal']=None;unknown['reason']='source_unreadable'
        self.assertEqual(grade.audit({},unknown,manifest)[1]['literalExtraction'],'partial')
        choice=deepcopy(answer);choice.update(decision='propose',reason='provisional_source_reading',provisionalEvidenceId=ids[4])
        self.assertEqual(grade.audit({},choice,manifest)[1]['ownerDisposition'],'refused')
        choice['effectiveGrade']='6b'
        self.assertIsNone(grade.audit({},choice,manifest)[0])

    def test_random_visual_canary_rejects_collapsed_or_guessed_answers(self):
        prompt,pixels,expected=broker.grade_conflict_canary_fixture('931027')
        self.assertNotIn('931027',prompt)
        self.assertEqual(len(expected['observations']),5)
        self.assertGreater(len(pixels),500)
        self.assertTrue(broker.grade_conflict_canary_matches(expected,expected))
        incorrect=deepcopy(expected);incorrect['observations'][-1]['literal']='5c'
        self.assertFalse(broker.grade_conflict_canary_matches(incorrect,expected))
        incorrect=deepcopy(expected);incorrect['observations'].pop()
        self.assertFalse(broker.grade_conflict_canary_matches(incorrect,expected))


    def test_diagnostic_is_bounded_synthetic_and_reports_exact_difference(self):
        _,_,expected=broker.grade_conflict_canary_fixture('931027')
        answer=deepcopy(expected)
        answer['observations'][-1]['literal']+=';'
        answer['observations'][0]['name']='untrusted private content'
        answer['observations'][1]['evidenceId']='untrusted provider identifier'
        answer['observations'].append({'evidenceId':answer['observations'][2]['evidenceId'],'number':'999999',
                                       'name':'untrusted extra','literal':'x'})
        diagnostic=broker.grade_conflict_canary_diagnostics(answer,expected)
        self.assertEqual(diagnostic['actualObservationCount'],6)
        self.assertEqual(diagnostic['unknownEvidenceCount'],1)
        self.assertEqual(diagnostic['readings'][0]['fields']['name']['status'],'different')
        self.assertEqual(diagnostic['readings'][1]['observationCount'],0)
        self.assertEqual(diagnostic['readings'][2]['observationCount'],2)
        self.assertEqual(diagnostic['readings'][-1]['fields']['literal']['status'],'extra_print_delimiter')
        self.assertNotIn('untrusted',json.dumps(diagnostic))
        self.assertNotIn('999999',json.dumps(diagnostic))
        self.assertFalse(broker.grade_conflict_canary_matches(answer,expected))

    def test_legacy_profile_fingerprint_retained_and_failed_canary_diagnostic_is_durable(self):
        from contextlib import closing
        from test_guide_proposal_broker import ProposalBroker
        test=ProposalBroker('test_anonymous_face_native_requires_own_canary_and_never_issues_mark')
        test.setUp();self.addCleanup(test.doCleanups)
        actual={'route':'24d82deb538cdb4478ffcac1d8bb33b6e0683c9de63284748b9f087ead02942d',
                'provider':'openai','model':'gpt-6.1-sol'}
        # Actual v1 route witness, no credentials or native output.
        self.assertEqual(broker.grade_conflict_legacy_profile(actual),
                         '2ae6767381037155398b5017046a702b0111ac383676a224933de728fbfd31ae')
        self.assertNotEqual(broker.profile_route(actual,website_field=grade.FIELD)['route'],
                            broker.grade_conflict_legacy_profile(actual))
        fixture=broker.grade_conflict_canary_fixture
        expected=[]
        def challenge(nonce):
            value=fixture(nonce);expected.append(value[2]);return value
        calls=[]
        def native(*args):
            calls.append(1)
            answer=deepcopy(expected[-1]);answer['observations'][-1]['literal']+=';'
            return protocol.canonical(answer).decode(),{}
        with (closing(broker.db_state(test.config)) as db,patch.object(broker,'native',side_effect=native),
              patch.object(broker,'grade_conflict_canary_fixture',side_effect=challenge)):
            route=broker.routing(broker.commissioned(test.config,broker.time()),'0'*64)[0]
            old=broker.grade_conflict_legacy_profile(route);now=int(broker.time())
            with db:db.execute('INSERT INTO route_wait VALUES(?,?)',(old,now+3600))
            with self.assertRaises(broker.Refusal) as held:
                broker.canary(db,test.config,'commissioning',route,website_field=grade.FIELD)
            self.assertEqual(held.exception.reason,'proposal_grade_conflict_route_cooldown')
            self.assertEqual(calls,[])
            with db:db.execute('UPDATE route_wait SET next_at=? WHERE route=?',(now-1,old))
            with self.assertRaises(broker.Refusal) as rejected:
                broker.canary(db,test.config,'commissioning',route,website_field=grade.FIELD)
            self.assertEqual(rejected.exception.reason,'proposal_website_assessment_canary_failed')
            row=db.execute('SELECT receipt FROM calls').fetchone()
            value=json.loads(row['receipt'])
            self.assertEqual(value['outcome'],'canary_failed');self.assertFalse(value['visionAndStructured'])
            self.assertEqual(value['canaryDiagnostics']['readings'][-1]['fields']['literal']['status'],'extra_print_delimiter')
            self.assertTrue(protocol.checksum(value['nativeResponseSha256']))
            self.assertEqual(db.execute('SELECT count(*) FROM canaries').fetchone()[0],0)
            with self.assertRaises(broker.Refusal):
                broker.canary(db,test.config,'commissioning',route,website_field=grade.FIELD)
            self.assertEqual(len(calls),1)


class Header(dict):
    def get_content_type(self):return self['mime']


class RetainedSource(TestCase):
    def test_originals_and_acknowledged_receipts(self):
        original=os.environ.get('ROCKINGEST_GRADE_CONFLICT_ARCHIVE')
        entries=os.environ.get('ROCKINGEST_GRADE_CONFLICT_INVENTORY')
        acknowledged=os.environ.get('ROCKINGEST_GRADE_CONFLICT_ACCEPTED')
        if not all((original,entries,acknowledged)):
            self.skipTest('optional immutable original, inventory and acknowledgement artifacts')
        archive=Path(original);source=json.loads(Path(entries).read_bytes());cases=json.loads(Path(acknowledged).read_bytes())['cases']
        sha=sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(sha,cases[0]['sourceSha256'])
        section=cases[0]['conflict']['source']['sourceUrl']
        edition={'id':source['editionId'],'source_id':source['sourceId'],'sha256':sha,'original_blob':sha,'media_type':'application/zip'}
        found=capture.website_capture(edition['id'],section,str(archive),0,sha,(),False)
        inventory=source['inventoryId'];rows=[r.get('row',r) for r in source['entries']]
        # Earlier extended inventory is a separately labeled regression
        # control; only a current ordinary inventory may provide the live hold.
        historical_control=os.environ.get('ROCKINGEST_GRADE_CONFLICT_HISTORICAL_CONTROL')=='1'
        case_by_number={c['number']:c for c in cases}
        row_by_number={r['number']:r for r in rows}
        roots={}
        for c in cases:
            r=row_by_number[c['number']]
            if historical_control:
                r['sourceHolds']=[c['conflict']]
            else:
                self.assertIn(c['conflict'],r['sourceHolds'])
            o=c['receipt']
            roots[o['climbId']]={'root':c['rootInput'],'climb_id':o['climbId'],'revision':o['revision'],
                                'revision_id':o['revisionId'],'payload_sha256':o['payloadSha256']}
        with patch('rockingest_engine.blobs.path',return_value=archive),patch.object(producer.guide_review_output,'records',return_value=roots):
            packets=producer.packets(None,edition,inventory,section,found,list(row_by_number[n] for n in case_by_number))
            self.assertEqual(len(packets),len(cases))
            self.assertEqual(packets,producer.packets(None,edition,inventory,section,list(reversed(found)),
                                                list(reversed([row_by_number[n] for n in case_by_number]))))
            payload={}
            items=[]
            for item,specs,manifest in packets:
                item['evidence']=[]
                for s in specs:
                    s={**s,'id':protocol.digest([item['key'],s])}
                    raw,mime,digest=producer.read(None,edition,inventory,section,item['key'],s,rows,found)
                    headers=Header({'mime':mime,'X-Evidence-Edition-Sha256':sha,'X-Evidence-Source-Sha256':digest,
                                     'X-Evidence-Role':s['role'],'X-Evidence-Representation':s['kind'],
                                     'X-Evidence-Sha256':sha256(raw).hexdigest(),'X-Evidence-Page':'0'})
                    payload[s['id']]=(raw,headers)
                    item['evidence'].append({**s,'capability':'test.'+'a'*64})
                items.append(item)
                self.assertEqual(len(item['evidence']),10)
                self.assertEqual(len(manifest['sourceProof']['readings']),5)
                self.assertEqual(grade.audit({},response(manifest),manifest)[1]['literalReadingsMatched'],5)
                stale=deepcopy(rows)
                wrong=next(r for r in stale if r['subjectId']==item['sourceSubjectId'])
                next(h for h in wrong['sourceHolds'] if h['code']==grade.HOLD)['sourcePixelBox'][0]+=1
                with self.assertRaises(HTTPException):
                    producer.read(None,edition,inventory,section,item['key'],
                                  {k:v for k,v in item['evidence'][0].items() if k!='capability'},stale,found)
            class Feed:
                def page(self,*args):
                    return {'sourceId':edition['source_id'],'editionId':edition['id'],'inventoryId':inventory,
                            'originalSha256':sha,'section':section,'total':len(items),'nextOffset':None,
                            'snapshot':'a'*64,'items':items}
                def evidence(self,source,edition,inventory,item,ref,snapshot,cap):
                    return payload[ref]
            case,refs,plan=study.request(Feed(),edition['source_id'],edition['id'],inventory)
            self.assertEqual(plan['eligiblePackets'],len(cases))
            self.assertEqual(plan['key'],protocol.proposal_key(case,refs))
            self.assertNotIn('capability',json.dumps(plan))
            self.assertEqual(plan['sourceProof']['acceptedOwner']['recordId'],packets[0][0]['climbId'])
            self.assertEqual(plan['coverageSnapshot'],'a'*64)
            self.assertNotEqual(plan['scopeSha256'],plan['coverageSnapshot'])
            print('\nRetained source control: cases',len(cases),'stable first',case['number'],plan['key'])
            # Exercise the ordinary authenticated HTTP broker (its native
            # transport is a deterministic test double, not evidence of inference).
            from contextlib import closing
            from rockingest_engine import guide_literal_offer
            from test_guide_proposal_broker import ProposalBroker
            test=ProposalBroker('test_anonymous_face_native_requires_own_canary_and_never_issues_mark')
            test.setUp();self.addCleanup(test.doCleanups)
            first_manifest=packets[0][2]
            calls=[];generated=[];changed=False
            fixture=broker.grade_conflict_canary_fixture
            def canary(nonce):
                value=fixture(nonce);generated.append(value[2]);return value
            def native(route,prompt,schema,images,config,identifier):
                self.assertEqual(schema,grade.SCHEMA)
                if len(images)==1:
                    calls.append('canary');return protocol.canonical(generated[-1]).decode(),{}
                self.assertEqual(len(images),3)
                self.assertNotIn(first_manifest['sourceProof']['historical']['cropSha256'],prompt)
                self.assertNotIn(next(r['quote'] for r in first_manifest['sourceProof']['readings'] if r['role']==grade.HIST_CROP),prompt)
                calls.append('proposal');return protocol.canonical(response(first_manifest)).decode(),{}
            def reopen(source,edition,inventory,item,ref,snapshot,cap):
                data,headers=payload[ref]
                return data,Header({**headers,'X-Evidence-Role':'changed' if changed else headers['X-Evidence-Role']})
            body={'contract':protocol.CONTRACT,'case':case,'evidence':refs}
            with (patch.object(broker.Feed.return_value,'evidence',side_effect=reopen),
                  patch.object(broker,'native',side_effect=native),patch.object(broker,'grade_conflict_canary_fixture',side_effect=canary),
                  patch.object(guide_literal_offer,'from_receipt',side_effect=AssertionError('owner offer entered'))):
                refused=test.post(body)
                self.assertEqual(refused.status_code,503,refused.text)
                self.assertEqual(calls,[])
                with closing(broker.db_state(test.config)) as db:
                    route=broker.routing(broker.commissioned(test.config,broker.time()),'0'*64)[0]
                    broker.canary(db,test.config,'commissioning',route,website_field=grade.FIELD)
                accepted=test.post(body)
                self.assertEqual(accepted.status_code,200,accepted.text)
                receipt=accepted.json();self.assertEqual(receipt['status'],'website_assessment_observed',receipt)
                self.assertEqual(receipt['checks']['ownerDisposition'],'refused')
                self.assertEqual(test.post(body).json(),receipt)
                changed=True
                self.assertEqual(test.post(body).json()['status'],'evidence_changed_before_replay')
                self.assertEqual(calls,['canary','proposal'])
