import copy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import MagicMock, Mock, patch

from rockingest_engine import source_map_figures as figures, source_maps
from rockingest_engine.db import digest


def context():
    return {'stage': figures.STAGE, 'recipe': figures.RECIPE, 'targetPdfPage': 8,
        'pages': [{'id': f'p{n}', 'number': n, 'image_blob': f'image-{n}', 'sha256': f'sha-{n}',
                   'width': 1000, 'height': 1400} for n in (7, 8, 9)],
        'owners': [{'ref': 'area', 'kind': 'area', 'name': 'Forest', 'path': ['forest'], 'entityKeys': ['A']},
                   {'ref': 'sector', 'kind': 'sector', 'name': 'Ridge', 'path': ['forest', 'ridge'],
                    'entityKeys': ['S', 'S-duplicate']}]}


def reading():
    return {'pages': [{'pdfPage': n, 'inspected': True, 'complete': True, 'evidence': 'Every map is accounted for.'} for n in (7, 8, 9)],
            'figures': [{'targetPdfPage': 8, 'ownerRefs': ['sector'], 'ownershipConfidence': .99,
                'ownershipEvidence': 'Ridge title and its boulder names cover this detailed sector drawing.',
                'map': {'classification': 'SPLIT', 'confidence': .99, 'targetPrintedPage': 160,
                    'facingPage': 9, 'facingPrintedPage': 161, 'targetMapBox': [.03, .1, .97, .8],
                    'facingMapBox': [0, .1, .98, .8], 'gutterContact': True, 'continuesDrawing': True,
                    'facingHasMapContent': True, 'continuity': 'The dashed approach and two cliff outlines meet at the join.',
                    'evidence': 'The same drawing continues left to right.'}}]}


def wanted_and_rows(value=None):
    ctx = context()
    wanted = [{'key': 'inventory-8', 'input': ctx},
              {'key': 'inventory-9', 'input': {**ctx, 'targetPdfPage': 9}}]
    rows = {'inventory-8': {'input': ctx, 'receipt': {'reading': reading() if value is None else value}}}
    return wanted, rows


