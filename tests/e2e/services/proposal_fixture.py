"""Generate a two-route synthetic PDF inside the disposable QA container."""
from pathlib import Path
import os
import pikepdf

destination = Path("/fixtures/proposal-guide.pdf")
with pikepdf.Pdf.new() as pdf:
    pdf.docinfo["/Subject"] = os.environ.get("QA_FIXTURE_VARIANT", "proposal-stamp-fixture-v1")
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                          BaseFont=pikepdf.Name.Helvetica))))
    page.Contents = pdf.make_stream(b"""BT /F1 14 Tf 50 740 Td
(Rockingest E2E Test Guide) Tj 0 -35 Td
(Test Boulder) Tj 0 -35 Td
(1. Moonlit Arete V4) Tj 0 -30 Td
(2. Sunlit Slab V5) Tj ET
""")
    pdf.save(destination)
destination.chmod(0o644)
