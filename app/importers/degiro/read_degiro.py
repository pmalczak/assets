# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pandas as pd

from data_step.data_step import DATA_STEP
from importers.degiro.data_model import (
    ACCOUNT_PREFIX,
    PORTFOLIO_PREFIX,
    TRANSACTIONS_PREFIX,
    DegiroAccountFile,
    DegiroPortfolioFile,
    DegiroTransactionsFile,
)
from importers.period_coverage import format_period_gap_warnings
from importers.statement_download_date import download_date_of

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATED_RE = re.compile(
    r"^(?P<prefix>[a-z]+)_(?P<start>\d{4}-\d{2}-\d{2})_(?P<end>\d{4}-\d{2}-\d{2})"
    r"(?:_(?P<fetched>\d{4}-\d{2}-\d{2}))?$"
)


def parse_degiro_number(value) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() == "nan":
        return None
    s = s.replace("\xa0", "").replace(" ", "")
    s = s.replace(".", "").replace(",", ".")
    s = re.sub(r"[^\d.\-]", "", s)
    if s in ("", "-", ".", "-."):
        return None
    return float(s)


def parse_degiro_date(value) -> date:
    ts = pd.to_datetime(value, format="%d-%m-%Y", errors="coerce")
    if pd.isna(ts):
        ts = pd.to_datetime(value, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"Niepoprawna data DEGIRO: {value!r}")
    return ts.date()


def is_blank_degiro_date(value) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(value, str) and not value.strip():
        return True
    return False


def period_from_account_file(path: Path) -> tuple[date, date]:
    df = read_account_csv(path)
    if df.empty:
        raise ValueError(f"Pusty Account.csv: {path}")
    dates = df[DegiroAccountFile.BOOKING_DATE].map(parse_degiro_date)
    return min(dates), max(dates)


def dated_filename(
    prefix: str,
    period_start: date,
    period_end: date,
    fetched: date | None = None,
) -> str:
    stem = f"{prefix}_{period_start.isoformat()}_{period_end.isoformat()}"
    if fetched is not None:
        stem = f"{stem}_{fetched.isoformat()}"
    return f"{stem}.csv"


def extract_period(path: Path, expected_prefix: str) -> tuple[date, date]:
    match = _DATED_RE.fullmatch(path.stem)
    if not match or match.group("prefix") != expected_prefix:
        raise ValueError(f"Unexpected DEGIRO export name: {path.name}")
    start_s, end_s = match.group("start"), match.group("end")
    if not _DATE_RE.match(start_s) or not _DATE_RE.match(end_s):
        raise ValueError(f"Unexpected DEGIRO dates in {path.name}")
    return date.fromisoformat(start_s), date.fromisoformat(end_s)


def extract_download_date(path: Path, expected_prefix: str) -> date:
    match = _DATED_RE.fullmatch(path.stem)
    if match and match.group("prefix") == expected_prefix and match.group("fetched"):
        return date.fromisoformat(match.group("fetched"))
    return download_date_of(path)


def read_portfolio_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    unnamed = [c for c in df.columns if str(c).startswith("Unnamed")]
    if unnamed:
        df = df.rename(
            columns={
                DegiroPortfolioFile.LOCAL_VALUE: DegiroPortfolioFile.LOCAL_CURRENCY,
                unnamed[0]: DegiroPortfolioFile.LOCAL_VALUE,
            }
        )
    else:
        df[DegiroPortfolioFile.LOCAL_CURRENCY] = ""
    return _normalize_portfolio(df)


def read_transactions_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    unnamed = [c for c in df.columns if str(c).startswith("Unnamed")]
    rename = {}
    if len(unnamed) >= 1:
        rename[unnamed[0]] = DegiroTransactionsFile.PRICE_CURRENCY
    if len(unnamed) >= 2:
        rename[unnamed[1]] = DegiroTransactionsFile.LOCAL_VALUE_CURRENCY
    df = df.rename(columns=rename)
    return _normalize_transactions(df)


