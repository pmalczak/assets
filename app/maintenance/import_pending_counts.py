# -*- coding: utf-8 -*-
"""Liczba plików w inboxach gotowych do Import wyciągów — tylko ``len(list_*)``."""
from __future__ import annotations

from pathlib import Path

from app_proc.data_root import get_online_data_root
from maintenance.move_degiro_files import list_degiro_package_files
from maintenance.move_mbank_files import get_downloaded
from maintenance.move_obligacje_files import list_obligacje_source_files
from maintenance.move_revolut_files import (
    count_revolut_inbox_files,
    download_dir as revolut_download_dir,
)
from maintenance.move_traderepublic_files import (
    DOWNLOAD_PM,
    list_traderepublic_source_files,
)
from maintenance.move_xtb_files import list_xtb_source_exports


def pending_import_counts(
    *,
    assets_root: Path | None = None,
    downloads: Path | None = None,
    home: Path | None = None,
) -> dict[str, int]:
    """Mapa ``konto`` → liczba plików z tej samej listy co procedura importu."""
    home_root = home if home is not None else Path.home()
    download = downloads if downloads is not None else home_root / "Downloads"
    assets = assets_root if assets_root is not None else get_online_data_root()
    return {
        "mBank": _count_mbank(download, assets),
        "Revolut pm": count_revolut_inbox_files(home_root / revolut_download_dir["p_re"]),
        "Revolut gm": count_revolut_inbox_files(home_root / revolut_download_dir["g_re"]),
        "Trade Republic": len(list_traderepublic_source_files(home_root / DOWNLOAD_PM)),
        "obligacje skarbowe": len(list_obligacje_source_files(download)),
        "DEGIRO": len(list_degiro_package_files(download)),
        "XTB": len(list_xtb_source_exports(download)),
    }


def _count_mbank(download: Path, assets: Path) -> int:
    total = 0
    for inbox in (download, assets):
        if inbox.is_dir():
            total += len(get_downloaded(inbox))
    return total
