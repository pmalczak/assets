# -*- coding: utf-8 -*-
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from importers.revolut.account_data_model import RevolutAccountFile
from maintenance.move_downloaded_results import ACTION_MOVED, ACTION_SKIPPED
from maintenance.move_revolut_files import (
    KIND_SKIP,
    count_revolut_inbox_files,
    list_revolut_inbox_files,
    move_revolut_files,
)

ACCOUNT_HEADER = (
    "Rodzaj,Produkt,Data rozpoczęcia,Data zrealizowania,Opis,Kwota,Opłata,Waluta,State,Saldo\n"
)

# Skrót fixture multi-waluta (jak download/pm/x/account-statement_…_b7a7a9).
_MULTI_CURRENCY_CSV = (
    ACCOUNT_HEADER
    + "Przelew,Bieżące,2026-10-07 20:33:01,2026-10-07 20:33:01,To Robo portfolio,-5000.00,0.00,EUR,ZAKOŃCZONO,32043.05\n"
    + "Wymiana,Bieżące,2026-10-22 12:08:59,2026-10-22 12:08:59,Wymiana na PLN,-5000.00,0.00,EUR,ZAKOŃCZONO,27043.05\n"
    + "Płatność kartą,Bieżące,2026-10-01 20:24:00,2026-10-02 06:05:09,Biedronka,-187.11,0.00,PLN,ZAKOŃCZONO,7988.80\n"
    + "Płatność kartą,Bieżące,2026-10-01 19:12:19,2026-10-02 06:17:34,Centrum Medyczne OMNI Clinic,-450.00,0.00,PLN,ZAKOŃCZONO,7538.80\n"
    + "Wymiana,Bieżące,2026-10-22 12:08:59,2026-10-22 12:08:59,Wymiana na PLN,21800.00,0.00,PLN,ZAKOŃCZONO,21849.14\n"
)

_PDF_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "revolut_account_pdf"
    / "2026_11_01_account-statement_2026-10-01_2026-10-31_pl-pl_092cc2.pdf"
)


