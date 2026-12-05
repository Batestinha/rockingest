import unittest
from rockingest_guide_observer import engineering_triage


class DownstreamOwnerRefusal(unittest.TestCase):
    def test_owner_verification_is_not_a_reader_engineering_job(self):
        seen={'issue':{'code':'approach_valhalla_verification_required','kind':'ownerDelivery',
                       'detail':{'reason':'geometry_mismatch'}},
              'sourceId':'source','editionId':'edition','originalSha256':'a'*64,
              'section':'section','itemKey':'item','appearance':None,'evidence':[{'kind':'captured-dom'}]}
        result=engineering_triage.classify(seen,'application/zip','a'*64)
        self.assertEqual(result['status'],'owner_or_review_prerequisite')
        self.assertIsNone(result['capability']);self.assertIsNone(result['groupId'])


if __name__=='__main__':unittest.main()