class InventoryEvidenceTests(unittest.TestCase):
    def test_confirmed_book_pair_does_not_require_an_invented_cartographic_join(self):
        value = reading()
        value['figures'][0]['map'].update(classification='FACING_PAGES', continuesDrawing=False,
            gutterContact=False, targetMapBox=[.05, .1, .9, .8], facingMapBox=[.05, .1, .9, .8],
            continuity='Complete facing originals; exact geographical continuity is uncertain.')
        result = figures.assess(context(), value)
        self.assertTrue(result['targetComplete'])
        self.assertEqual(result['figures'][0]['spread']['pages'], [8, 9])
        self.assertFalse(result['figures'][0]['spread']['geographicContinuityProven'])
        for changes in ({'facingPrintedPage': 162}, {'targetPrintedPage': None}, {'facingPage': 10},
                        {'facingHasMapContent': False}, {'continuesDrawing': True}):
            bad = copy.deepcopy(value); bad['figures'][0]['map'].update(changes)
            self.assertFalse(figures.assess(context(), bad)['targetComplete'], changes)

    def test_sector_spread_belongs_to_sector_aliases_and_never_the_area(self):
        wanted, rows = wanted_and_rows()
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            result = figures.classified(Mock(), 'version')
        self.assertEqual(set(result), {'S', 'S-duplicate'})
        chosen = result['S'][0]
        self.assertEqual(chosen['spread']['pages'], [8, 9])
        self.assertEqual(chosen['spread']['printedPages'], [160, 161])
        self.assertEqual(source_maps.citation('Guide', chosen), 'Guide, pp. 160–161 (original guide map)')

    def test_a_second_half_without_any_markers_is_complete_and_needs_no_second_call(self):
        wanted, rows = wanted_and_rows()
        status = figures.state(wanted, rows)
        self.assertEqual(status['complete'], {7, 8, 9})
        self.assertEqual(status['pending'], [])
        self.assertFalse(status['unsettled'])
        chosen = status['readings'][0][1]['figures'][0]
        self.assertEqual(chosen['markers'], 0)
        crop = source_maps.spread_crop([8, 9], {8: (1000, 1400), 9: (1000, 1400)}, chosen['spread']['crops'])
        self.assertEqual(crop, [.015, .1, .975, .8])

    def test_area_overview_does_not_get_assigned_to_each_sector_it_locates(self):
        value = reading()
        figure = value['figures'][0]
        figure['ownerRefs'] = ['area']
        figure['map'].update(classification='WHOLE', targetPrintedPage=156, facingPage=None, facingPrintedPage=None,
                             facingMapBox=None, continuesDrawing=False, targetMapBox=[.05, .1, .9, .8])
        wanted, rows = wanted_and_rows(value)
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            result = figures.classified(Mock(), 'version')
        self.assertEqual(set(result), {'A'})

    def test_parent_and_child_assignment_and_unknown_owners_are_rejected(self):
        for claims, reason in ((['area', 'sector'], 'parent_and_child_owners'), (['invented'], 'unknown_owner')):
            value = reading(); value['figures'][0]['ownerRefs'] = claims
            result = figures.assess(context(), value)
            self.assertEqual(result['figures'], [])
            self.assertEqual(result['rejected'][0]['reason'], reason)

    def test_low_confidence_owner_does_not_publish_a_guessed_map(self):
        value = reading(); value['figures'][0]['ownershipConfidence'] = .6
        result = figures.assess(context(), value)
        self.assertTrue(result['reviewRequired'])
        self.assertEqual(result['figures'], [])
        self.assertNotIn(9, result['completePages'])

    def test_claimed_completeness_cannot_hide_a_rejected_other_figure(self):
        value = reading(); other = copy.deepcopy(value['figures'][0])
        other['ownerRefs'] = ['unknown']; value['figures'].append(other)
        result = figures.assess(context(), value)
        self.assertEqual(result['figures'], [])
        self.assertNotIn(8, result['completePages'])

    def test_missing_continuation_needs_another_context_before_publication(self):
        ctx = context(); ctx['pages'] = ctx['pages'][:2]
        value = reading(); value['pages'] = value['pages'][:2]
        value['figures'][0]['map'].update(classification='WHOLE', facingPage=None, facingPrintedPage=None,
            facingMapBox=None, continuesDrawing=False)
        result = figures.assess(ctx, value)
        self.assertEqual(result['figures'], [])
        self.assertEqual(result['rejected'][0]['reason'], 'edge_neighbour_not_shown')

    def test_outer_trim_does_not_require_an_unrelated_leaf_when_printed_gutter_is_shown(self):
        ctx = context(); ctx['pages'] = ctx['pages'][1:]
        value = reading(); value['pages'] = value['pages'][1:]
        value['figures'][0]['map'].update(classification='WHOLE', facingPage=None, facingPrintedPage=None,
            facingMapBox=None, continuesDrawing=False, targetMapBox=[.03, .08, .91, .84])
        self.assertFalse(figures.assess(ctx, value)['reviewRequired'])
        # The same left edge is a gutter on an odd printed page, regardless of PDF index.
        value['figures'][0]['map']['targetPrintedPage'] = 161
        self.assertEqual(figures.assess(ctx, value)['rejected'][0]['reason'], 'edge_neighbour_not_shown')

    def test_pending_inventory_keeps_old_set_instead_of_publishing_a_partial_replacement(self):
        wanted, rows = wanted_and_rows()
        wanted.append({'key': 'inventory-12', 'input': {**context(), 'targetPdfPage': 12}})
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            self.assertIsNone(figures.classified(Mock(), 'version'))

    def test_publication_exposes_a_verified_spread_while_an_unrelated_page_waits(self):
        wanted, rows = wanted_and_rows()
        wanted.append({'key': 'inventory-12', 'input': {**context(), 'targetPdfPage': 12}})
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            result = figures.publication(Mock(), 'version')
        self.assertFalse(result['complete'])
        self.assertEqual(result['unresolvedPages'], [12])
        self.assertEqual(result['completePages'], [7, 8, 9])
        self.assertEqual(result['places']['S'][0]['spread']['pages'], [8, 9])
        self.assertNotIn('A', result['places'])

    def test_conflicting_ownership_holds_its_page_group_not_an_independent_map(self):
        wanted, rows = wanted_and_rows()
        other = reading(); other['figures'][0]['ownerRefs'] = ['area']
        rows['inventory-9'] = {'input': wanted[1]['input'], 'receipt': {'reading': other}}
        overview_context = {**context(), 'targetPdfPage': 5,
                            'pages': [{'id': 'p5', 'number': 5, 'image_blob': 'image-5',
                                       'sha256': 'sha-5', 'width': 1000, 'height': 1400}]}
        overview = reading()
        overview['pages'] = [{'pdfPage': 5, 'inspected': True, 'complete': True, 'evidence': 'Complete overview.'}]
        overview['figures'][0].update(targetPdfPage=5, ownerRefs=['area'])
        overview['figures'][0]['map'].update(classification='WHOLE', facingPage=None, facingPrintedPage=None,
            facingMapBox=None, continuesDrawing=False, gutterContact=False, targetPrintedPage=157)
        wanted.append({'key': 'inventory-5', 'input': overview_context})
        rows['inventory-5'] = {'input': overview_context, 'receipt': {'reading': overview}}
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            result = figures.publication(Mock(), 'version')
        self.assertFalse(result['complete'])
        self.assertEqual(result['unresolvedPages'], [8, 9])
        self.assertEqual(set(result['places']), {'A'})
        self.assertEqual(result['places']['A'][0]['spread']['pages'], [5])

    def test_failed_or_uncertain_reads_never_withdraw_existing_maps_as_an_empty_success(self):
        wanted, rows = wanted_and_rows()
        for receipt in ({'state': 'failed', 'reading': None},
                        {'reading': {**reading(), 'pages': [{'pdfPage': n, 'inspected': True, 'complete': False,
                            'evidence': 'Needs another source reading.'} for n in (7, 8, 9)]}}):
            with self.subTest(receipt=receipt):
                rows['inventory-8']['receipt'] = receipt
                rows['inventory-9'] = {'input': wanted[1]['input'], 'receipt': receipt}
                with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
                    self.assertIsNone(figures.classified(Mock(), 'version'))

    def test_printed_numbers_are_not_substituted_with_pdf_indices(self):
        value = reading(); value['figures'][0]['map'].update(targetPrintedPage=None, facingPrintedPage=None)
        chosen = figures.assess(context(), value)['figures'][0]
        self.assertIn('PDF pp. 8–9', source_maps.citation('Guide', chosen))
        self.assertIn('PDF p. 8', source_maps.citation('Guide', {'page': 8}))

    def test_duplicate_page_claims_or_pages_not_in_the_originals_are_invalid(self):
        value = reading(); value['pages'][0]['pdfPage'] = 8
        with self.assertRaisesRegex(ValueError, 'pages_mismatch'):
            figures.assess(context(), value)
        value = reading(); value['figures'][0]['targetPdfPage'] = 160
        with self.assertRaisesRegex(ValueError, 'page_not_shown'):
            figures.assess(context(), value)

    def test_two_independent_figures_on_one_page_are_not_collapsed(self):
        one = figures.assess(context(), reading())['figures'][0]
        other = copy.deepcopy(one)
        one['spread'].update(pages=[8], crops={'8': [.1, .1, .8, .3]})
        other['spread'].update(pages=[8], crops={'8': [.1, .6, .8, .3]})
        self.assertFalse(figures.same_figure(one, other))
        other['spread']['crops']['8'] = [.11, .1, .79, .31]
        self.assertTrue(figures.same_figure(one, other))

    def test_conflicting_owners_from_overlapping_reads_do_not_win_by_processing_order(self):
        wanted, rows = wanted_and_rows()
        other = reading(); other['figures'][0]['ownerRefs'] = ['area']
        rows['inventory-9'] = {'input': wanted[1]['input'], 'receipt': {'reading': other}}
        with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
            self.assertIsNone(figures.classified(Mock(), 'version'))

    def test_a_whole_page_cannot_duplicate_a_spread_or_transfer_its_half_to_another_owner(self):
        for owner in ('sector', 'area'):
            wanted, rows = wanted_and_rows()
            other = reading(); other['figures'][0]['ownerRefs'] = [owner]
            other['figures'][0]['map'].update(classification='WHOLE', facingPage=None, facingPrintedPage=None,
                facingMapBox=None, continuesDrawing=False)
            rows = {'inventory-9': {'input': wanted[1]['input'], 'receipt': {'reading': other}}, **rows}
            with patch.object(figures, 'inputs', return_value=wanted), patch.object(figures, 'readings', return_value=rows):
                result = figures.classified(Mock(), 'version')
            if owner == 'area': self.assertIsNone(result)
            else:
                self.assertEqual(len(result['S']), 1)
                self.assertEqual(result['S'][0]['spread']['pages'], [8, 9])

    def test_roster_keeps_equivalent_source_aliases_but_not_same_names_in_different_areas(self):
        rows = [{'key': key, 'kind': kind, 'name': name, 'parent_key': parent, 'source_label': None} for key, kind, name, parent in (
            ('A', 'area', 'Forest', None), ('B', 'area', 'Valley', None),
            ('s1', 'sector', 'Ridge', 'A'), ('s2', 'sector', 'RIDGE', 'A'), ('s3', 'sector', 'Ridge', 'B'),
            ('b1', 'boulder', 'Pillar', 's2'))]
        groups = figures.roster(rows)
        ridge = next(g for g in groups if 's1' in g['entityKeys'])
        self.assertEqual(ridge['entityKeys'], ['s1', 's2'])
        self.assertEqual(ridge['contents'][0]['name'], 'Pillar')
        self.assertNotIn('s3', ridge['entityKeys'])
        self.assertEqual(digest(groups), digest(figures.roster(list(reversed(rows)))))

    def test_two_held_places_with_the_same_name_are_not_merged_as_extraction_aliases(self):
        rows = [{'key': key, 'kind': 'sector', 'name': 'Ridge', 'parent_key': None, 'held': True,
                 'source_subject_id': key} for key in ('one', 'two')]
        self.assertEqual(len(figures.roster(rows)), 2)