def read_account_csv(path: Path) -> pd.DataFrame:
    headers = [
        DegiroAccountFile.BOOKING_DATE,
        DegiroAccountFile.TIME,
        DegiroAccountFile.VALUE_DATE,
        DegiroAccountFile.PRODUCT,
        DegiroAccountFile.ISIN,
        DegiroAccountFile.DESCRIPTION,
        DegiroAccountFile.RATE,
        DegiroAccountFile.CHANGE_CURRENCY,
        DegiroAccountFile.CHANGE,
        DegiroAccountFile.BALANCE_CURRENCY,
        DegiroAccountFile.BALANCE,
        DegiroAccountFile.ORDER_ID,
    ]
    df = pd.read_csv(path, skiprows=1, names=headers)
    return _normalize_account(df)


def read_degiro_portfolio(input_path: Path, asset_id: str) -> pd.DataFrame:
    resource = f"01 source/{asset_id}-portfolio.parquet"
    r = DATA_STEP.obtain_dependent(resource, _read_degiro_portfolio, input_path)
    return r.data_frame()


def read_degiro_transactions(input_path: Path, asset_id: str) -> tuple[pd.DataFrame, list[str]]:
    resource = f"01 source/{asset_id}-transactions.parquet"
    r = DATA_STEP.obtain_dependent(resource, _read_degiro_transactions, input_path)
    warnings = period_gap_warnings(_named_periods(input_path, TRANSACTIONS_PREFIX), "transactions")
    return r.data_frame(), warnings


def read_degiro_account(input_path: Path, asset_id: str) -> tuple[pd.DataFrame, list[str]]:
    resource = f"01 source/{asset_id}-account.parquet"
    r = DATA_STEP.obtain_dependent(resource, _read_degiro_account, input_path)
    warnings = period_gap_warnings(_named_periods(input_path, ACCOUNT_PREFIX), "account")
    return r.data_frame(), warnings


def latest_portfolio_as_of(portfolio_df: pd.DataFrame, valuation_date: date) -> pd.DataFrame:
    """Wybierz MTM z ``Portfolio.csv`` na datę pobrania (``FILE_DATE``), nie ``PERIOD_END``.

    ``{od}_{do}`` w nazwie pliku to okno księgowań z ``Account.csv``. Przy braku
    nowych txn ``replace_portfolio_only`` zostawia to samo ``do``, a odświeża MTM
    i ``data_wyciągu``. Filtrowanie po ``PERIOD_END`` wtedy zostawia starą datę
    wyceny mimo świeżego kursu.
    """
    if portfolio_df.empty:
        return portfolio_df.copy()
    if DegiroPortfolioFile.FILE_DATE not in portfolio_df.columns:
        return _latest_portfolio_by_period_end(portfolio_df, valuation_date)
    file_dates = pd.to_datetime(
        portfolio_df[DegiroPortfolioFile.FILE_DATE], errors="coerce"
    ).dt.date
    eligible = portfolio_df.loc[file_dates.notna() & (file_dates <= valuation_date)].copy()
    if eligible.empty:
        return eligible
    latest_file = pd.to_datetime(
        eligible[DegiroPortfolioFile.FILE_DATE], errors="coerce"
    ).max()
    latest = eligible.loc[
        pd.to_datetime(eligible[DegiroPortfolioFile.FILE_DATE], errors="coerce") == latest_file
    ].copy()
    # Jeden pobrany Portfolio.csv = jeden MTM. Gdy stary cache DATA_STEP przybił
    # ten sam FILE_DATE na wiele {od}_{do}, nie sumować pakietów — bierz najpóźniejszy do.
    if DegiroPortfolioFile.PERIOD_END in latest.columns and not latest.empty:
        latest_end = pd.to_datetime(
            latest[DegiroPortfolioFile.PERIOD_END], errors="coerce"
        ).max()
        latest = latest.loc[
            pd.to_datetime(latest[DegiroPortfolioFile.PERIOD_END], errors="coerce")
            == latest_end
        ].copy()
    return _one_portfolio_snapshot_per_end(latest)


