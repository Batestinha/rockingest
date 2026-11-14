import unittest
from rockingest_engine.climb_preparation import rank_approaches, assessment_ids
from rockingest_engine.climb_topos import groups, key


class PreparationTests(unittest.TestCase):
    def approach(self, id, exposure, steepness, distance):
        return {'id': id, 'fields': {'approachClassification': {'assessmentId': 'assessment-'+id,
            'exposure': {'rating': exposure}, 'steepness': {'rating': steepness}, 'distance': {'metres': distance}}, 'media': []}}

    def test_preference_compares_exposure_then_steepness_then_distance_and_retains_unknown(self):
        rows=[self.approach('short-exposed','HIGH','GENTLE',50), self.approach('longer-low','LOW','MODERATE',500),
              self.approach('unknown','UNKNOWN','UNKNOWN',None)]
        rank_approaches(rows)
        self.assertTrue(rows[1]['fields']['approachPreference']['preferred'])
        self.assertEqual([r['fields']['approachPreference']['tier'] for r in rows],[2,1,3])
        self.assertTrue(all(r['fields']['approachClassification']['preference']['uncertain'] for r in rows))
        self.assertEqual(len(assessment_ids(rows)),3)

    def test_shared_photo_is_one_cleanup_job_with_every_climbs_line(self):
        rows=[{'assetId':'same-photo','kind':'PHOTO','subjectId':s,'sourcePages':[3], 'photographEstablished':True,
               'drawings':[{'points':[{'x':.1,'y':.8},{'x':.2,'y':.1}], 'label':s}]} for s in ['b','a']]
        first=groups(rows)['same-photo'];second=groups(list(reversed(rows)))['same-photo']
        self.assertEqual(first,second);self.assertEqual(first['subjects'],['a','b']);self.assertEqual(len(first['lines']),2)
        self.assertEqual(key('same-photo',first['lines']),key('same-photo',second['lines']))
        self.assertNotEqual(key('same-photo',first['lines']),key('same-photo',first['lines'][:1]))
        self.assertEqual(groups([{'unavailable':True}]),{})


if __name__=='__main__':unittest.main()