class InventoryPresentationTests(unittest.TestCase):
    def facing_maps(self):
        original = figures.assess(context(), reading())['figures'][0]
        result = []
        for number, printed in ((8, 160), (9, 161)):
            item = copy.deepcopy(original)
            item.update(page=number, page_id=f'p{number}')
            item['spread'].update(classification='WHOLE', pages=[number], printedPages=[printed],
                                  crops={str(number): [.1, .1, .8, .8]})
            result.append(item)
        return result

    def test_same_owner_facing_drawings_remain_two_original_maps(self):
        original = self.facing_maps()
        result = figures.presentation(original)
        self.assertEqual([f['spread']['pages'] for f in result], [[8], [9]])
        self.assertTrue(all(f['spread']['fullPagePresentation'] for f in result))
        self.assertEqual(source_maps.citation('Guide', result[0]), 'Guide, p. 160 (original guide map)')
        self.assertNotIn('fullPagePresentation', original[0]['spread'])

    def test_three_page_drawing_requires_both_adjacent_join_observations(self):
        left, right = self.facing_maps()
        for part, start in [(left,8),(right,9)]:
            part['spread'].update(classification='SPLIT',pages=[start,start+1],printedPages=[152+start,153+start],
                crops={str(n):[0,0,1,1] for n in (start,start+1)},continuity='Same contours across gutter',reason='matching_drawing_across_gutter')
        joined = figures.presentation([right,left])
        self.assertEqual([f['spread']['pages'] for f in joined], [[8,9,10]])
        self.assertEqual([j['pages'] for j in joined[0]['spread']['joins']], [[8,9],[9,10]])
        right['spread']['crops']['9'] = [0,0,.2,.1]
        left['spread']['crops']['9'] = [.6,.5,.4,.5]
        self.assertEqual(len(figures.presentation([left,right])),2)

    def test_unrelated_owners_unreadable_labels_and_nonfacing_pages_stay_separate(self):
        for change in ('owner', 'unreadable', 'parity', 'gap'):
            items = self.facing_maps()
            if change == 'owner': items[1]['ownerRefs'] = ['area']
            elif change == 'unreadable': items[0]['spread']['printedPages'] = None
            elif change == 'parity':
                items[0]['spread']['printedPages'] = [161]
                items[1]['spread']['printedPages'] = [162]
            else: items[1]['spread']['pages'] = [10]
            self.assertEqual(len(figures.presentation(items)), 2, change)

    def test_two_maps_on_one_page_retain_their_distinct_figure_bounds(self):
        left, right = self.facing_maps()
        right.update(page=8, page_id='p8')
        right['spread'].update(pages=[8], printedPages=[160], crops={'8': [.1, .6, .8, .3]})
        left['spread']['crops'] = {'8': [.1, .1, .8, .3]}
        presented = figures.presentation([left, right])
        self.assertEqual(len(presented), 2)
        self.assertTrue(all(not f['spread']['fullPagePresentation'] for f in presented))
        self.assertNotEqual(presented[0]['spread']['crops'], presented[1]['spread']['crops'])


