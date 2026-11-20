import unittest
from rockingest_engine.climb_preparation import assessment_ids
from rockingest_engine.climb_topos import groups, key


class PreparationTests(unittest.TestCase):
    def approach(self, id, exposure, steepness, distance):
        return {'id': id, 'fields': {'approachClassification': {'assessmentId': 'assessment-'+id,
            'exposure': {'rating': exposure}, 'steepness': {'rating': steepness}, 'distance': {'metres': distance}}, 'media': []}}

    def test_a_classification_delivered_before_rules_6_still_names_its_assessment(self):
        # Rules 6: Rockingest no longer rates or ranks approaches (the owner derives both); a record that still
        # carries an older classification keeps its assessment in the delivery's assessment ids.
        rows=[self.approach('a','HIGH','GENTLE',50), self.approach('b','LOW','MODERATE',500)]
        self.assertEqual(len(assessment_ids(rows)),2)

    def test_the_producer_ranking_is_gone(self):
        from rockingest_engine import climb_preparation
        self.assertFalse(hasattr(climb_preparation, 'rank_approaches'))

    def test_shared_photo_is_one_cleanup_job_with_every_climbs_line(self):
        rows=[{'assetId':'same-photo','kind':'PHOTO','subjectId':s,'sourcePages':[3], 'photographEstablished':True,
               'drawings':[{'points':[{'x':.1,'y':.8},{'x':.2,'y':.1}], 'label':s}]} for s in ['b','a']]
        first=groups(rows)['same-photo'];second=groups(list(reversed(rows)))['same-photo']
        self.assertEqual(first,second);self.assertEqual(first['subjects'],['a','b']);self.assertEqual(len(first['lines']),2)
        self.assertEqual(key('same-photo',first['lines']),key('same-photo',second['lines']))
        self.assertNotEqual(key('same-photo',first['lines']),key('same-photo',first['lines'][:1]))
        self.assertEqual(groups([{'unavailable':True}]),{})


if __name__=='__main__':unittest.main()
