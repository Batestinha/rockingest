import copy
import unittest

from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.inventory_visual_review import original_input


class InventoryVisualReviewTests(unittest.TestCase):
    def setUp(self):
        original = {'pages': [{'pageNumber': 3, 'image': True}, {'pageNumber': 2, 'image': False},
                              {'pageNumber': 1, 'image': True}], 'readings': [{'grade': None}]}
        self.read = {'inventoryInput': original, 'inputSha256': wire_digest(original)}
        self.verify = copy.deepcopy(self.read)
        self.images = {1: '1' * 64, 3: '3' * 64}

    def test_restores_only_missing_images_in_page_order(self):
        result = original_input(self.read, self.verify, self.images)
        self.assertEqual(result.pop('originalImages'),
                         [{'pageNumber': 1, 'sha256': '1' * 64}, {'pageNumber': 3, 'sha256': '3' * 64}])
        self.assertEqual(result, self.read['inventoryInput'])
        self.assertNotIn('originalImages', self.read['inventoryInput'])

    def test_refuses_changed_or_previously_attached_input(self):
        for reason in ('independent verifier input differs', 'both hashes stale', 'already attached'):
            with self.subTest(reason=reason):
                read, verify = copy.deepcopy((self.read, self.verify))
                if reason == 'independent verifier input differs':
                    verify['inventoryInput']['readings'][0]['grade'] = '6a'
                elif reason == 'both hashes stale':
                    read['inputSha256'] = verify['inputSha256'] = '0' * 64
                else:
                    read['inventoryInput']['originalImages'] = [{'pageNumber': 1, 'sha256': '1' * 64}]
                with self.assertRaisesRegex(ValueError, 'legacy_inventory_input_invalid'):
                    original_input(read, verify, self.images)

    def test_refuses_missing_extra_or_wrong_digest_page_evidence(self):
        for pages in ({1: '1' * 64}, {**self.images, 2: '2' * 64}, {**self.images, 3: None}):
            with self.subTest(pages=pages), self.assertRaisesRegex(ValueError, 'originals_missing'):
                original_input(self.read, self.verify, pages)