class InventorySchedulingTests(unittest.TestCase):
    def test_book_context_reopens_exhausted_neighbour_once_using_its_latest_observation(self):
        wanted, rows = wanted_and_rows()
        wanted = copy.deepcopy(wanted[:1])
        parking = copy.deepcopy(reading()['figures'][0])
        parking.update(targetPdfPage=7, ownershipConfidence=.84, ownershipEvidence='P misread as a boulder.')
        parking['map'].update(classification='WHOLE', targetPrintedPage=159, facingPage=None,
            facingPrintedPage=None, facingMapBox=None, continuesDrawing=False, gutterContact=False)
        rows['inventory-8']['receipt']['reading']['figures'].append(parking)
        old = figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'][0]
        corrected = {'pages': [{'pdfPage': n, 'inspected': True, 'complete': n != 7,
                               'evidence': 'Parking owner uncertain without a title.'} for n in (7, 8)],
                     'figures': [copy.deepcopy(parking)]}
        corrected['figures'][0]['ownershipEvidence'] = 'Parking P recognized, but no section heading on this page.'
        rows[old['key']] = {'input': old['input'], 'ordinal': 2, 'receipt': {'reading': corrected}}
        self.assertEqual(figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'], [])
        paid = copy.deepcopy(rows)
        wanted[0]['input']['bookContext'] = {'source': 'original_pdf_bookmarks', 'originalSha256': 'a'*64,
            'bookmarks': [{'level': 1, 'title': 'Ridge', 'pdfPage': 5},
                          {'level': 1, 'title': 'Quarry', 'pdfPage': 10}]}
        candidates = figures.recovery_inputs(wanted, rows)
        pending = figures.state(candidates, rows)['pending']
        self.assertEqual(len(pending), 1)
        enriched = pending[0]
        self.assertEqual(enriched['input']['targetPdfPage'], 7)
        self.assertEqual(enriched['input']['recovery']['previousReading'], corrected)
        self.assertIn('bookContext', enriched['input'])
        self.assertNotEqual(enriched['key'], old['key'])
        self.assertEqual(rows, paid, 'Existing paid input/receipt must remain unchanged')
        rows[enriched['key']] = {'input': enriched['input'], 'ordinal': 3, 'receipt': {'reading': corrected}}
        self.assertEqual(figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'], [])
        self.assertEqual(figures.recovery_inputs(wanted, rows), candidates)

    def test_book_context_is_request_evidence_and_never_automatic_owner_approval(self):
        wanted, rows = wanted_and_rows()
        wanted = copy.deepcopy(wanted)
        old_request = figures.request(rows['inventory-8']['input'])
        for candidate in wanted:
            candidate['input']['bookContext'] = {'source': 'original_pdf_bookmarks', 'originalSha256': 'a'*64,
                'bookmarks': [{'level': 1, 'title': 'Ridge', 'pdfPage': 5}]}
        self.assertEqual(figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'], [])
        self.assertEqual(figures.request(rows['inventory-8']['input']), old_request)
        self.assertIn('"bookContext"', figures.request(wanted[0]['input']))
        ambiguous = reading(); ambiguous['figures'][0]['ownershipConfidence'] = .74
        self.assertFalse(figures.assess(wanted[0]['input'], ambiguous)['targetComplete'])

    def test_new_book_context_does_not_replace_an_inflight_paid_question(self):
        wanted, rows = wanted_and_rows()
        wanted = copy.deepcopy(wanted)
        wanted[0]['input']['bookContext'] = {'source': 'original_pdf_bookmarks', 'originalSha256': 'a'*64,
            'bookmarks': [{'level': 1, 'title': 'Ridge', 'pdfPage': 5}]}
        rows['inventory-8']['receipt'] = None
        before = copy.deepcopy(rows)
        with patch.object(figures, 'inputs', return_value=wanted), \
                patch.object(figures, 'readings', return_value=rows), patch.object(figures, 'fallback_scope') as scope:
            self.assertEqual(figures.due(Mock(), {'id': 'version', 'source_id': 'source'}), [])
        scope.assert_not_called()
        self.assertEqual(rows, before)

    def test_a_rejected_neighbour_map_gets_its_own_bounded_recovery_after_target_succeeds(self):
        wanted, rows = wanted_and_rows()
        wanted = wanted[:1]
        other = copy.deepcopy(reading()['figures'][0])
        other.update(targetPdfPage=7, ownershipConfidence=.84)
        other['map'].update(classification='WHOLE', targetPrintedPage=159, facingPage=None,
            facingPrintedPage=None, facingMapBox=None, continuesDrawing=False, gutterContact=False)
        rows['inventory-8']['receipt']['reading']['figures'].append(other)
        self.assertTrue(figures.assess(context(), rows['inventory-8']['receipt']['reading'])['targetComplete'])
        candidates = figures.recovery_inputs(wanted, rows)
        pending = figures.state(candidates, rows)['pending']
        self.assertEqual(len(pending), 1)
        repair = pending[0]
        self.assertEqual(repair['input']['targetPdfPage'], 7)
        self.assertEqual([p['number'] for p in repair['input']['pages']], [7, 8])
        self.assertEqual(repair['input']['recovery']['reasonCodes'], ['owner_uncertain'])
        self.assertEqual(figures.state(candidates, rows)['unresolvedPages'], [7])
        rows[repair['key']] = {'input': repair['input'], 'receipt': {'state': 'failed', 'reading': None}}
        self.assertEqual(figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'], [])

    def test_accepted_neighbour_maps_are_discovered_without_another_model_call(self):
        wanted, rows = wanted_and_rows()
        candidates = figures.recovery_inputs(wanted[:1], rows)
        self.assertEqual({w['input']['targetPdfPage'] for w in candidates}, {8, 9})
        self.assertEqual(figures.state(candidates, rows)['pending'], [])

    def test_discovery_does_not_reuse_a_map_claim_from_changed_pixels(self):
        wanted, rows = wanted_and_rows()
        rows = copy.deepcopy(rows)
        wanted[0]['input']['pages'][0]['image_blob'] = 'changed'
        candidates = figures.recovery_inputs(wanted[:1], rows)
        self.assertEqual({w['input']['targetPdfPage'] for w in candidates}, {8})

    def test_previous_reader_stays_pinned_and_its_accepted_evidence_is_reused(self):
        wanted, rows = wanted_and_rows()
        rows['inventory-8']['input'] = {**rows['inventory-8']['input'],
            'recipe': figures.PREVIOUS_RECIPE, 'readerSha256': figures.PREVIOUS_READER}
        self.assertEqual(figures.reader(rows['inventory-8']['input'])[0], figures.PREVIOUS_PROMPT)
        self.assertEqual(figures.state(figures.recovery_inputs(wanted, rows), rows)['pending'], [])

    def test_closed_map_near_a_margin_does_not_require_another_native_call(self):
        ctx = context(); ctx['pages'] = ctx['pages'][1:]
        value = reading(); value['pages'] = value['pages'][1:]
        value['figures'][0]['map'].update(classification='WHOLE', targetPrintedPage=161,
            facingPage=None, facingPrintedPage=None, facingMapBox=None, continuesDrawing=False,
            gutterContact=False, targetMapBox=[.025, .1, .95, .8])
        self.assertEqual(figures.assess(ctx, value)['status'], 'complete')

    def test_an_uninspected_placeholder_is_technical_recovery_even_if_it_claims_completeness(self):
        value = reading()
        for page in value['pages']:
            page['inspected'] = False
        wanted, rows = wanted_and_rows(value)
        result = figures.assess(context(), value)
        self.assertEqual(result['figures'], [])
        self.assertEqual(result['status'], 'recovery_needed')
        repairs = figures.recovery_inputs(wanted, rows)
        self.assertIn('images_not_inspected', repairs[0]['input']['recovery']['reasonCodes'])
        self.assertEqual(repairs[0]['input']['recovery']['previousReading'], value)
        self.assertIn('"targetPdfPage": 8', figures.request(repairs[0]['input']))

    def test_reader_upgrade_reuses_good_legacy_evidence_and_does_not_repay_for_it(self):
        wanted, rows = wanted_and_rows()
        old = rows['inventory-8']
        old['input'] = {**old['input'], 'recipe': figures.LEGACY_RECIPE, 'readerSha256': figures.LEGACY_READER}
        for page in old['receipt']['reading']['pages']:
            page.pop('inspected')
        for item in wanted:
            item['key'] += '-new'
        result = figures.state(figures.recovery_inputs(wanted, rows), rows)
        self.assertFalse(result['unsettled'])
        self.assertEqual(result['pending'], [])
        self.assertIsNone(figures.inspection_contract(old['input']))
        self.assertNotIn('"targetPdfPage"', figures.request(old['input']).split('Input data:\n')[-1])

    def test_reused_legacy_read_must_match_current_pixels_and_claimed_owner_context(self):
        for change in ('image', 'owner'):
            wanted, rows = wanted_and_rows()
            rows = copy.deepcopy(rows)
            if change == 'image':
                wanted[0]['input']['pages'][0]['image_blob'] = 'changed-original'
                wanted[1]['input']['pages'][0]['image_blob'] = 'changed-original'
            else:
                wanted[0]['input']['owners'][1]['name'] = 'Another ridge'
            result = figures.state(wanted, rows)
            self.assertTrue(result['unsettled'], change)

    def test_retiring_an_alias_keeps_its_surviving_identity_and_supported_map(self):
        wanted, rows = wanted_and_rows()
        rows = copy.deepcopy(rows)
        wanted[0]['input']['owners'][1]['entityKeys'] = ['S']
        result = figures.state(wanted, rows)
        self.assertFalse(result['unsettled'])
        self.assertEqual(result['pending'], [])
        # A new identity with the same name cannot receive the old map.
        wanted[0]['input']['owners'][1]['entityKeys'] = ['replacement']
        self.assertTrue(figures.state(wanted, rows)['unsettled'])

    def test_document_edge_failure_has_one_focused_recovery_and_does_not_recurse(self):
        wanted, rows = wanted_and_rows()
        wanted = wanted[:1]
        wanted[0]['input']['pages'] = wanted[0]['input']['pages'][1:]
        rows['inventory-8']['input'] = wanted[0]['input']
        rows['inventory-8']['receipt'] = {'state': 'failed', 'reading': None, 'reason': 'agent_images_uninspected'}
        candidates = figures.recovery_inputs(wanted, rows)
        repairs = [w for w in candidates if w['input'].get('recoveryOf')]
        self.assertEqual(len(repairs), 1)
        self.assertEqual(len(repairs[0]['input']['pages']), 2)
        rows[repairs[0]['key']] = {'input': repairs[0]['input'], 'receipt': {'state': 'failed', 'reading': None}}
        self.assertEqual(len(figures.recovery_inputs(candidates, rows)), len(candidates))

    def test_recovered_reading_is_history_not_an_unresolved_target(self):
        wanted, rows = wanted_and_rows()
        rows = copy.deepcopy(rows)
        rows['inventory-8']['receipt']['reading']['figures'][0]['map']['confidence'] = .8
        rows['repair'] = {'input': {**context(), 'recoveryOf': 'inventory-8'}, 'receipt': {'reading': reading()}}
        result = figures.state(wanted, rows)
        self.assertEqual(result['unresolvedPages'], [])
        self.assertEqual(result['recoveredReadings'], ['inventory-8'])

    def test_withdrawn_entities_do_not_compete_but_empty_live_candidates_still_can(self):
        rows = [{'key': key, 'kind': 'sector', 'name': key, 'parent_key': None, 'has_facts': True,
                 'has_current_facts': live} for key, live in [('withdrawn', False), ('empty-live', True)]]
        self.assertEqual([r['name'] for r in figures.roster(rows)], ['empty-live'])
        rows.append({'key': 'child', 'kind': 'boulder', 'name': 'Child', 'parent_key': 'withdrawn',
                     'has_facts': True, 'has_current_facts': True})
        self.assertEqual(len(figures.roster(rows)), 2)

    def test_uncertain_spread_prioritizes_the_reported_neighbour_without_accepting_its_claim(self):
        wanted, rows = wanted_and_rows()
        rows['inventory-8']['receipt']['reading']['figures'][0]['map']['confidence'] = .86
        repairs = [w for w in figures.recovery_inputs(wanted, rows) if w['input'].get('recoveryOf')]
        self.assertEqual([p['number'] for p in repairs[0]['input']['pages']], [8, 9])
        self.assertEqual(figures.state(wanted, rows)['complete'], {7})

    def test_exhausted_full_read_gets_bounded_smaller_questions_without_repeating_the_same_call(self):
        wanted, rows = wanted_and_rows()
        rows['inventory-8']['receipt'] = {'state': 'failed', 'reading': None}
        candidates = figures.recovery_inputs(wanted, rows)
        repairs = [w for w in candidates if w['input'].get('recoveryOf')]
        self.assertEqual(len(repairs), 2)
        self.assertEqual([[p['number'] for p in w['input']['pages']] for w in repairs], [[8, 9], [7, 8]])
        self.assertEqual(candidates[0]['key'], repairs[0]['key'])
        self.assertTrue(all(w['key'] != 'inventory-8' for w in repairs))
        for w in repairs:
            rows[w['key']] = {'input': w['input'], 'receipt': {'state': 'failed', 'reading': None}}
        self.assertEqual(len(figures.recovery_inputs(candidates, rows)), len(candidates))

    def test_reader_pins_only_the_configured_fallback_tier_with_saved_limits(self):
        choices = [{'provider': name, 'model': 'configured-model', 'accessType': 'subscription'}
                   for name in ('openai', 'anthropic', 'xai')]
        settings = {'revision': 7, 'interpretation_limits': {'callSeconds': 1200, 'outputTokens': 32768},
            'configuration': {'routing': {'tasks': {figures.TASK: {
                'primary': choices[0], 'fallbacks': choices[1:], 'primaryCount': 2}}}}}
        before = copy.deepcopy(settings)
        db = Mock(); db.execute.return_value.fetchone.return_value = {'kind': 'file', 'auto_publish': None}
        with patch('rockingest_engine.provider.configured_accounts', return_value=[{'id': 'account'}]) as accounts, \
             patch('rockingest_engine.connection_health.generation', return_value={'fixture': True}), \
             patch('climbing_ingest_worker.task_routing.access_checked', return_value=True):
            scope = figures.fallback_scope(db, {'id': 'version', 'source_id': 'source'},
                                          {'key': 'inventory', 'input': context()}, settings)
        self.assertEqual(scope['choice'], choices[2])
        self.assertEqual(accounts.call_count, 1)
        self.assertEqual(scope['maximumAttempts'], 1)
        self.assertEqual(scope['callSeconds'], 1200)
        self.assertEqual(scope['outputTokens'], 8192)
        self.assertEqual(settings, before)

    def test_native_retries_share_one_fixed_attempt_and_all_original_images(self):
        ctx = context(); ctx['readerSha256'] = digest({'prompt': figures.PROMPT, 'schema': figures.SCHEMA})
        ctx['executionScope'] = {'settingsRevision': 7, 'expiresAt': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
        unit = {'id': 'unit', 'version_id': 'v', 'attempt': 9, 'input': ctx}
        db = MagicMock(); db.__enter__.return_value = db; db.execute.return_value.fetchone.return_value = None
        with patch('rockingest_engine.db.connect', return_value=db), \
             patch('rockingest_engine.provider.invoke', return_value={'output': reading(), 'provider': {'fixture': True}}) as invoke:
            result = figures.perform(unit, {'revision': 7})
        self.assertEqual(invoke.call_args.args[3:5], ('unit', 0))
        self.assertEqual(invoke.call_args.kwargs['image_blobs'], ['image-7', 'image-8', 'image-9'])
        self.assertEqual(invoke.call_args.kwargs['execution_scope'], ctx['executionScope'])
        self.assertFalse(result['assessment']['reviewRequired'])

    def test_a_recorded_legacy_attempt_keeps_its_exact_reader_and_scope(self):
        ctx = {**context(), 'recipe': figures.LEGACY_RECIPE, 'readerSha256': figures.LEGACY_READER}
        value = reading()
        for page in value['pages']:
            page.pop('inspected')
        scope = {'recorded': True}
        db = MagicMock(); db.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = {'selection': {'executionScope': scope}}
        with patch('rockingest_engine.db.connect', return_value=db), \
             patch('rockingest_engine.provider.invoke', return_value={'output': value, 'provider': {}}) as invoke:
            result = figures.perform({'id': 'paid', 'attempt': 2, 'input': ctx}, {'revision': 1})
        self.assertIs(invoke.call_args.args[2], figures.LEGACY_SCHEMA)
        self.assertEqual(invoke.call_args.kwargs['execution_scope'], scope)
        self.assertIsNone(invoke.call_args.kwargs['structured_input'])
        self.assertTrue(result['assessment']['targetComplete'])

    def test_paid_failure_settles_as_failure_and_never_relaunches_a_scope(self):
        db = Mock(); db.execute.return_value.fetchone.return_value = {'state': 'failed'}
        unit = {'id': 'u', 'version_id': 'v', 'input': {'stage': figures.STAGE}}
        with patch.object(figures, 'audit'):
            self.assertTrue(figures.failed(db, unit, 'agent_timeout'))
        update = next(c for c in db.execute.call_args_list if 'UPDATE units' in c.args[0])
        self.assertEqual(update.args[1][0].obj['state'], 'failed')
        self.assertTrue(update.args[1][0].obj['reviewRequired'])

    def test_a_recorded_previous_attempt_keeps_its_paid_prompt_and_scope(self):
        ctx = {**context(), 'recipe': figures.PREVIOUS_RECIPE, 'readerSha256': figures.PREVIOUS_READER}
        scope = {'recorded': True}
        db = MagicMock(); db.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = {'selection': {'executionScope': scope}}
        with patch('rockingest_engine.db.connect', return_value=db), \
             patch('rockingest_engine.provider.invoke', return_value={'output': reading(), 'provider': {}}) as invoke:
            result = figures.perform({'id': 'paid', 'attempt': 2, 'input': ctx}, {'revision': 1})
        self.assertTrue(invoke.call_args.args[1].startswith(figures.PREVIOUS_PROMPT))
        self.assertEqual(invoke.call_args.kwargs['execution_scope'], scope)
        self.assertTrue(result['assessment']['targetComplete'])

    def test_admission_waits_and_transient_commit_failures_keep_automatic_retry(self):
        db = Mock(); unit = {'id': 'u', 'version_id': 'v', 'input': {'stage': figures.STAGE}}
        for prior, code in ((None, 'inference_account_wait'), ({'state': 'completed'}, 'processing_error')):
            db.execute.return_value.fetchone.return_value = prior
            self.assertFalse(figures.failed(db, unit, code))

    def test_paid_current_attempt_is_not_replanned_when_book_evidence_arrives(self):
        ctx = {**context(), 'readerSha256': figures.READER}
        scope = {'recorded': True}
        db = MagicMock(); db.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = {'selection': {'executionScope': scope}}
        with patch('rockingest_engine.db.connect', return_value=db), \
             patch.object(figures, 'replan_unspent') as replan, \
             patch('rockingest_engine.provider.invoke', return_value={'output': reading(), 'provider': {}}) as invoke:
            figures.perform({'id': 'paid', 'input': ctx}, {'revision': 1})
        replan.assert_not_called()
        self.assertEqual(invoke.call_args.args[1], figures.request(ctx))
        self.assertEqual(invoke.call_args.kwargs['execution_scope'], scope)

    def test_unspent_enriched_request_does_not_replan_itself(self):
        ctx = {**context(), 'readerSha256': figures.READER, 'bookContext': {'bookmarks': ['retained']}}
        db = Mock()
        self.assertIsNone(figures.replan_unspent(db, {'id': 'u', 'input': ctx}, {}))
        db.execute.assert_not_called()

    def test_bookless_current_request_does_not_rebuild_source_plan(self):
        ctx = {**context(), 'readerSha256': figures.READER}
        db = Mock(); db.execute.return_value.fetchone.return_value = {
            'media_type': 'application/pdf', 'original_blob': 'original'}
        with patch('rockingest_engine.guide_book_context.context', return_value=None), \
             patch.object(figures, 'readings') as inventory:
            self.assertIsNone(figures.replan_unspent(db, {'id': 'u', 'version_id': 'v', 'input': ctx}, {}))
        inventory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
