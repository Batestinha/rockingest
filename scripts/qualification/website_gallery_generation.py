"""Scope the immutable optical cache independently from approval and publication.

The legacy bridge is an explicit code-compatibility migration, not an old
source/receipt allowlist. It reconstructs the entire previous website
generation from installed runtime metadata and the exact reviewed historical
module hashes, and accepts only an existing complete same-input aggregate
receipt. No historical per-photo key is considered sufficient. If any
unrecorded optical dependency or changed module fails the byte check, the
bridge is disabled. New generations need no legacy bridge.
"""
from hashlib import sha256, file_digest
from importlib.util import find_spec
from pathlib import Path

from rockingest_engine.db import digest
from rockingest_engine.source_imports import module_revision

PRE_STORAGE_CORE_MODULES = ('climbing_ingest_worker.evidence',
 'climbing_ingest_worker.numbered_topo',
 'climbing_ingest_worker.topo_extraction',
 'dashed_line_graph',
 'foreground_media',
 'foreground_verified_text',
 'numbered_boulder_pdf',
 'numbered_photo_lines',
 'numbered_web_photo',
 'read_sector_website',
 'read_website_photos',
 'rockingest_engine.blobs',
 'rockingest_engine.capture',
 'rockingest_engine.db',
 'rockingest_engine.roped_grades',
 'rockingest_engine.semantics',
 'rockingest_engine.web_gallery',
 'rockingest_engine.web_sector_reading',
 'shared_route_sections',
 'solid_web_lines',
 'source_route_graph',
 'website_aid_stations',
 'website_arrow_stations',
 'website_ascending_stations',
 'website_boulder_exits',
 'website_clean_photo',
 'website_composite_panels',
 'website_composite_strokes',
 'website_cross_view_wall',
 'website_decimal_boulders',
 'website_description_sheets',
 'website_disc_occlusion',
 'website_gallery_cache',
 'website_gallery_generation',
 'website_grade_intervals',
 'website_graded_joins',
 'website_historical_photo',
 'website_named_exit',
 'website_overlaid_key',
 'website_panorama',
 'website_pitch_topo',
 'website_pitch_variants',
 'website_pitch_views',
 'website_plate_evidence',
 'website_printed_grades',
 'website_project_exits',
 'website_repeated_boulders',
 'website_repeated_pitches',
 'website_rock_faces',
 'website_scan_traces',
 'website_side_legend',
 'website_single_pitch',
 'website_station_branches',
 'website_station_contact',
 'website_station_forks',
 'website_station_spans',
 'website_station_symbols',
 'website_swatch_numbers',
 'website_wall_paint')

CORE_MODULES = (*PRE_STORAGE_CORE_MODULES, 'website_storage_equivalence')

# Exact predecessor tuple from the pre-enrichment full website reader.
LEGACY_MODULES = ('rockingest_engine.source_readers',
 'rockingest_engine.source_appearances',
 'rockingest_engine.climb_publication',
 'rockingest_engine.climb_assembly',
 'rockingest_engine.climb_assets',
 'rockingest_engine.climb_topos',
 'rockingest_engine.climb_assessment',
 'rockingest_engine.climb_omission_evidence',
 'rockingest_engine.climb_preparation',
 'foreground_delivery',
 'foreground_verified_text',
 'foreground_media',
 'numbered_photo_lines',
 'dashed_line_graph',
 'read_website_photos',
 'numbered_web_photo',
 'solid_web_lines',
 'website_photo_sources',
 'website_composite_panels',
 'website_composite_strokes',
 'website_pitch_topo',
 'website_repeated_pitches',
 'website_pitch_views',
 'website_single_pitch',
 'website_panorama',
 'website_swatch_numbers',
 'website_station_symbols',
 'website_station_forks',
 'website_printed_grades',
 'website_clean_photo',
 'website_historical_photo',
 'website_rock_faces',
 'foreground_website_rows',
 'read_sector_website',
 'website_entry_inventory',
 'website_illustrations',
 'website_linked_map',
 'website_pitch_records',
 'website_unlocated',
 'website_unnamed',
 'website_plate_evidence',
 'website_ascending_stations',
 'website_station_contact',
 'website_station_branches',
 'website_station_spans',
 'website_grade_intervals',
 'website_aid_stations',
 'website_graded_joins',
 'website_boulder_exits',
 'website_description_sheets',
 'website_documentary_photos',
 'rockingest_engine.climb_assets',
 'rockingest_engine.climb_topos',
 'rockingest_engine.documentary_publication',
 'website_repeated_boulders',
 'website_project_exits',
 'rockingest_engine.project_grades',
 'website_embedded_legend',
 'website_overlaid_key',
 'website_side_legend',
 'website_scan_traces',
 'website_pitch_variants',
 'website_named_exit',
 'website_disc_occlusion',
 'website_arrow_stations',
 'website_decimal_boulders',
 'website_cross_view_wall',
 'website_wall_paint',
 'website_sheet_annotations',
 'website_observed_rocks',
 'website_hardware_routes',
 'rockingest_engine.web_sector_reading',
 'rockingest_engine.source_web_capture',
 'rockingest_engine.website_map_capture',
 'rockingest_engine.website_map_topo',
 'rockingest_engine.source_map_links',
 'rockingest_engine.website_sector_overview',
 'rockingest_engine.website_sector_capture',
 'rockingest_engine.website_sector_image_evidence',
 'rockingest_engine.website_pitch_capture',
 'website_linked_pitches',
 'website_linked_pitch_traces',
 'website_authored_cliff',
 'rockingest_engine.website_catalog_frames',
 'rockingest_engine.reader_delivery',
 'rockingest_engine.reader_delivery_capabilities',
 'rockingest_engine.guide_cliff_admission',
 'rockingest_engine.reader_cliff_offer',
 'climbing_ingest_worker.numbered_topo',
 'climbing_ingest_worker.topo_extraction',
 'climbing_ingest_worker.evidence')

