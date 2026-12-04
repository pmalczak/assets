# -*- coding: utf-8 -*-
import tempfile
import unittest
from pathlib import Path

from maintenance.import_pending_counts import pending_import_counts
from maintenance.move_degiro_files import list_degiro_package_files
from maintenance.move_obligacje_files import list_obligacje_source_files
from maintenance.move_revolut_files import (
    KIND_SKIP,
    count_revolut_inbox_files,
    list_revolut_inbox_files,
)
from maintenance.move_traderepublic_files import list_traderepublic_source_files
from maintenance.move_xtb_files import list_xtb_source_exports


class PendingImportCountsTests(unittest.TestCase):
    def test_counts_matching_inbox_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloads = root / "Downloads"
            assets = root / "assets"
            pm = root / "Dropbox" / "INWESTYCJE" / "download" / "pm"
            gm = root / "Dropbox" / "INWESTYCJE" / "download" / "gm"
            for path in (downloads, assets, pm, gm):
                path.mkdir(parents=True)

            # mBank: Downloads + luźne w assets (stem 22: 8_6_6)
            (downloads / "abcd4448_240101_240201.csv").write_text("x", encoding="utf-8")
            (assets / "efgh5555_240301_240401.csv").write_text("x", encoding="utf-8")
            (downloads / "not_mbank.csv").write_text("x", encoding="utf-8")

            (pm / "Eksport transakcji.csv").write_text("x", encoding="utf-8")
            (pm / "account-statement_2026-01-01_2026-01-31.csv").write_text(
                "x", encoding="utf-8"
            )
            (pm / "unknown.csv").write_text("x", encoding="utf-8")
            (gm / "trading-account-statement_2026-01-01_2026-01-31.csv").write_text(
                "x", encoding="utf-8"
            )

            (downloads / "StanRachunkuRejestrowego_foo.xls").write_text("x", encoding="utf-8")
            (downloads / "HistoriaDyspozycji.xls").write_text("x", encoding="utf-8")
            (downloads / "Portfolio.csv").write_text("x", encoding="utf-8")
            (downloads / "Transactions.csv").write_text("x", encoding="utf-8")
            (downloads / "55260027_2026-01-01_2026-01-31.zip").write_bytes(b"PK\x03\x04")

            counts = pending_import_counts(
                assets_root=assets, downloads=downloads, home=root
            )

            self.assertEqual(counts["mBank"], 2)
            self.assertEqual(counts["Revolut pm"], 1)
            self.assertEqual(counts["Revolut gm"], 1)
            self.assertEqual(counts["Trade Republic"], 1)
            self.assertEqual(counts["obligacje skarbowe"], 2)
            self.assertEqual(counts["DEGIRO"], 2)
            self.assertEqual(counts["XTB"], 1)

            # Count == len(shared list_*) for the same inbox.
            self.assertEqual(
                counts["Revolut pm"], count_revolut_inbox_files(pm)
            )
            self.assertEqual(
                counts["Revolut gm"], count_revolut_inbox_files(gm)
            )
            self.assertEqual(
                counts["Trade Republic"],
                len(list_traderepublic_source_files(pm)),
            )
            self.assertEqual(
                counts["obligacje skarbowe"],
                len(list_obligacje_source_files(downloads)),
            )
            self.assertEqual(
                counts["DEGIRO"], len(list_degiro_package_files(downloads))
            )
            self.assertEqual(
                counts["XTB"], len(list_xtb_source_exports(downloads))
            )

    def test_revolut_pdf_counts_as_one_inbox_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            pm = Path(tmp) / "pm"
            pm.mkdir()
            pdf = pm / "2026_11_01_account-statement_2026-10-01_2026-10-31_pl-pl_092cc2.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            (pm / "unknown.csv").write_text("x", encoding="utf-8")

            items = list_revolut_inbox_files(pm)
            self.assertEqual(count_revolut_inbox_files(pm), 1)
            importable = [i for i in items if i.kind != KIND_SKIP]
            self.assertEqual(len(importable), 1)
            self.assertEqual(importable[0].path, pdf)


if __name__ == "__main__":
    unittest.main()
