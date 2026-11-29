import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from compare_foreground_guide import published_route
from foreground_verified_text import explicit_unnamed_header
from numbered_boulder_pdf import entries, placeholder_description
from numbered_photo_lines import ink_parts, trace


class PrintedGuideTests(unittest.TestCase):
    def test_diagonal_dashes_can_set_the_print_size(self):
        image=np.full((260,300,3),58,np.uint8)
        start=np.array([238.,214.])
        direction=np.array([-1.,-1.])/np.sqrt(2)
        for i in range(8):
            a=start+i*30*direction
            b=a+18*direction
            cv2.line(image,tuple(np.rint(a).astype(int)),tuple(np.rint(b).astype(int)),(255,255,0),4)
        picture=Image.fromarray(image)
        font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",27)
        ImageDraw.Draw(picture).text((245,191),"9",font=font,fill=(255,255,0))
        rgb=np.array(picture)
        self.assertEqual([g["number"] for g in ink_parts(rgb)[0]],["9"])
        line,=trace(rgb)
        self.assertEqual(line["number"],"9")
        self.assertLess(np.linalg.norm(np.array(line["points"][0])-start),7)
        self.assertLess(np.linalg.norm(np.array(line["points"][-1])-(start+228*direction)),7)

    def test_placeholder_descriptions_and_named_variants_keep_their_evidence(self):
        panel,=entries("Boulder A\n1. ? - V\nddfdfsdfsd\n2. Main - 7c\nStand start from pinch is 7b+ and is called High Start.")
        blank,main=panel["entries"]
        self.assertTrue(explicit_unnamed_header(blank["header"]))
        self.assertIsNone(blank["name"])
        self.assertIsNone(blank["description"])
        self.assertEqual(blank["placeholderDescription"],"ddfdfsdfsd")
        self.assertFalse(placeholder_description("Start on the shelf"))
        self.assertEqual(main["grade"],"7c")
        self.assertEqual(main["variants"],[dict(start="Stand start from pinch",grade="7b+",name="High Start",
                                               quote="Stand start from pinch is 7b+ and is called High Start")])

    def test_native_display_number_identifies_a_single_climb_on_its_photo(self):
        route=dict(climbId="climb-C3",number=1,labelDrawn=True)
        item=dict(id="render",publication=dict(photoSha256="clean",expectedClimbIds=["climb-C3"],routes=[route]))
        self.assertEqual(published_route([item],"clean","climb-C3"),(item,route))
        with self.assertRaisesRegex(ValueError,"unavailable"):
            published_route([item],"another-photo","climb-C3")
        item["publication"]["routes"].append({**route,"climbId":"climb-C4"})
        with self.assertRaisesRegex(ValueError,"displayed number"):
            published_route([item],"clean","climb-C3")


if __name__=="__main__":
    unittest.main()
