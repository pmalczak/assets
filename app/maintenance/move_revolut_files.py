# -*- coding: utf-8 -*-
from __future__ import annotations

__author__ = "pmalczak@gmail.com"

import os
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from app_proc.data_root import get_online_data_root
from importers.revolut.account_data_model import RevolutAccountFile
from importers.revolut.account_statement_pdf import (
    convert_revolut_account_statement_pdf,
    is_revolut_account_statement_pdf,
)
from importers.revolut.deposit_data_model import RevolutDepositFile
from importers.revolut.savings_statement import (
    SAVINGS_STATEMENT_PREFIX,
    detect_savings_currency,
    is_savings_statement_filename,
    normalize_savings_statement,
    parse_savings_period,
)
from maintenance.move_downloaded_results import (
    ACTION_DELETED_EMPTY,
    ACTION_MOVED,
    ACTION_SKIPPED,
    KIND_REVOLUT,
    MoveResult,
)

download_dir = {'p_re': 'Dropbox/INWESTYCJE/download/pm',
                'g_re': 'Dropbox/INWESTYCJE/download/gm'}

_TRADING_PREFIXES = ('trading-account-statement', 'trading-pnl-statement')
# Stem pliku depozytu Revolut = UUID (bez `_`); inne nazwy bez `_` → skip
# (Trade Republic `Eksport transakcji` przenosi move_traderepublic_files wcześniej).
_DEPOSIT_UUID_STEM = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

KIND_ACCOUNT_PDF = "account_pdf"
KIND_ACCOUNT_CSV = "account_csv"
KIND_TRADING = "trading"
KIND_DEPOSIT = "deposit"
KIND_SAVINGS = "savings"
KIND_SKIP = "skip"


@dataclass(frozen=True)
class RevolutInboxItem:
    path: Path
    kind: str


def broker_asset_id(file_owner: str) -> str:
    return f'{file_owner}_robo'


def is_revolut_deposit_filename(stem: str) -> bool:
    return bool(_DEPOSIT_UUID_STEM.fullmatch(stem))


def list_revolut_inbox_files(download_assets: Path) -> list[RevolutInboxItem]:
    """Jedyna klasyfikacja inboxa Revolut (PDF → CSV); używana przez move i count."""
    if not download_assets.is_dir():
        return []
    items: list[RevolutInboxItem] = []
    for path in sorted(download_assets.glob("*.pdf")):
        kind = (
            KIND_ACCOUNT_PDF
            if is_revolut_account_statement_pdf(path)
            else KIND_SKIP
        )
        items.append(RevolutInboxItem(path=path, kind=kind))
    for path in sorted(download_assets.glob("*.csv")):
        items.append(RevolutInboxItem(path=path, kind=_classify_revolut_csv(path)))
    return items


def count_revolut_inbox_files(download_assets: Path) -> int:
    """Liczba plików inboxa, które procedura importu weźmie (bez SKIP)."""
    return sum(1 for item in list_revolut_inbox_files(download_assets) if item.kind != KIND_SKIP)


def _classify_revolut_csv(path: Path) -> str:
    prefix = path.stem.split("_", 1)[0]
    if prefix == "account-statement":
        return KIND_ACCOUNT_CSV
    if prefix in _TRADING_PREFIXES:
        return KIND_TRADING
    if is_revolut_deposit_filename(path.stem):
        return KIND_DEPOSIT
    if prefix == SAVINGS_STATEMENT_PREFIX or is_savings_statement_filename(path.name):
        return KIND_SAVINGS
    return KIND_SKIP


def move_revolut_files(
    dropbox_cash_pool,
    file_owner: str,
    assets_root: Path | None = None,
) -> list[MoveResult]:
    assert file_owner in ('p_re', 'g_re')

    download_assets = Path().home() / download_dir[file_owner]
    assert download_assets.is_dir()
    assets_root = assets_root or get_online_data_root()

    results: list[MoveResult] = []
    for item in list_revolut_inbox_files(download_assets):
        if item.kind == KIND_ACCOUNT_PDF:
            results.extend(_move_account_pdf(item.path, file_owner, dropbox_cash_pool))
        elif item.kind == KIND_ACCOUNT_CSV:
            results.extend(_move_account_file(item.path, file_owner, dropbox_cash_pool))
        elif item.kind == KIND_TRADING:
            results.append(_move_trading_file(item.path, file_owner, assets_root))
        elif item.kind == KIND_DEPOSIT:
            results.append(_move_deposit_file(item.path, file_owner, dropbox_cash_pool))
        elif item.kind == KIND_SAVINGS:
            results.append(_move_savings_file(item.path, file_owner, dropbox_cash_pool))
        else:
            results.append(
                MoveResult(
                    source=item.path,
                    destination=None,
                    action=ACTION_SKIPPED,
                    kind=KIND_REVOLUT,
                )
            )
    return results


def _move_account_pdf(
    file: Path, file_owner: str, dropbox_cash_pool: Path
) -> list[MoveResult]:
    """PDF → CSV (mtime z PDF) → split jak CSV; PDF do cash_pool/{owner}/."""
    csv_path = convert_revolut_account_statement_pdf(file, out_dir=file.parent)
    results = _move_account_file(csv_path, file_owner, dropbox_cash_pool)

    staging = Path(dropbox_cash_pool) / file_owner
    staging.mkdir(parents=True, exist_ok=True)
    pdf_dest = staging / file.name
    if pdf_dest.exists():
        pdf_dest.unlink()
    file.rename(pdf_dest)
    results.append(
        MoveResult(
            source=file,
            destination=pdf_dest,
            action=ACTION_MOVED,
            kind=KIND_REVOLUT,
        )
    )
    return results