class MoveAccountStatementTests(unittest.TestCase):
    def _run_move(self, home: Path, filename: str, content: str):
        download = home / "Dropbox" / "INWESTYCJE" / "download" / "pm"
        cash_pool = home / "Dropbox" / "INWESTYCJE" / "cash_pool"
        download.mkdir(parents=True)
        cash_pool.mkdir(parents=True)

        src = download / filename
        src.write_text(content, encoding="utf-8")

        with patch("pathlib.Path.home", return_value=home):
            results = move_revolut_files(cash_pool, "p_re", assets_root=home / "assets")

        return src, cash_pool, results

    def test_mono_currency_renames_to_currency_folder(self):
        row = (
            "Transfer,Bieżące,2026-01-01 00:00:00,2026-01-02 00:00:00,"
            "Test,10,0,EUR,ZAKOŃCZONO,10\n"
        )
        name = "account-statement_2026-01-01_2026-01-31_pl-pl_mono.csv"
        with tempfile.TemporaryDirectory() as tmp:
            src, cash_pool, results = self._run_move(
                Path(tmp), name, ACCOUNT_HEADER + row
            )
            moved = [r for r in results if r.action == ACTION_MOVED]
            self.assertEqual(len(moved), 1)
            self.assertFalse(src.exists())
            dest = cash_pool / "p_re_eur" / name
            self.assertTrue(dest.is_file())
            self.assertEqual(moved[0].destination, dest)

    def test_multi_currency_splits_into_currency_folders(self):
        name = "account-statement_2026-10-01_2026-10-31_pl-pl_b7a7a9.csv"
        with tempfile.TemporaryDirectory() as tmp:
            src, cash_pool, results = self._run_move(
                Path(tmp), name, _MULTI_CURRENCY_CSV
            )
            moved = [r for r in results if r.action == ACTION_MOVED]
            self.assertEqual(len(moved), 2)
            self.assertFalse(src.exists())

            pln = cash_pool / "p_re_pln" / name
            eur = cash_pool / "p_re_eur" / name
            self.assertTrue(pln.is_file())
            self.assertTrue(eur.is_file())

            pln_df = pd.read_csv(pln)
            eur_df = pd.read_csv(eur)
            self.assertEqual(len(eur_df), 2)
            self.assertEqual(len(pln_df), 3)
            self.assertEqual(
                set(eur_df[RevolutAccountFile.CURRENCY].str.upper()), {"EUR"}
            )
            self.assertEqual(
                set(pln_df[RevolutAccountFile.CURRENCY].str.upper()), {"PLN"}
            )

    def test_account_statement_pdf_converts_splits_and_archives(self):
        self.assertTrue(_PDF_FIXTURE.is_file(), f"brak fixture PDF: {_PDF_FIXTURE}")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            download = home / "Dropbox" / "INWESTYCJE" / "download" / "pm"
            cash_pool = home / "Dropbox" / "INWESTYCJE" / "cash_pool"
            download.mkdir(parents=True)
            cash_pool.mkdir(parents=True)

            src_pdf = download / _PDF_FIXTURE.name
            shutil.copy2(_PDF_FIXTURE, src_pdf)
            pdf_mtime = src_pdf.stat().st_mtime

            with patch("pathlib.Path.home", return_value=home):
                results = move_revolut_files(
                    cash_pool, "p_re", assets_root=home / "assets"
                )

            moved = [r for r in results if r.action == ACTION_MOVED]
            self.assertFalse(src_pdf.exists())
            self.assertFalse(
                (download / "account-statement_2026-10-01_2026-10-31_pl-pl_092cc2.csv").exists()
            )

            csv_name = "account-statement_2026-10-01_2026-10-31_pl-pl_092cc2.csv"
            pln = cash_pool / "p_re_pln" / csv_name
            eur = cash_pool / "p_re_eur" / csv_name
            archived = cash_pool / "p_re" / _PDF_FIXTURE.name
            self.assertTrue(pln.is_file())
            self.assertTrue(eur.is_file())
            self.assertTrue(archived.is_file())
            self.assertEqual(len(pd.read_csv(pln)), 17)
            self.assertEqual(len(pd.read_csv(eur)), 6)
            self.assertAlmostEqual(pln.stat().st_mtime, pdf_mtime, delta=1.0)
            self.assertAlmostEqual(eur.stat().st_mtime, pdf_mtime, delta=1.0)
            self.assertTrue(any(r.destination == archived for r in moved))

    def test_unknown_pdf_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            download = home / "Dropbox" / "INWESTYCJE" / "download" / "pm"
            cash_pool = home / "Dropbox" / "INWESTYCJE" / "cash_pool"
            download.mkdir(parents=True)
            cash_pool.mkdir(parents=True)
            other = download / "consolidated-statement-v2_x.pdf"
            other.write_bytes(b"%PDF-1.4")

            with patch("pathlib.Path.home", return_value=home):
                results = move_revolut_files(
                    cash_pool, "p_re", assets_root=home / "assets"
                )

            self.assertTrue(other.exists())
            self.assertEqual(results[0].action, ACTION_SKIPPED)

    def test_move_uses_same_inbox_list_as_count(self):
        row = (
            "Transfer,Bieżące,2026-01-01 00:00:00,2026-01-02 00:00:00,"
            "Test,10,0,EUR,ZAKOŃCZONO,10\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            download = home / "Dropbox" / "INWESTYCJE" / "download" / "pm"
            cash_pool = home / "Dropbox" / "INWESTYCJE" / "cash_pool"
            download.mkdir(parents=True)
            cash_pool.mkdir(parents=True)

            account = download / "account-statement_2026-01-01_2026-01-31_pl-pl_x.csv"
            trading = download / "trading-account-statement_2026-01-01_2026-01-31.csv"
            unknown = download / "noise.csv"
            account.write_text(ACCOUNT_HEADER + row, encoding="utf-8")
            trading.write_text("Date,Ticker\n", encoding="utf-8")
            unknown.write_text("x", encoding="utf-8")

            before = list_revolut_inbox_files(download)
            importable = [i.path for i in before if i.kind != KIND_SKIP]
            self.assertEqual(count_revolut_inbox_files(download), 2)
            self.assertEqual(set(importable), {account, trading})

            with patch("pathlib.Path.home", return_value=home):
                results = move_revolut_files(
                    cash_pool, "p_re", assets_root=home / "assets"
                )

            source_paths = {r.source for r in results}
            self.assertTrue({account, trading}.issubset(source_paths))
            self.assertIn(unknown, source_paths)
            self.assertEqual(
                {r.source for r in results if r.action != ACTION_SKIPPED},
                {account, trading},
            )


if __name__ == "__main__":
    unittest.main()