# The previous hashes below are code generation inputs, never evidence or expected readings.
LEGACY_HASH_OVERRIDES = (('foreground_website_rows', '3e1e7524573f164a91ecf994e78b3ba28e792ced398b0a4f0ca15aaf0f65515c'),
 ('rockingest_engine.reader_delivery', 'c4a695f8423828fe2429fd93e41563a5b452b96fd63e3950f0ae8a82ff8e4929'),
 ('website_entry_inventory', 'db48ad6f6da4b867e3a9cfd88b5c50cc8cf64b8d75ce3e91ba68580ae9ff661e'),
 ('website_photo_sources', 'cecd6becb126455cf97a6dbae8cded8c636967a5f0cdb5ed0a64294c7f02df0b'))

# New reviewed extraction bytes plus optical dependencies absent from the previous tuple.
LEGACY_CURRENT_PINS = (('foreground_website_rows', 'a24fabab434f4cd06d0d33b5d21d86d38a3931efdb744964afccaf0792cec56c'),
 ('numbered_boulder_pdf', '9526b86cbde5f94056eac2bcc0891ff92b861d70bc4c1293ef565894f0181eae'),
 ('read_website_photos', '6dfafdba4a52d5087a0d0f6a77ad11249f2be38531f154ad9a2955791476c516'),
 ('rockingest_engine.blobs', 'b7f9f375ba76ccef9e65d251501b99e0e88057f3e112e400467e8a569b336424'),
 ('rockingest_engine.capture', '1fdcba6567f91dc8a203667b576f1acc3a22b3b6b3c876acd97eaff188cf2cf1'),
 ('rockingest_engine.db', 'e859f1e8c54ee95fe60af06d6e1d7ef674f6d4adda389b3f3820220ced1d2588'),
 ('rockingest_engine.reader_delivery', 'f82452b054624e2290f3dbcd214e2a90b1d57309b7db6ad1eab2f37ace5876bd'),
 ('rockingest_engine.roped_grades', '1abe833086cb5ad95d704d02d05732a290669f1eeb6df8aab346f33600cfe57e'),
 ('rockingest_engine.semantics', '9f5d160ccc89df47de3a12764f2d73fd0d9c0d6724754e3880de8c039a7952e1'),
 ('rockingest_engine.web_gallery', 'f43d469b81f54f06e25a7123b993e712213ddee341056114b60bfa55617bdc99'),
 ('shared_route_sections', 'e2014845ccfbffa34f1092282906c4ac79233de62635671e010fe6ca58a58f93'),
 ('source_route_graph', '51f4bb3b1586df39ce18f967f7d9fb6413e9ec823d84cea79b8d042a5c9558d4'),
 ('website_entry_inventory', 'bce5bfbbf4aed561e1c102a2515407430ac2e5b1f479aba9063ca4c8e738bf3f'),
 ('website_gallery_cache', '3f01d81a0c4f8f0a62b6d4523b8e5ceb4c9bb53030c62e9388e55761a4aff5fb'),
 ('website_photo_sources', '3c7a327e713867782d746593b7ccf600153ba8684500ba299af8fd1e046b1f34'))

def core_revision():
    return module_revision(CORE_MODULES)


def incompatible_predecessor_modules():
    return [name for name,wanted in LEGACY_CURRENT_PINS
            if sha256(Path(find_spec(name).origin).read_bytes()).hexdigest()!=wanted]


def legacy_gallery_revision():
    # Complete old generation additionally included the same compiler bytes.
    # Confirm reviewed compatibility *at the installed paths*, not a git label.
    if incompatible_predecessor_modules():
        return None
    from rockingest_engine.climb_assembly import BUNDLE
    if not BUNDLE.is_file():
        return None
    with BUNDLE.open('rb') as stream:
        compiler=file_digest(stream,'sha256').hexdigest()
    return digest([compiler,module_revision(LEGACY_MODULES,LEGACY_HASH_OVERRIDES)])


def storage_predecessor_core_revisions():
    from website_storage_equivalence import reviewed
    return reviewed(PRE_STORAGE_CORE_MODULES,module_revision)