def _move_trading_file(file: Path, file_owner: str, assets_root: Path) -> MoveResult:
    if _is_trading_file_empty(file):
        file.unlink()
        return MoveResult(
            source=file,
            destination=None,
            action=ACTION_DELETED_EMPTY,
            kind=KIND_REVOLUT,
        )

    target_dir = assets_root / broker_asset_id(file_owner)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / file.name
    file.rename(target)
    return MoveResult(
        source=file,
        destination=target,
        action=ACTION_MOVED,
        kind=KIND_REVOLUT,
    )


def _is_trading_file_empty(file: Path) -> bool:
    prefix = file.stem.split('_')[0]
    if prefix == 'trading-account-statement':
        df = pd.read_csv(file)
        return df.empty
    # PnL: sekcje + nagłówki bez wierszy danych (linia zaczynająca się od cyfry = data)
    text = file.read_text(encoding='utf-8-sig')
    return not any(line and line[0].isdigit() for line in text.splitlines())


def _move_account_file(
    file: Path, file_owner: str, dropbox_cash_pool: Path
) -> list[MoveResult]:
    """Przenieś account-statement; przy wielu walutach — split do osobnych katalogów."""
    mtime = file.stat().st_mtime
    df = pd.read_csv(file)
    check_df = df.copy()
    check_df[RevolutAccountFile.FILE_DATE] = ''
    RevolutAccountFile.check_structure(check_df)

    if df.empty:
        file.unlink()
        return [
            MoveResult(
                source=file,
                destination=None,
                action=ACTION_DELETED_EMPTY,
                kind=KIND_REVOLUT,
            )
        ]

    currencies = account_currencies(df)
    if len(currencies) == 1:
        currency = currencies[0]
        target_dir = dropbox_cash_pool / f'{file_owner}_{currency}'
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / file.name
        file.rename(target)
        return [
            MoveResult(
                source=file,
                destination=target,
                action=ACTION_MOVED,
                kind=KIND_REVOLUT,
            )
        ]

    results: list[MoveResult] = []
    currency_col = df[RevolutAccountFile.CURRENCY].astype(str).str.strip().str.lower()
    for currency in currencies:
        subset = df.loc[currency_col == currency]
        if subset.empty:
            continue
        target_dir = dropbox_cash_pool / f'{file_owner}_{currency}'
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / file.name
        subset.to_csv(target, index=False)
        os.utime(target, (mtime, mtime))
        results.append(
            MoveResult(
                source=file,
                destination=target,
                action=ACTION_MOVED,
                kind=KIND_REVOLUT,
            )
        )
    file.unlink()
    return results


def _move_deposit_file(
    file: Path, file_owner: str, dropbox_cash_pool: Path
) -> MoveResult:
    df = pd.read_csv(file)
    df = RevolutDepositFile.normalize_dtypes(df)
    df[RevolutDepositFile.FILE_DATE] = ''
    RevolutDepositFile.check_structure(df)

    if df.empty:
        file.unlink()
        return MoveResult(
            source=file,
            destination=None,
            action=ACTION_DELETED_EMPTY,
            kind=KIND_REVOLUT,
        )

    currency = get_account_currency(df)
    target_dir = dropbox_cash_pool / f'{file_owner}_{currency}'
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / file.name
    file.rename(target)
    return MoveResult(
        source=file,
        destination=target,
        action=ACTION_MOVED,
        kind=KIND_REVOLUT,
    )


def _move_savings_file(file: Path, file_owner: str, dropbox_cash_pool: Path) -> MoveResult:
    raw = pd.read_csv(file)
    if raw.empty:
        file.unlink()
        return MoveResult(
            source=file,
            destination=None,
            action=ACTION_DELETED_EMPTY,
            kind=KIND_REVOLUT,
        )

    period_start, period_end = parse_savings_period(file)
    currency = detect_savings_currency(raw)
    # Walidacja normalizacji przed przeniesieniem (nie zapisujemy znormalizowanego CSV).
    normalized = normalize_savings_statement(raw, period_start=period_start, period_end=period_end)
    if normalized.empty:
        file.unlink()
        return MoveResult(
            source=file,
            destination=None,
            action=ACTION_DELETED_EMPTY,
            kind=KIND_REVOLUT,
        )

    target_dir = dropbox_cash_pool / f'{file_owner}_{currency}'
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / file.name
    file.rename(target)
    return MoveResult(
        source=file,
        destination=target,
        action=ACTION_MOVED,
        kind=KIND_REVOLUT,
    )


def account_currencies(df: pd.DataFrame) -> list[str]:
    values = (
        df[RevolutAccountFile.CURRENCY]
        .dropna()
        .astype(str)
        .str.strip()
        .str.lower()
    )
    return sorted(c for c in values.unique().tolist() if c)


def get_account_currency(df: pd.DataFrame) -> str:
    result = account_currencies(df)
    assert len(result) == 1
    return result[0]
