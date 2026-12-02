import unittest

from rockingest_engine.web_sector_reading import described_rocks, published_restrictions, read_sector


def row(place, label, name, grade="V"):
    return {"kind":"row", "headers":["Sub Sector", "#", "Route Name", "Grade"],
            "cellValues":[place,label,name,grade], "key":place+label, "sourceUrl":"archive", "sourceSha256":"html"}


def photo(slot, title, caption):
    return {"kind":"image", "key":str(slot), "sourceUrl":"archive", "sourceSha256":"html",
            "galleryItem":{"title":title,"caption":caption,"index":slot-1,"slug":str(slot)}}


def reading(*blocks):
    return read_sector([{"language":"pt","blocks":blocks}])


class WebsiteSectorTests(unittest.TestCase):
    def test_sport_overview_needs_the_same_wall_number_name_grade_and_author(self):
        route=row("North","1","Crack")
        route["headers"].append("Opened by")
        route["cellValues"].append("Author")
        overview={**route,"headers":["#","Route Name","Grade","Opened by"],
                  "cellValues":["1","Crack","V","Author"],"headings":["North"],"key":"overview"}
        def links():
            return read_sector([{"language":"pt","blocks":[route]}],[{"language":"pt","blocks":[overview]}])["tableClimbs"][0]["overview"]
        self.assertEqual(links()[0]["citation"]["block"],"overview")
        overview["cellValues"][-1]="Another author"
        self.assertEqual(links(),[])

    def test_conflicting_numbers_leave_unrelated_climbs_readable(self):
        first=row("North","1","Crack")
        second={**row("North","1","Slab"),"key":"other-row"}
        result=reading(first,second,row("North","2","Corner"),photo(1,"North","1\tSlab\tV\n2\tCorner\tV"))
        a,b,clear=result["tableClimbs"]
        self.assertEqual([a["identityHold"],b["identityHold"]],["repeated_number_within_subsector"]*2)
        self.assertEqual(clear["legends"][0]["label"],"2")
        self.assertEqual(result["unresolvedLegends"][0]["code"],"repeated_number_within_subsector")

    def test_scoped_restrictions_must_match_the_displayed_section(self):
        record = {"notes": "Restrictions\nMain wall closed in May.\nOther sectors\nGroups of four.\nOther comments\nBolts."}
        document = {"language": "en", "blocks": [{"kind": "text", "key": "access",
                    "text": "Restrictions Main wall closed in May. Other sectors Groups of four. Other comments Bolts."}]}
        self.assertEqual(published_restrictions(document, record)["text"],
                         "Main wall closed in May. Other sectors Groups of four.")
        record["notes"] = record["notes"].replace("four", "six")
        self.assertIsNone(published_restrictions(document, record))

    def test_local_labels_and_gallery_only_variation(self):
        result = reading(row("Cima","1","?"), row("Baixo","1","?"),
                         photo(2,"Cima - centro","1\t?\tV\n1.1\t?\t6B"))
        self.assertEqual([(e["place"],len(e["legends"])) for e in result["tableClimbs"]],[("Cima",1),("Baixo",0)])
        self.assertEqual([(e["place"],e["label"],e["name"]) for e in result["legendOnlyReadings"]],[("Cima","1.1",None)])

    def test_featured_local_number_does_not_replace_table_identity(self):
        result = reading(row("Cima","1","Abelha"),row("Cima","7","Pedra"),
                         photo(2,"Cima best off","1\tPedra (10 m)\tV"))
        self.assertEqual([(e["label"],[r["label"] for r in e["legends"]]) for e in result["tableClimbs"]],
                         [("1",[]),("7",["1"])])

    def test_spelling_variant_needs_scope_number_and_grade(self):
        result = reading(row("Vale de Ordes","1","Aresta","?"),row("Outro","1","Aresta"),
                         photo(3,"Vale Ordes","1\tAresta V\t?"),photo(4,"Vale Ordes","1\tAretsa\t6a"))
        self.assertEqual([r["slot"] for r in result["tableClimbs"][0]["legends"]],[3])
        self.assertEqual([r["slot"] for r in result["unresolvedLegends"]],[4])

    def test_only_explicit_physical_descriptions(self):
        found = described_rocks([{"kind":"text", "key":"1", "text":
            "A / VALE Um pequeno setor acima das casas. B / BICOS Um bloco no topo. C / SETOR PERDIDO Uma parede escondida."}])
        self.assertEqual({k:r["kind"] for k,r in found.items()},{"bicos":"boulder","perdido":"cliff"})


if __name__ == "__main__":
    unittest.main()