def _latest_portfolio_by_period_end(
    portfolio_df: pd.DataFrame, valuation_date: date
) -> pd.DataFrame:
    """Fallback gdy brak ``FILE_DATE`` (testy / ręczne ramki)."""
    end_dates = pd.to_datetime(
        portfolio_df[DegiroPortfolioFile.PERIOD_END], errors="coerce"
    ).dt.date
    eligible = portfolio_df.loc[end_dates <= valuation_date].copy()
    if eligible.empty:
        return eligible
    latest_end = pd.to_datetime(
        eligible[DegiroPortfolioFile.PERIOD_END], errors="coerce"
    ).max()
    latest = eligible.loc[
        pd.to_datetime(eligible[DegiroPortfolioFile.PERIOD_END], errors="coerce")
        == latest_end
    ].copy()
    return _one_portfolio_snapshot_per_end(latest)


def _one_portfolio_snapshot_per_end(df: pd.DataFrame) -> pd.DataFrame:
    """Portfolio.csv is a point-in-time snapshot, not a ledger.

    Overlapping exports can share the same PERIOD_END (Account.csv booking window).
    Concatenating them would double MTM. Keep one package per PERIOD_END — the one
    with the latest PERIOD_START — then one row per ISIN (empty ISIN = cash, keyed
    by product). MTM as-of = ``FILE_DATE`` (data pobrania), nie ``PERIOD_END``.
    """
    if df.empty or DegiroPortfolioFile.PERIOD_END not in df.columns:
        return df
    out = df.copy()
    start = pd.to_datetime(out[DegiroPortfolioFile.PERIOD_START], errors="coerce")
    end = pd.to_datetime(out[DegiroPortfolioFile.PERIOD_END], errors="coerce")
    keep_start = start.groupby(end).transform("max")
    out = out.loc[start.eq(keep_start)].copy()
    isin = out[DegiroPortfolioFile.ISIN].fillna("").astype(str).str.strip()
    product = (
        out[DegiroPortfolioFile.PRODUCT].fillna("").astype(str).str.strip()
        if DegiroPortfolioFile.PRODUCT in out.columns
        else pd.Series("", index=out.index)
    )
    identity = isin.where(isin.ne(""), product)
    row_key = (
        pd.to_datetime(out[DegiroPortfolioFile.PERIOD_END], errors="coerce").astype(str)
        + "|"
        + identity
    )
    return out.loc[~row_key.duplicated(keep="last")].reset_index(drop=True)


def period_gap_warnings(periods: list[tuple[date, date]], label: str) -> list[str]:
    return format_period_gap_warnings(periods, label=f"DEGIRO {label}")


def _read_degiro_portfolio(source_file: Path = None) -> pd.DataFrame:
    result = _read_many(source_file, PORTFOLIO_PREFIX, read_portfolio_csv, DegiroPortfolioFile)
    return _one_portfolio_snapshot_per_end(result)


def _read_degiro_transactions(source_file: Path = None) -> pd.DataFrame:
    result = _read_many(source_file, TRANSACTIONS_PREFIX, read_transactions_csv, DegiroTransactionsFile)
    if result.empty:
        return result
    result = result.drop_duplicates(subset=DegiroTransactionsFile.unique_key(), keep="last")
    return _sort_by_date(result, DegiroTransactionsFile.DATE)


def _read_degiro_account(source_file: Path = None) -> pd.DataFrame:
    result = _read_many(source_file, ACCOUNT_PREFIX, read_account_csv, DegiroAccountFile)
    if result.empty:
        return result
    result = result.drop_duplicates(subset=DegiroAccountFile.unique_key(), keep="last")
    return _sort_by_date(result, DegiroAccountFile.BOOKING_DATE)


def _read_many(source_file: Path, prefix: str, reader, model) -> pd.DataFrame:
    input_files = sorted(source_file.rglob(f"{prefix}_*.csv"))
    empty = pd.DataFrame(columns=list(model.expected_columns()))
    if not input_files:
        return empty

    records = []
    for input_file in input_files:
        start, end = extract_period(input_file, prefix)
        df = reader(input_file)
        df[model.PERIOD_START] = start.isoformat()
        df[model.PERIOD_END] = end.isoformat()
        df[model.FILE_DATE] = extract_download_date(input_file, prefix).isoformat()
        print(f"PLIK:{input_file} {len(df):>4} rekord/ów (DEGIRO {prefix})")
        records.append(df)

    result = pd.concat(records, ignore_index=True)
    # Portfolio = snapshot MTM na datę pobrania pliku — zostaw FILE_DATE per wiersz.
    # Ledger (transactions/account): świeżość venue = max daty pobrania.
    if prefix != PORTFOLIO_PREFIX:
        result[model.FILE_DATE] = max(
            extract_download_date(path, prefix).isoformat() for path in input_files
        )
    model.check_structure(result)
    return result


