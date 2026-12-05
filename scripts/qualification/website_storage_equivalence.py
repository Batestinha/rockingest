"""One explicit storage-only optical transition. No source or expected reading pins."""
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path

PREVIOUS = (
    ('climbing_ingest_worker.evidence', '36db107184ee3f50fe6a930e93ab93aef991452a229e62497f691dbf7da86254'),
    ('climbing_ingest_worker.numbered_topo', 'a1034c76afa87ca4bfdcdfa660ff8c400627934a3aa11bbec134505b252bbfda'),
    ('climbing_ingest_worker.topo_extraction', '41f054798df896412cba098655d425e8d1e9c43026b7bbda848de49dc2cd6fdc'),
    ('dashed_line_graph', 'cb69b45d81235e85ee259e3dd169b629a97b7d6557e24fa83ee44fc9a91311a1'),
    ('foreground_media', 'f6d7dc7bd195327c2742f74a86f9e00c5a18088b004e9ee754e58ab967214087'),
    ('foreground_verified_text', '8eec6f352c80bb56b6e6b3d08efc412f0d5074dae0a771ab43afb10c34e61b67'),
    ('numbered_boulder_pdf', '9526b86cbde5f94056eac2bcc0891ff92b861d70bc4c1293ef565894f0181eae'),
    ('numbered_photo_lines', '6cf961d6e317a59faec75162a3711ced8f500173412e044397d1ad8be1083b5e'),
    ('numbered_web_photo', '4cd3f802b90f59cf643aa24dbd9099ea3718211c8d0469c962a6cfd1836e80c1'),
    ('read_sector_website', '03904809422911bae61019474bf00a30b612654dc47fc1082535ed52f022f9d0'),
    ('read_website_photos', '6dfafdba4a52d5087a0d0f6a77ad11249f2be38531f154ad9a2955791476c516'),
    ('rockingest_engine.blobs', 'b7f9f375ba76ccef9e65d251501b99e0e88057f3e112e400467e8a569b336424'),
    ('rockingest_engine.capture', '1fdcba6567f91dc8a203667b576f1acc3a22b3b6b3c876acd97eaff188cf2cf1'),
    ('rockingest_engine.db', 'e859f1e8c54ee95fe60af06d6e1d7ef674f6d4adda389b3f3820220ced1d2588'),
    ('rockingest_engine.roped_grades', '1abe833086cb5ad95d704d02d05732a290669f1eeb6df8aab346f33600cfe57e'),
    ('rockingest_engine.semantics', '9f5d160ccc89df47de3a12764f2d73fd0d9c0d6724754e3880de8c039a7952e1'),
    ('rockingest_engine.web_gallery', 'f43d469b81f54f06e25a7123b993e712213ddee341056114b60bfa55617bdc99'),
    ('rockingest_engine.web_sector_reading', 'e2977cbb396cf7394ea7d30840d7d9df7942979066f354dfb8ca40899a045921'),
    ('shared_route_sections', 'e2014845ccfbffa34f1092282906c4ac79233de62635671e010fe6ca58a58f93'),
    ('solid_web_lines', 'dda66237fb55f5057c90e6731a6ecc9650b58a85f626b6cc6a5ec7fd4cbf8ef9'),
    ('source_route_graph', '51f4bb3b1586df39ce18f967f7d9fb6413e9ec823d84cea79b8d042a5c9558d4'),
    ('website_aid_stations', '2c3716321da252e2a4635dde2c30763214071f39db91804b17b20342f7ab5a60'),
    ('website_arrow_stations', '4018cb7020642d08ed05cd264b0ebfcac84c3b901b6d3b4517ad4cb05df5d24c'),
    ('website_ascending_stations', '6ac51f6f596b7e54d33bb600b4e8bc43b105f1d02dfab7c770f81862784a4f49'),
    ('website_boulder_exits', 'cfce69a7427b6ff2db9235a205ba1f9dabdb133649c62fa2766642a00b892f57'),
    ('website_clean_photo', 'e3036988a7ed7b1224128d0b829d333402b85e91ed0f868cd1ffe75b986e1b57'),
    ('website_composite_panels', '9d0dea58841c8a5f76cf17b97031e9cc62646d0e320c48ccdf3d623407ecefa5'),
    ('website_composite_strokes', '24c104f7506b1c88a7b4ea1ae14519a7a2b2f1a80708ccece94754d1f58ad3ea'),
    ('website_cross_view_wall', '3a3ad529ed6d97c551a3f538cc6c9b85e86e5317b4b4269e7779a3233c3a5fc0'),
    ('website_decimal_boulders', '7519b15ddfdf012ebb279517b393a6c0fd468d32e17527bf345a196d1e14428e'),
    ('website_description_sheets', '8e5e8e9c9fc5d0c9320bd05c2fda0fac44448b5306d9b4291274eec327d18314'),
    ('website_disc_occlusion', '9891825f79f9a50e713d4c46084b36e74131a03239fc7ea3d3267e13f4266bd5'),
    ('website_gallery_cache', '3f01d81a0c4f8f0a62b6d4523b8e5ceb4c9bb53030c62e9388e55761a4aff5fb'),
    ('website_gallery_generation', '4d5a71b687d0701654aff08fa82ddce7a969ff86eec84502da009eb80b8ce05f'),
    ('website_grade_intervals', 'e316eaa3a45c9c9ad8b517ef10a3c18c239f7528d7fecac671596d218242bc48'),
    ('website_graded_joins', '14ec8a115528b32c7326c41fee972ef7c2de63d4b4a960fe6e41d092c08a7a6f'),
    ('website_historical_photo', '841682254c11f8b777f987046557ef092f4a3c68840d71c7da37d4f87d90aeb5'),
    ('website_named_exit', '1cf328ce1fbf19e3041bb4ee3bba1ea17e3cc31b7a8268537bbe94670fdaf061'),
    ('website_overlaid_key', '2c29d073def29d8bc720c12015758ce4e9a9a0a0001fbf14da0ea61e6816456c'),
    ('website_panorama', 'bce2105c02c5c8a29da14677becec173b5749e340de67410c9b420e36407e77a'),
    ('website_pitch_topo', '191939c1845318724aa1d15ff1ea735dbc3eb0b10a1d6c1bad9cf098a36eac31'),
    ('website_pitch_variants', '5571fcb45dd0ceda55da2fc51dc39634b448849ddd9b5fbbc8bc0142782d80fe'),
    ('website_pitch_views', '90351c84ebaa7fa52dcf646ab887fe778463894062ae305f59c4f60c1928df0d'),
    ('website_plate_evidence', 'ea05c0de464cd5789eaebbb951c06de49c981f66045286fbbbb21b0f91cfd025'),
    ('website_printed_grades', '7444da39aafd302f559a85056cb785c9b905cd5b37786d31e7fff90512e180be'),
    ('website_project_exits', 'f06281e68ccb7bc713a555e2340f8b3aa6150b8a06527a295c7488befb76ccaf'),
    ('website_repeated_boulders', 'e1c0565cfc69c7dc254233dc6ec6cf88520bbdac55b26a6555fe5a7cb4567d75'),
    ('website_repeated_pitches', '1b5f5c869f26dc2f7fd07383aece42884c7325354a38e82c2cc39b5643c46d0f'),
    ('website_rock_faces', 'c61eb4b0f929c674f216a665e04f75f3bec8919a8460e267820640d30c9bb1af'),
    ('website_scan_traces', '7e89273e512066402406d4473d68e006fd0403efe25ec92ff2d1ede0cc8e6778'),
    ('website_side_legend', '85d4a4126e46b1dee272ed7e765b25dd33edcbd8d82d1000bd0729ce6aebd930'),
    ('website_single_pitch', '6aa962d5b763c84f91df04ab67679b1cd65894912450022759970a9b28d35c70'),
    ('website_station_branches', 'a0714bc4e6ba46ba2f4056ee26021355030e2035f5f7b96c4c995bfda2c3e330'),
    ('website_station_contact', 'e9c7011371f1a75717f856b697666ed9fdd65af180aa62ff7371e3025b0966f5'),
    ('website_station_forks', '63d1548738e12d272483d14e059db0ba99ce329072dbf007c7128ab448489988'),
    ('website_station_spans', '40dcfc637b0ff2014f77f6266aaa16875c4f3d71766312be6fae030b42f73438'),
    ('website_station_symbols', '3db67bef5eabd60e4bc9b90285b2834273ef3c36726665f64d8181d3e688508f'),
    ('website_swatch_numbers', '916938f58dc2ec86e975bef086619c0d4fa7135d429693bdf3b1eab3c1d26f56'),
    ('website_wall_paint', '06807faf7c9e44ccb5604d5ad935bef5c4cbe8fcf0e349d28c5250336c3f488c'),
)

