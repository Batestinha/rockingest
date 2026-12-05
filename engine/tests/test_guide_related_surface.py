from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from PIL import Image

from rockingest_engine import guide_related_surface as source,guide_proposal_broker as broker
from rockingest_guide_observer import related_surface as profile,proposal_protocol as protocol,website_assessment as web


def manifest():
    def item(n,role,kind):
        return {'id':str(n)*64,'kind':kind,'role':role}
    originals=[item(1,profile.PRIMARY,web.IMAGE),item(2,profile.PEER,web.IMAGE),
               item(3,profile.PRIMARY_TEXT,web.TEXT),item(4,profile.PEER_TEXT,web.TEXT),
               item(5,profile.TABLE,web.TEXT),item(6,profile.TABLE,web.TEXT),
               item(7,profile.CANDIDATE_TEXT,web.TEXT),item(8,profile.CANDIDATE,web.IMAGE),
               item(9,profile.CANDIDATE_TEXT,web.TEXT),item('a',profile.CANDIDATE,web.IMAGE)]
    proof={'photos':[{'role':i['role'],'evidenceId':i['id']} for i in originals if i['kind']==web.IMAGE],
           'tables':[{'evidenceId':i['id']} for i in originals if i['role']==profile.TABLE],
           'primaryCaptionEvidenceId':'3'*64,'peerCaptionEvidenceId':'4'*64,
           'candidates':[{'candidateId':'b'*64,'citationEvidenceId':'7'*64,'photoEvidenceIds':['8'*64]},
                         {'candidateId':'c'*64,'citationEvidenceId':'9'*64,'photoEvidenceIds':['a'*64]}]}
    return {'sourceProof':proof,'originals':originals,'scopeSha256':'e'*64}


class RelatedSurfaceProfileTests(unittest.TestCase):
    def test_conclusion_requires_comparison_not_parent_authority(self):
        m=manifest(); refs=[r['id'] for r in m['originals']]
        answer={'decision':'propose','candidateId':'b'*64,'reason':'same_distinct_natural_surface','evidenceIds':refs}
        observed,check=profile.audit({},answer,m)
        self.assertIsNotNone(observed)
        self.assertEqual(check['ownerDisposition'],'refused')
        self.assertTrue(check['physicalParentPending'])
        self.assertTrue(check['independentReviewRequired'])
        self.assertFalse(check['linePending'])
        for fault in ({**answer,'candidateId':'d'*64},{**answer,'evidenceIds':refs[:-1]},
                      {**answer,'evidenceIds':refs[1:]},{**answer,'candidateId':[]},
                      {**answer,'reason':'competing_features'},{**answer,'evidenceIds':refs+['d'*64]}):
            self.assertIsNone(profile.audit({},fault,m)[0])
        abstain={'decision':'abstain','candidateId':'','reason':'competing_features','evidenceIds':refs[:2]}
        self.assertEqual(profile.audit({},abstain,m)[0]['decision'],'abstain')
        self.assertIsNone(profile.audit({},dict(abstain,candidateId='b'*64),m)[0])

    def test_field_canary_matches_actual_distinct_native_shape_and_has_distractor(self):
        route={'route':'a'*64,'provider':'openai','model':'fixture'}
        self.assertNotEqual(broker.profile_route(route,website_field=profile.FIELD)['route'],
                            broker.profile_route(route,website_field='websiteAnonymousFace')['route'])
        a,raw,first=broker.related_surface_canary_fixture('873421')
        b,raw2,second=broker.related_surface_canary_fixture('873420')
        self.assertNotEqual(first['candidateId'],second['candidateId'])
        self.assertNotEqual(sha256(raw).digest(),sha256(raw2).digest())
        self.assertNotIn('873421',a);self.assertNotIn('873420',b)
        self.assertTrue(broker.related_surface_canary_matches(first,first))
        self.assertFalse(broker.related_surface_canary_matches(second,first))
        self.assertFalse(broker.related_surface_canary_matches(dict(first,evidenceIds=first['evidenceIds'][:-1]),first))
        with Image.open(BytesIO(raw)) as image:
            self.assertEqual(image.size,(940,680))
            image.verify()
        self.assertEqual(web.schema(profile.FIELD),profile.SCHEMA)

    def test_registration_values_deduplicated_and_current(self):
        pts=[[i/100,.5] for i in range(30)]
        reg={'inliers':30,'correspondences':31,'inlierFraction':.9677,'sourceRouteInlierHullFraction':.6,
             'p90ResidualPixels':1.2,'targetFrame':[150,300],'sourceInlierPoints':pts,'targetInlierPoints':pts}
        peer={'sourcePixels':[150,300]}
        self.assertTrue(source.registration_valid(reg,peer))
        for m in (dict(reg,targetFrame=[300,150]),dict(reg,sourceInlierPoints=[pts[0]]*30),
                  dict(reg,sourceRouteInlierHullFraction=.08),dict(reg,p90ResidualPixels=float('nan')),dict(reg,inlierFraction='x')):
            self.assertFalse(source.registration_valid(m,peer))
        with patch.dict(environ,{source.ENV:'disabled'}):
            self.assertEqual(source.packets(None,{},None,None,[],[]),[])

    @unittest.skipUnless(environ.get('ROCKINGEST_RELATED_SURFACE_PACKET_EVIDENCE'),'retained source packet replay required')
    def test_read_only_manifest_and_replay_identity_from_originals(self):
        doc=json.loads(Path(environ['ROCKINGEST_RELATED_SURFACE_PACKET_EVIDENCE']).read_text())
        m=doc['manifest'];item=doc['item'];self.assertEqual(item['field'],profile.FIELD)
        ids={r['id'] for r in m['originals']};self.assertEqual(len(ids),12)
        self.assertEqual(len(m['sourceProof']['candidates']),2)
        self.assertEqual(len(m['sourceProof']['tables']),2)
        refs=[r for r in doc['referenceRoster'] if r['role']!='inspectionScope']
        self.assertEqual(ids,{r['id'] for r in refs})
        self.assertEqual(sum(r['role']==profile.CANDIDATE for r in refs),4)
        case={k:item[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place','slot')}
        case.update(kind='held',targetKey=item['key'],page=None,panelId=None,
                    holdCode='website_related_surface_identity_review_pending',
                    sourceLocation={'captureItemKey':item['key'],'accountingKey':item['questionKey']})
        wire=[{'itemKey':item['key'],'evidenceId':r['id']} for r in doc['referenceRoster']]
        key=protocol.proposal_key(case,wire)
        copy={**case,'inventoryId':'00000000-0000-4000-8000-000000000022'}
        self.assertEqual(protocol.proposal_key(copy,wire),key)
        self.assertNotEqual(protocol.proposal_key(dict(case,field='websiteAnonymousFace'),wire),key)
