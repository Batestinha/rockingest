import copy
import unittest
from unittest.mock import patch

import httpx
from rockingest_engine import reader_pending_assessments as subject, reader_delivery as reader
from rockingest_engine import reader_delivery_capabilities as caps
from rockingest_engine.db import digest
from rockingest_engine.fact_revisions import wire_digest


def fixture_scope():
    url = 'https://example.org/sector'
    body = {'schema':subject.sector.SCHEMA,'complete':True,'holds':[],'originalSha256':'a'*64,
            'section':url,'pages':[{'url':url,'sha256':'b'*64,'links':[{'kind':'my_map','map':{'markers':[
                {'name':'Sector wall','kind':'place'},{'name':'Parking','kind':'parking'}]}}]}],
            'mapSha256':'c'*64,'images':[{'url':url+'/original.jpg','sha256':'d'*64,'pageUrls':[url]}]}
    return {**body,'evidenceSha256':digest(body)}


class PendingAssessments(unittest.TestCase):
    def test_complete_inventory_is_not_an_absence_and_roster_fails_closed(self):
        source=fixture_scope()
        refs=subject.roster(source)
        self.assertEqual({row['sha256'] for row in refs},{'b'*64,'c'*64,'d'*64})
        self.assertEqual(len(refs),len({row['id'] for row in refs}))
        changed=copy.deepcopy(source)
        changed['images'][0]['sha256']='e'*64
        self.assertIsNone(subject.roster(changed))
        changed['evidenceSha256']=digest({key:value for key,value in changed.items() if key!='evidenceSha256'})
        self.assertNotEqual(subject.roster(changed),refs)
        source['holds']=[{'code':'missing_image'}]
        source['evidenceSha256']=digest({key:value for key,value in source.items() if key!='evidenceSha256'})
        self.assertIsNone(subject.roster(source))

    def test_competing_or_named_location_requires_recovery_not_pending(self):
        source=fixture_scope()
        root={'fields':{'name':'The Route'}}
        cliff={'fields':{'name':'North cliff'}}
        sector={'fields':{'name':'Sector wall'}}
        self.assertTrue(subject.scope_locations(source,root,cliff,sector))
        markers=source['pages'][0]['links'][0]['map']['markers']
        markers.append({'name':'North cliff','kind':'place'})
        self.assertFalse(subject.scope_locations(source,root,cliff,sector))
        markers[-1]['name']='Unnamed other wall'
        self.assertFalse(subject.scope_locations(source,root,cliff,sector))

    def test_raw_kml_has_no_hidden_unlabelled_or_competing_geometry(self):
        begin=b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        end=b'</Document></kml>'
        point=b'<Placemark><name>Sector wall</name><Point><coordinates>-9,40</coordinates></Point></Placemark>'
        links=[{'map':{'markers':[{'name':'Sector wall','kind':'sector','point':[-9.0,40.0]}]}}]
        self.assertTrue(subject.raw_map_geometry(begin+point+end,links,'sector wall'))
        self.assertFalse(subject.raw_map_geometry(begin+point+b'<Placemark><Point><coordinates>-9,40</coordinates></Point></Placemark>'+end,links,'sector wall'))
        self.assertFalse(subject.raw_map_geometry(begin+point+b'<Placemark><name>Cliff North</name><Point><coordinates>-8,40</coordinates></Point></Placemark>'+end,links,'sector wall'))
        self.assertFalse(subject.raw_map_geometry(begin+point+b'<Placemark><name>Unknown contour</name><Polygon /></Placemark>'+end,links,'sector wall'))

    def test_fresh_caps_and_exact_retained_binding_not_generic_pending(self):
        refs=subject.roster(fixture_scope())
        statement={'element':'location','key':'loc','status':'PENDING','sourceAssessment':{'originalsSha256':wire_digest(refs)}}
        root={'id':'climb','fields':{'climb':{'processing':[statement]}}}
        delivery={'climbId':'climb','records':[root],'assembly':{'rulesVersion':9}}
        current={'readerDelivery':{'assessments':[{'statement':copy.deepcopy(statement),'originals':refs}]}}
        self.assertEqual(reader.pending_assessment_bindings(current,delivery)[0]['originals'],refs)
        self.assertEqual(caps.flags_of(delivery),{'pendingSourceAssessments'})
        root['fields']['climb']['processing'][0]['sourceAssessment']['originalsSha256']='0'*64
        with self.assertRaises(ValueError):
            reader.pending_assessment_bindings(current,delivery)
        data={'contract':caps.CONTRACT,'rulesVersion':9,**{k:False for k in caps.FLAGS},caps.ASSESSMENT_FLAG:True}
        with httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=data))) as client:
            self.assertEqual(caps.read(client,'https://owner.example',{'authorization':'Bearer fixture'}),{caps.ASSESSMENT_FLAG})
            with patch.object(caps,'installed_rules',return_value=8):
                with self.assertRaises(ValueError):
                    caps.before_send(client,'https://owner.example',{'authorization':'Bearer fixture'},delivery)