CURRENT = (
    ('climbing_ingest_worker.evidence', '36db107184ee3f50fe6a930e93ab93aef991452a229e62497f691dbf7da86254'),
    ('climbing_ingest_worker.numbered_topo', 'a1034c76afa87ca4bfdcdfa660ff8c400627934a3aa11bbec134505b252bbfda'),
    ('climbing_ingest_worker.topo_extraction', '41f054798df896412cba098655d425e8d1e9c43026b7bbda848de49dc2cd6fdc'),
    ('dashed_line_graph', 'cb69b45d81235e85ee259e3dd169b629a97b7d6557e24fa83ee44fc9a91311a1'),
    ('foreground_media', 'f6d7dc7bd195327c2742f74a86f9e00c5a18088b004e9ee754e58ab967214087'),
    ('foreground_verified_text', '8eec6f352c80bb56b6e6b3d08efc412f0d5074dae0a771ab43afb10c34e61b67'),
    ('numbered_boulder_pdf', '9526b86cbde5f94056eac2bcc0891ff92b861d70bc4c1293ef565894f0181eae'),
    ('numbered_photo_lines', '6cf961d6e317a59faec75162a3711ced8f500173412e044397d1ad8be1083b5e'),
    ('numbered_web_photo', '4cd3f802b90f59cf643aa24dbd9099ea3718211c8d0469c962a6cfd1836e80c1'),
    ('read_sector_website', '03904809422911bae61019474bf00a30b612654dc47fc1082535ed52f022f9d0'),
    ('read_website_photos', '6dfafdba4a52d5087a0d0f6a77ad11249f2be38531f154ad9a2955791476c516'),
    ('rockingest_engine.blobs', '0a961dcc60d148cd9d59573a8032c878c808116bd6cf11a2e10b0e9473455bf9'),
    ('rockingest_engine.capture', '1fdcba6567f91dc8a203667b576f1acc3a22b3b6b3c876acd97eaff188cf2cf1'),
    ('rockingest_engine.db', 'e859f1e8c54ee95fe60af06d6e1d7ef674f6d4adda389b3f3820220ced1d2588'),
    ('rockingest_engine.roped_grades', '1abe833086cb5ad95d704d02d05732a290669f1eeb6df8aab346f33600cfe57e'),
    ('rockingest_engine.semantics', '9f5d160ccc89df47de3a12764f2d73fd0d9c0d6724754e3880de8c039a7952e1'),
    ('rockingest_engine.web_gallery', 'f43d469b81f54f06e25a7123b993e712213ddee341056114b60bfa55617bdc99'),
    ('rockingest_engine.web_sector_reading', 'e2977cbb396cf7394ea7d30840d7d9df7942979066f354dfb8ca40899a045921'),
    ('shared_route_sections', 'e2014845ccfbffa34f1092282906c4ac79233de62635671e010fe6ca58a58f93'),
    ('solid_web_lines', 'dda66237fb55f5057c90e6731a6ecc9650b58a85f626b6cc6a5ec7fd4cbf8ef9'),
    ('source_route_graph', '51f4bb3b1586df39ce18f967f7d9fb6413e9ec823d84cea79b8d042a5c9558d4'),
    ('website_aid_stations', '2c3716321da252e2a4635dde2c30763214071f39db91804b17b20342f7ab5a60'),
    ('website_arrow_stations', '4018cb7020642d08ed05cd264b0ebfcac84c3b901b6d3b4517ad4cb05df5d24c'),
    ('website_ascending_stations', '6ac51f6f596b7e54d33bb600b4e8bc43b105f1d02dfab7c770f81862784a4f49'),
    ('website_boulder_exits', 'cfce69a7427b6ff2db9235a205ba1f9dabdb133649c62fa2766642a00b892f57'),
    ('website_clean_photo', 'e3036988a7ed7b1224128d0b829d333402b85e91ed0f868cd1ffe75b986e1b57'),
    ('website_composite_panels', '9d0dea58841c8a5f76cf17b97031e9cc62646d0e320c48ccdf3d623407ecefa5'),
    ('website_composite_strokes', '24c104f7506b1c88a7b4ea1ae14519a7a2b2f1a80708ccece94754d1f58ad3ea'),
    ('website_cross_view_wall', '3a3ad529ed6d97c551a3f538cc6c9b85e86e5317b4b4269e7779a3233c3a5fc0'),
    ('website_decimal_boulders', '7519b15ddfdf012ebb279517b393a6c0fd468d32e17527bf345a196d1e14428e'),
    ('website_description_sheets', '8e5e8e9c9fc5d0c9320bd05c2fda0fac44448b5306d9b4291274eec327d18314'),
    ('website_disc_occlusion', '9891825f79f9a50e713d4c46084b36e74131a03239fc7ea3d3267e13f4266bd5'),
    ('website_gallery_cache', '2cc78dd2d7dba2b88f34ef591784fae23fae2371fe8cac8ec9125217ce01b68b'),
    ('website_gallery_generation', 'c11786053c02a367e31e139063e53e907f33733e0b9a8c9066d1cb75e56ad8ea'),
    ('website_grade_intervals', 'e316eaa3a45c9c9ad8b517ef10a3c18c239f7528d7fecac671596d218242bc48'),
    ('website_graded_joins', '14ec8a115528b32c7326c41fee972ef7c2de63d4b4a960fe6e41d092c08a7a6f'),
    ('website_historical_photo', '841682254c11f8b777f987046557ef092f4a3c68840d71c7da37d4f87d90aeb5'),
    ('website_named_exit', '1cf328ce1fbf19e3041bb4ee3bba1ea17e3cc31b7a8268537bbe94670fdaf061'),
    ('website_overlaid_key', '2c29d073def29d8bc720c12015758ce4e9a9a0a0001fbf14da0ea61e6816456c'),
    ('website_panorama', 'bce2105c02c5c8a29da14677becec173b5749e340de67410c9b420e36407e77a'),
    ('website_pitch_topo', '191939c1845318724aa1d15ff1ea735dbc3eb0b10a1d6c1bad9cf098a36eac31'),
    ('website_pitch_variants', '5571fcb45dd0ceda55da2fc51dc39634b448849ddd9b5fbbc8bc0142782d80fe'),
    ('website_pitch_views', '90351c84ebaa7fa52dcf646ab887fe778463894062ae305f59c4f60c1928df0d'),
    ('website_plate_evidence', 'ea05c0de464cd5789eaebbb951c06de49c981f66045286fbbbb21b0f91cfd025'),
    ('website_printed_grades', '7444da39aafd302f559a85056cb785c9b905cd5b37786d31e7fff90512e180be'),
    ('website_project_exits', 'f06281e68ccb7bc713a555e2340f8b3aa6150b8a06527a295c7488befb76ccaf'),
    ('website_repeated_boulders', 'e1c0565cfc69c7dc254233dc6ec6cf88520bbdac55b26a6555fe5a7cb4567d75'),
    ('website_repeated_pitches', '1b5f5c869f26dc2f7fd07383aece42884c7325354a38e82c2cc39b5643c46d0f'),
    ('website_rock_faces', 'c61eb4b0f929c674f216a665e04f75f3bec8919a8460e267820640d30c9bb1af'),
    ('website_scan_traces', '7e89273e512066402406d4473d68e006fd0403efe25ec92ff2d1ede0cc8e6778'),
    ('website_side_legend', '85d4a4126e46b1dee272ed7e765b25dd33edcbd8d82d1000bd0729ce6aebd930'),
    ('website_single_pitch', '6aa962d5b763c84f91df04ab67679b1cd65894912450022759970a9b28d35c70'),
    ('website_station_branches', 'a0714bc4e6ba46ba2f4056ee26021355030e2035f5f7b96c4c995bfda2c3e330'),
    ('website_station_contact', 'e9c7011371f1a75717f856b697666ed9fdd65af180aa62ff7371e3025b0966f5'),
    ('website_station_forks', '63d1548738e12d272483d14e059db0ba99ce329072dbf007c7128ab448489988'),
    ('website_station_spans', '40dcfc637b0ff2014f77f6266aaa16875c4f3d71766312be6fae030b42f73438'),
    ('website_station_symbols', '3db67bef5eabd60e4bc9b90285b2834273ef3c36726665f64d8181d3e688508f'),
    ('website_swatch_numbers', '916938f58dc2ec86e975bef086619c0d4fa7135d429693bdf3b1eab3c1d26f56'),
    ('website_wall_paint', '06807faf7c9e44ccb5604d5ad935bef5c4cbe8fcf0e349d28c5250336c3f488c'),
)

