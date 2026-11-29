import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from site_inventory import frozen_guidebook
from check_frozen_site_tables import compare_tables


class FrozenWebsiteTests(unittest.TestCase):
    def test_native_cells_and_pagination_citations_are_measured_separately(self):
        fields={"Name":"A | B","Grade":"6b"}
        headers=list(fields)
        table={"tableIndex":0,"headers":headers,"rows":[{"rowIndex":0,"statePage":2,"stateRow":3,"fields":fields}],
               "capturedStates":[{"page":2,"htmlSha256":"state2"}]}
        page={"tables":[table],"sha256":"original"}
        block={"kind":"row","headers":headers,"sourceUrl":"site","sourceSha256":"original",
               "tablePath":"table","domPath":"table/row","stateSha256":"state2","stateRow":3,
               "html":"<dl><dt>Name</dt><dd>A | <b>B</b></dd><dt>Grade</dt><dd>6b</dd></dl>"}
        inventory={"url":"site","blocks":[block]}
        good,errors=compare_tables(page,inventory)
        self.assertEqual((good["matchedCells"],good["matchedRowCitations"],errors),(2,1,[]))
        block.update(stateRow=0,html=block["html"].replace("6b","7b"))
        bad,errors=compare_tables(page,inventory)
        self.assertEqual((bad["matchedCells"],bad["matchedRowCitations"]),(1,0))
        self.assertEqual([e["issue"] for e in errors],["row_citation","cell"])

    def test_identical_capture_alias_and_paginated_anonymous_route(self):
        url = "https://www.cabodaroca.pt/sectores/example"
        def markup(number, name):
            return (f"<table><thead><tr><th>#</th><th>Name</th><th>Grade</th></tr></thead>"
                    f"<tbody><tr><td>{number}</td><td>{name}</td><td>6b</td></tr></tbody></table>").encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"source.zip"
            with ZipFile(path, "w") as archive:
                def store(data):
                    sha = hashlib.sha256(data).hexdigest()
                    if "sha256/"+sha not in archive.namelist():
                        archive.writestr("sha256/"+sha, data)
                    return sha
                first = store(markup(1, "First"))
                second = store(markup(2, ""))
                capture = {"required": True, "complete": True, "tables": [
                    {"index": 0, "pages": 2, "declaredPages": 2, "declaredRows": 2, "rows": 2}],
                    "states": [{"table": 0, "page": i, "rows": 1, "blob": sha} for i, sha in enumerate((first, second), 1)]}
                inventory = {"url": url, "language": "pt", "originalSha256": first, "coverage": {"browser": capture},
                             "blocks": [{"kind": "row", "text": "untrusted extracted answer"}]}
                document = {"url": url, "language": "pt", "inventory": store(json.dumps(inventory).encode())}
                archive.writestr("manifest.json", json.dumps({"recipe": "website-guidebook-v4", "documents": [document, document]}))
            pages, source = frozen_guidebook(path, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(len(pages), 1)
        self.assertEqual(source["identicalRepeats"][0]["firstManifestIndex"], 0)
        table, = pages[0]["tables"]
        self.assertEqual(table["initialHtmlRows"], 1)
        self.assertEqual([r["fields"]["Name"] for r in table["rows"]], ["First", ""])
        self.assertEqual([(r["statePage"], r["stateRow"]) for r in table["rows"]], [(1, 0), (2, 0)])
        self.assertEqual(table["capturedStates"][1]["htmlSha256"], second)


if __name__ == "__main__":
    unittest.main()
