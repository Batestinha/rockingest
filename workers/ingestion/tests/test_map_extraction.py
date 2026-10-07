import unittest
from PIL import Image,ImageDraw
from climbing_ingest_worker.map_extraction import parse_map_payload, parse_printed_coordinates, associate_location, validate_manual_map_feature


class MapExtractionTest(unittest.TestCase):
    def test_real_map_dashes_dots_and_solid_arrow_remain_unresolved(self):
        from climbing_ingest_worker.map_extraction import detect_map_features
        image=Image.new("RGB",(600,400),"white")
        draw=ImageDraw.Draw(image)
        for x in range(45,480,30):
            draw.line([(x,75),(x+16,75)],fill="red",width=3)
        for x in range(45,480,15):
            draw.ellipse((x-2,148,x+2,152),fill="blue")
        draw.line([(50,270),(480,270)],fill="black",width=3)
        draw.line([(455,248),(480,270),(455,292)],fill="black",width=3)
        result=detect_map_features(image,asset_sha256="a"*64,labels=[])
        self.assertTrue({"solid","dashed","dotted"}.issubset({f["style"] for f in result["features"]}))
        self.assertTrue(any(feature["arrows"] for feature in result["features"]))
        self.assertTrue(all(feature["disposition"]=="unresolved" and not feature["meaningConfirmed"] for feature in result["features"]))
        self.assertTrue(all("geographicGeometry" not in feature for feature in result["features"]))

    def test_map_crossings_keep_separate_source_geometry_and_excluded_text_is_not_a_path(self):
        from climbing_ingest_worker.map_extraction import detect_map_features
        image=Image.new("RGB",(400,400),"white")
        draw=ImageDraw.Draw(image)
        draw.line([(30,200),(370,200)],fill="red",width=3)
        draw.line([(200,30),(200,370)],fill="blue",width=3)
        result=detect_map_features(image,asset_sha256="a"*64,labels=[])
        self.assertGreaterEqual(len(result["features"]),2)
        self.assertTrue(all(feature["connections"]==[] for feature in result["features"]))
        blank=detect_map_features(image,asset_sha256="a"*64,labels=[],excluded_boxes=[{"x":0,"y":0,"width":1,"height":1}])
        self.assertEqual(blank["features"],[])

    def test_only_depicted_endpoint_contacts_form_connections(self):
        from climbing_ingest_worker.map_extraction import annotate_map_connections
        def feature(identity,path):
            return {"id":identity,"imageGeometry":{"type":"LineString","coordinates":path},"arrows":[],"connections":[]}
        result=annotate_map_connections([feature("a",[[.1,.2],[.5,.2]]),feature("b",[[.5,.2],[.5,.8]]),
            feature("c",[[.7,.1],[.7,.9]])],width=500,height=500)
        self.assertEqual(result[0]["connections"],["b"])
        self.assertEqual(result[1]["connections"],["a"])
        self.assertEqual(result[2]["connections"],[])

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