# The schema 76 -> 77 migration changes only the schema constant and
# _migrate_schema() invocation of migrations 076/077. No optical query,
# canonicalization, UUID or foreground unit behavior changed. Record the
# exact new module instead of excluding database code from the fingerprint.
SCHEMA77_DB='5401b3efa2d19cea9fd3d095b171fd1b3f5bf21e387778f7dc37b9f633ab5e9c'
def with_schema77(pins):
    return tuple((name,SCHEMA77_DB if name=='rockingest_engine.db' else pin) for name,pin in pins)

# Exact integrated selector: two separately pinned old source keys, reject
# divergent prior receipt bodies. Registry itself is a new core module.
INTEGRATED_SELECTOR_PINS={'website_gallery_cache': '26ba95356f042fbd5e6987e06e15d1861d58ac4a09ef0cef7103dba7735898df', 'website_gallery_generation': '5b43f36b56f3eb2d0e2d48fdc7d1ced801f3aa7a7cf3db827d184a154a1b622a'}
def current_schema77():
    return tuple((name,INTEGRATED_SELECTOR_PINS.get(name,pin)) for name,pin in with_schema77(CURRENT))

def reviewed(modules,module_revision):
    expected=current_schema77()
    former=with_schema77(PREVIOUS)
    if tuple(n for n,_ in PREVIOUS)!=modules or tuple(n for n,_ in expected)!=modules:return ()
    try:
        if any(sha256(Path(find_spec(n).origin).read_bytes()).hexdigest()!=pin for n,pin in expected):
            return ()
    except (AttributeError,ImportError,OSError,TypeError):
        return ()
    # Both prior manifest variants have complete exact code and runtime
    # identity. A source cannot add a hash exception or choose a predecessor.
    return tuple(module_revision(modules,pins) for pins in (former,PREVIOUS))
