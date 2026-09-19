import math
import unittest
from PIL import Image,ImageDraw

from climbing_ingest_worker.topo_extraction import detect_topo


class TopoSharedMarkerTest(unittest.TestCase):
    def source(self, marker=True):
        image=Image.new("RGB",(400,400),"white")
        draw=ImageDraw.Draw(image)
        draw.line([(100,340),(200,100),(300,340)],fill="red",width=3)
        if marker:
            draw.ellipse((195,95,205,105),fill="red")
        return image

    def labels(self):
        return [{"regionId":f"source-label-{index}","text":str(index),"alternatives":[],
            "boundingBox":{"x":x/400,"y":350/400,"width":20/400,"height":20/400}}
            for index,x in ((1,90),(2,290))]

    def test_two_labelled_routes_share_printed_marker_without_merging_identities(self):
        result=detect_topo(self.source(),asset_sha256="a"*64,labels=self.labels())
        self.assertEqual(len(result["features"]),2,result)
        self.assertEqual({f["displayLabel"] for f in result["features"]},{"1","2"})
        self.assertTrue(any(i["code"]=="shared_source_marker_requires_visual_review" for i in result["issues"]))
        for feature in result["features"]:
            self.assertEqual(feature["disposition"],"unresolved")
            self.assertNotIn("target",feature)
            self.assertEqual(len(feature["polylines"]),1)
            endpoints=(feature["polylines"][0][0],feature["polylines"][0][-1])
            self.assertLessEqual(min(math.dist([p[0]*400,p[1]*400],[200,100]) for p in endpoints),4)

    def test_missing_marker_or_labels_never_imply_shared_route_interpretation(self):
        for image,labels in ((self.source(False),self.labels()),(self.source(),[]),
                             (self.source(),self.labels()[:1]),
                             (self.source(),[self.labels()[0],{**self.labels()[1],"text":"1"}])):
            with self.subTest(labels=labels):
                result=detect_topo(image,asset_sha256="a"*64,labels=labels)
                self.assertEqual(len(result["features"]),1,result)
                self.assertFalse(any(i["code"]=="shared_source_marker_requires_visual_review" for i in result["issues"]))

    def test_multiple_source_markers_or_conflicting_label_regions_keep_ambiguity(self):
        multiple=self.source()
        ImageDraw.Draw(multiple).ellipse((133,239,143,249),fill="red")
        missing=[{key:value for key,value in label.items() if key!="regionId"} for label in self.labels()]
        for image,labels in ((multiple,self.labels()),(self.source(),missing),
                (self.source(),[self.labels()[0],{**self.labels()[1],"regionId":"source-label-1"}])):
            with self.subTest(labels=labels):
                result=detect_topo(image,asset_sha256="a"*64,labels=labels)
                self.assertEqual(len(result["features"]),1,result)
                self.assertFalse(any(i["code"]=="shared_source_marker_requires_visual_review" for i in result["issues"]))

    def test_split_keeps_two_source_endpoint_bindings_when_route_starts_are_close(self):
        image=Image.new("RGB",(400,400),"white");draw=ImageDraw.Draw(image)
        draw.line([(185,340),(120,250),(200,100),(280,250),(215,340)],fill="red",width=3)
        draw.ellipse((195,95,205,105),fill="red")
        labels=[{**label,"boundingBox":{"x":x/400,"y":340/400,"width":20/400,"height":20/400}}
            for label,x in zip(self.labels(),(175,205))]
        result=detect_topo(image,asset_sha256="a"*64,labels=labels)
        self.assertEqual(len(result["features"]),2,result)
        self.assertEqual({f["displayLabel"] for f in result["features"]},{"1","2"})

    def test_shared_marker_does_not_bypass_endpoint_rival_margin(self):
        image=Image.new("RGB",(400,400),"white");draw=ImageDraw.Draw(image)
        draw.line([(185,340),(120,250),(200,100),(280,250),(215,340)],fill="red",width=3)
        draw.ellipse((195,95,205,105),fill="red")
        # Both labels are almost equally close to both starts. A shared marker
        # must not manufacture a confident label binding from their ordering.
        labels=[{**label,"boundingBox":{"x":x/400,"y":360/400,"width":20/400,"height":20/400}}
            for label,x in zip(self.labels(),(175,205))]
        result=detect_topo(image,asset_sha256="a"*64,labels=labels)
        self.assertEqual(len(result['features']),1,result)
        self.assertFalse(any(i['code']=='shared_source_marker_requires_visual_review' for i in result['issues']))


if __name__=="__main__":
    unittest.main()