def _normalize_portfolio(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in (
        DegiroPortfolioFile.QUANTITY,
        DegiroPortfolioFile.PRICE,
        DegiroPortfolioFile.LOCAL_VALUE,
        DegiroPortfolioFile.VALUE_EUR,
    ):
        if col in out.columns:
            out[col] = out[col].map(parse_degiro_number)
    for col in DegiroPortfolioFile.expected_columns():
        if col not in out.columns:
            out[col] = ""
    return out[list(DegiroPortfolioFile.expected_columns() - {
        DegiroPortfolioFile.FILE_DATE,
        DegiroPortfolioFile.PERIOD_START,
        DegiroPortfolioFile.PERIOD_END,
    })]


def _normalize_transactions(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in (
        DegiroTransactionsFile.QUANTITY,
        DegiroTransactionsFile.PRICE,
        DegiroTransactionsFile.LOCAL_VALUE,
        DegiroTransactionsFile.VALUE_EUR,
        DegiroTransactionsFile.FX_RATE,
        DegiroTransactionsFile.AUTOFX_FEE,
        DegiroTransactionsFile.DEGIRO_FEE,
        DegiroTransactionsFile.TOTAL_EUR,
    ):
        if col in out.columns:
            out[col] = out[col].map(parse_degiro_number)
    for col in DegiroTransactionsFile.expected_columns():
        if col not in out.columns:
            out[col] = ""
    out = out[list(DegiroTransactionsFile.expected_columns() - {
        DegiroTransactionsFile.FILE_DATE,
        DegiroTransactionsFile.PERIOD_START,
        DegiroTransactionsFile.PERIOD_END,
    })]
    out = _drop_blank_date_rows(out, DegiroTransactionsFile.DATE)
    return _dates_to_iso(out, DegiroTransactionsFile.DATE)


def _normalize_account(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in (DegiroAccountFile.RATE, DegiroAccountFile.CHANGE, DegiroAccountFile.BALANCE):
        if col in out.columns:
            out[col] = out[col].map(parse_degiro_number)
    for col in DegiroAccountFile.expected_columns():
        if col not in out.columns:
            out[col] = ""
    out = out[list(DegiroAccountFile.expected_columns() - {
        DegiroAccountFile.FILE_DATE,
        DegiroAccountFile.PERIOD_START,
        DegiroAccountFile.PERIOD_END,
    })]
    out = _drop_blank_date_rows(out, DegiroAccountFile.BOOKING_DATE)
    return _dates_to_iso(
        out,
        DegiroAccountFile.BOOKING_DATE,
        DegiroAccountFile.VALUE_DATE,
    )


def _named_periods(source_dir: Path, prefix: str) -> list[tuple[date, date]]:
    return [extract_period(path, prefix) for path in sorted(source_dir.rglob(f"{prefix}_*.csv"))]


def _dates_to_iso(df: pd.DataFrame, *date_cols: str) -> pd.DataFrame:
    """Kanoniczny ISO w kolumnach dat DEGIRO (CSV ma DD-MM-YYYY)."""
    if df.empty:
        return df
    out = df.copy()
    for col in date_cols:
        if col not in out.columns:
            continue
        out[col] = out[col].map(
            lambda v: None
            if is_blank_degiro_date(v)
            else parse_degiro_date(v).isoformat()
        )
    return out


def _drop_blank_date_rows(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
    if df.empty or date_col not in df.columns:
        return df
    keep = ~df[date_col].map(is_blank_degiro_date)
    return df.loc[keep].reset_index(drop=True)


def _sort_by_date(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
    out = _drop_blank_date_rows(df, date_col)
    if out.empty:
        return out
    out = out.copy()
    out["_sort"] = out[date_col].map(parse_degiro_date)
    out = out.sort_values("_sort").drop(columns=["_sort"]).reset_index(drop=True)
    return out
