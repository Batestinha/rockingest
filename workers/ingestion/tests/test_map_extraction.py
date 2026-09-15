import unittest
from climbing_ingest_worker.map_extraction import parse_map_payload, parse_printed_coordinates, associate_location, validate_manual_map_feature


class MapExtractionTest(unittest.TestCase):
    def test_decimal_and_dms_longitude_latitude(self):
        for text in ('38° 30\' 0" N, 9° 15\' 0" W', "38.5 N, 9.25 W"):
            with self.subTest(text=text):
                result = parse_printed_coordinates(text, datum="WGS84")
                self.assertEqual(result["coordinates"], [-9.25, 38.5])
                self.assertEqual(result["status"], "coordinate_candidate")

    def test_unknown_axis_datum_hemisphere_and_range_remain_unresolved(self):
        for args in (("38.5,-9.2", {}), ("38.5,-9.2", {"datum": "WGS84"}), ("-38.5 N,9.2 E", {"datum": "WGS84"}), ("91 N,9 W", {"datum": "WGS84"}), ("38° 80' N, 9° 0' W", {"datum": "WGS84"})):
            self.assertEqual(parse_printed_coordinates(args[0], **args[1])["status"], "unresolved")

    def test_decimal_commas_and_fractional_minutes_preserve_explicit_axes(self):
        for text in ("38,5 N; 9,25 O", "38°30' N; 9°15' W", "38°30,0' N; 9°15,0' W"):
            result=parse_printed_coordinates(text,datum="WGS84")
            self.assertEqual(result["status"],"coordinate_candidate")
            self.assertEqual(result["coordinates"],[-9.25,38.5])
            self.assertEqual(result["sourceText"],text)
        for text in ("38,5,9,25", "38°30,5'10\"N 9°15'W"):
            self.assertEqual(parse_printed_coordinates(text,datum="WGS84")["status"],"unresolved")

    def test_map_pin_and_camera_center_have_different_semantics(self):
        pin = parse_map_payload("https://maps.google.com/?q=38.5,-9.25")
        self.assertEqual(pin["status"], "coordinate_candidate")
        self.assertEqual(pin["coordinates"], [-9.25, 38.5])
        camera = parse_map_payload("https://www.google.com/maps/@38.5,-9.25,15z")
        self.assertEqual(camera["status"], "unresolved")
        self.assertEqual(camera["semantics"], "camera_center")

    def test_geo_osm_and_route_destination(self):
        for payload in ("geo:38.5,-9.25", "https://openstreetmap.org/?mlat=38.5&mlon=-9.25", "https://maps.apple.com/?daddr=38.5,-9.25"):
            self.assertEqual(parse_map_payload(payload)["coordinates"], [-9.25, 38.5])

    def test_shortlinks_are_only_capture_requests(self):
        result = parse_map_payload("https://maps.app.goo.gl/example")
        self.assertEqual(result["status"], "capture_required")
        self.assertNotIn("coordinates", result)

    def test_arbitrary_urls_payloads_credentials_and_duplicate_queries_never_act(self):
        for payload in ("javascript:alert(1)", "file:///etc/passwd", "https://127.0.0.1/?q=38,-9", "https://maps.google.com.attacker.test/?q=38,-9", "https://user:secret@maps.google.com/?q=38,-9", "https://maps.google.com/?q=38,-9&q=0,0"):
            self.assertEqual(parse_map_payload(payload)["status"], "unresolved")
        self.assertEqual(parse_map_payload("https://maps.google.com/?q=38.5%252C-9.25")["status"],"unresolved")

    def test_subject_association_needs_explicit_unique_leader(self):
        subjects = [{"id": "parking", "panelId": "panel"}, {"id": "sector", "panelId": "panel"}]
        self.assertEqual(associate_location({}, subjects, panel_id="panel")["association"], "needs_human_selection")
        result = associate_location({}, subjects, panel_id="panel", leader_target_ids=["parking"])
        self.assertEqual(result["proposedSubjectId"], "parking")
        result = associate_location({}, subjects, panel_id="panel", leader_target_ids=["parking", "sector"])
        self.assertEqual(result["association"], "needs_human_selection")

    def test_manual_map_geometry_stays_image_only(self):
        feature = {"kind": "parking", "imageGeometry": {"type": "Point", "coordinates": [.2, .3]}, "disposition": "unresolved"}
        self.assertEqual(validate_manual_map_feature(feature), feature)
        with self.assertRaises(ValueError):
            validate_manual_map_feature({**feature, "geographicGeometry": {"type": "Point", "coordinates": [-9, 38]}})
        with self.assertRaises(ValueError):
            validate_manual_map_feature({**feature, "kind": "approach"})


if __name__ == "__main__":
    unittest.main()
