# -*- coding: utf-8 -*-
"""
Dashboard wartosci portfela oparty o snapshoty DATA_STEP (ASSETS_SNAPSHOT_STEP).

Uruchomienie:
  cd app
  uv run streamlit run app_assets.py
"""

from __future__ import annotations

import io
from pathlib import Path
import faulthandler

import pandas as pd
import streamlit as st

from app_proc.ui_prefs import (
    TAB_LABELS,
    TAB_MAINTENANCE,
    TAB_PORTFOLIO,
    TAB_VALIDATE_CF,
    TABS_STATE_KEY,
    load_last_tab,
    on_tab_changed,
    render_export_product_excel_control,
    render_sold_filter_control,
)
from app_proc.calculate_assets import ASSETS_SNAPSHOT_STEP
from app_proc.data_root import get_cash_pool_root, get_online_data_root
from app_proc.data_steps_root import init_app_data_step
from app_streamlit.build_data import build_data
from app_streamlit.render_fx import render_fx
from app_streamlit.render_global_momentum import render_global_momentum
from app_streamlit.render_main_reports import load_snapshot_for_date
from app_streamlit.render_portfolio_shell import render_portfolio_shell
from app_streamlit.render_rejestr import render_rejestr
from app_streamlit.render_snapshot_result import render_snapshot_results
from app_streamlit.render_transaction_search import _load_transactions_cached, render_transaction_search
from app_streamlit.render_maintenance import render_maintenance
from app_streamlit.render_validate import render_validate
from app_streamlit.render_validate_cf import render_validate_cf
from app_streamlit.safe_download import opt_in_download_button


from maintenance.import_pending_counts import pending_import_counts
from maintenance.move_downloaded_results import (
    ACTION_DELETED_EMPTY,
    ACTION_MOVED,
    ACTION_SKIPPED,
    results_to_dataframe,
)
from move_dowloaded import run_move_downloaded
from app_proc.recalculate_snapshots import (
    PORTFOLIO_WINDOW_DAYS,
    SnapshotResult,
    run_snapshot_job_isolated,
)

st.set_page_config(page_title="Assets Dashboard (snapshots)", layout="wide")


def _clear_dashboard_cache() -> None:
    build_data.clear()
    load_snapshot_for_date.clear()
    _load_transactions_cached.clear()


def _invalidate_broker_sources_after_import(results) -> None:
    """Po przeniesieniu wyciągów — przebuduj 01 source + portfolio_cf na dziś."""
    from datetime import date

    from data_step.data_step import DATA_STEP
    from importers.degiro.data_model import DEFAULT_DEGIRO_ASSET_ID
    from importers.xtb.data_model import DEFAULT_XTB_ASSET_ID
    from maintenance.move_downloaded_results import KIND_DEGIRO, KIND_XTB
    from portfolio_cf.products import invalidate_portfolio_cf

    kinds = {getattr(r, "kind", "") for r in results}
    if KIND_DEGIRO in kinds:
        for suffix in ("portfolio", "transactions", "account"):
            try:
                DATA_STEP.invalidate(f"01 source/{DEFAULT_DEGIRO_ASSET_ID}-{suffix}.parquet")
            except Exception:
                pass
    if KIND_XTB in kinds:
        for suffix in ("open", "closed", "cash"):
            try:
                DATA_STEP.invalidate(f"01 source/{DEFAULT_XTB_ASSET_ID}-{suffix}.parquet")
            except Exception:
                pass
    try:
        invalidate_portfolio_cf(date.today())
    except Exception:
        pass


def _run_snapshot_recalculation(*, full_recalculation: bool) -> list[SnapshotResult]:
    return run_snapshot_job_isolated(
        weekly=full_recalculation,
        force_read_all_data=True,
    )


def _path_from_home(path: Path | str) -> str:
    """Ścieżka względna od ``Path.home()`` z prefiksem ``..`` (nie pełny absolut)."""
    home = Path.home().resolve()
    target = Path(path).expanduser()
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    try:
        relative = resolved.relative_to(home)
    except ValueError:
        text = str(target)
        home_text = str(home)
        if text.lower().startswith(home_text.lower()):
            rest = text[len(home_text) :].lstrip("\\/")
            return str(Path("..") / rest) if rest else ".."
        return text
    return ".." if str(relative) == "." else str(Path("..") / relative)


def _import_routes_frame() -> pd.DataFrame:
    """Konta z procedurą importu: źródła → katalog docelowy + `#` plików w inboxie."""
    home = Path.home()
    downloads = _path_from_home(home / "Downloads")
    download_pm = _path_from_home(home / "Dropbox" / "INWESTYCJE" / "download" / "pm")
    download_gm = _path_from_home(home / "Dropbox" / "INWESTYCJE" / "download" / "gm")
    cash_pool = _path_from_home(get_cash_pool_root())
    online = _path_from_home(get_online_data_root())
    online_root = get_online_data_root()
    counts = pending_import_counts()
    rows = [
        {
            "konto": "mBank",
            "katalogi wejściowe": f"{downloads} · luźne CSV w {online}",
            "katalog docelowy": cash_pool,
        },
        {
            "konto": "Revolut pm",
            "katalogi wejściowe": download_pm,
            "katalog docelowy": cash_pool,
        },
        {
            "konto": "Revolut gm",
            "katalogi wejściowe": download_gm,
            "katalog docelowy": cash_pool,
        },
        {
            "konto": "Trade Republic",
            "katalogi wejściowe": (
                f"{download_pm} "
                "(Eksport transakcji.csv → eksport-transakcji_{od}_{do}.csv)"
            ),
            "katalog docelowy": _path_from_home(online_root / "p_traderepublic"),
        },
        {
            "konto": "obligacje skarbowe",
            "katalogi wejściowe": (
                f"{downloads} "
                "(StanRachunkuRejestrowego*.xls, HistoriaDyspozycji.xls)"
            ),
            "katalog docelowy": _path_from_home(online_root / "obligacjeskarbowe"),
        },
        {
            "konto": "DEGIRO",
            "katalogi wejściowe": (
                f"{downloads} "
                "(Portfolio/Transactions/Account.csv → "
                "{portfolio,transactions,account}_{od}_{do}.csv)"
            ),
            "katalog docelowy": _path_from_home(online_root / "p_degiro"),
        },
        {
            "konto": "XTB",
            "katalogi wejściowe": (
                f"{downloads} "
                "(55260027_{od}_{do}*.zip → xtb_{open,closed,cash}_….xlsx; "
                "duplikaty (1)/(2) pomijane)"
            ),
            "katalog docelowy": _path_from_home(online_root / "p_xtb"),
        },
    ]
    for row in rows:
        n = int(counts.get(str(row["konto"]), 0))
        row["#"] = str(n) if n else ""
    return pd.DataFrame(rows)


def render_import_wyciagow() -> None:
    st.subheader("Import wyciągów")

    st.caption("Przenosi pobrane wyciągi do katalogów w Dropbox.")
    st.html(
        """
        <style>
        .st-key-import_routes_wrap [data-testid="stDataFrame"] {
          border: none;
        }
        .st-key-import_routes_wrap [data-testid="stDataFrameResizable"] {
          border: none !important;
          box-shadow: none !important;
        }
        .st-key-import_routes_wrap [role="grid"] {
          --gdg-border-color: transparent;
          --gdg-horizontal-border-color: transparent;
          --gdg-vertical-border-color: transparent;
        }
        </style>
        """
    )
    routes = _import_routes_frame()
    # Suma width ≥ typowy kontener: inaczej Streamlit rozdziela resztę równo
    # na wszystkie kolumny i „rozjeżdża” wąskie Konto / #.
    with st.container(key="import_routes_wrap"):
        st.dataframe(
            routes,
            hide_index=True,
            width="stretch",
            height="content",
            # Nowy key czyści session state (przeciągnięte szerokości nadpisują config).
            key="import_routes_table_v3",
            alt="Konta z procedurą importu wyciągów",
            column_order=("konto", "#", "katalogi wejściowe", "katalog docelowy"),
            column_config={
                "konto": st.column_config.TextColumn("Konto", width=60),
                "#": st.column_config.TextColumn(
                    "#",
                    width=40,
                    help="Liczba plików w inboxie, które procedura importu może wczytać",
                ),
                "katalogi wejściowe": st.column_config.TextColumn(
                    "Katalogi wejściowe", width=520
                ),
                "katalog docelowy": st.column_config.TextColumn(
                    "Katalog docelowy", width=400
                ),
            },
        )

    if st.button("Przenieś pliki do ich katalogów", key="move_downloaded_button"):
        try:
            with st.spinner("Przenoszenie plików..."):
                results = run_move_downloaded()
            st.session_state["move_downloaded_results"] = results

            moved = sum(1 for result in results if result.action == ACTION_MOVED)
            if moved > 0:
                with st.spinner("Przeliczanie snapshotu na dziś..."):
                    snapshot_results = _run_snapshot_recalculation(full_recalculation=False)
                st.session_state["snapshot_recalculation_results"] = snapshot_results
                _invalidate_broker_sources_after_import(results)
                _clear_dashboard_cache()
        except Exception as exc:
            st.error("Nie udało się przenieść plików.")
            st.exception(exc)
            return

    move_results = st.session_state.get("move_downloaded_results")
    if move_results is not None:
        if not move_results:
            st.info("Brak plików do przeniesienia.")
        else:
            moved = sum(1 for result in move_results if result.action == ACTION_MOVED)
            deleted = sum(1 for result in move_results if result.action == ACTION_DELETED_EMPTY)
            skipped = sum(1 for result in move_results if result.action == ACTION_SKIPPED)

            st.markdown("**Przeniesione pliki**")
            c1, c2, c3 = st.columns(3)
            c1.metric("Przeniesione", moved)
            c2.metric("Usunięte (puste)", deleted)
            c3.metric("Pominięte", skipped)
            st.dataframe(
                results_to_dataframe(move_results),
                width="stretch",
                hide_index=True,
                height=360,
            )
    else:
        st.info("Kliknij przycisk, aby przenieść pliki i zobaczyć wyniki.")

    st.divider()
    st.markdown(f"**Snapshoty portfela (`{ASSETS_SNAPSHOT_STEP}`)**")
    st.caption(
        "Po przeniesieniu plików snapshot na dziś jest przeliczany automatycznie. "
        "Możesz też przeliczyć ręcznie."
    )

    full_recalculation = st.checkbox(
        f"Pełne przeliczenie ({PORTFOLIO_WINDOW_DAYS} dni ≈ 6 mies., wt/sr/pt/nd)",
        value=False,
        key="snapshot_full_recalculation",
    )

    if st.button("Przelicz snapshoty", key="recalculate_snapshots_button"):
        try:
            with st.spinner("Przeliczanie snapshotów..."):
                snapshot_results = _run_snapshot_recalculation(full_recalculation=full_recalculation)
            st.session_state["snapshot_recalculation_results"] = snapshot_results
            _clear_dashboard_cache()
        except Exception as exc:
            st.error("Nie udało się przeliczyć snapshotów.")
            st.exception(exc)
            return

    snapshot_results = st.session_state.get("snapshot_recalculation_results")
    if snapshot_results is not None:
        render_snapshot_results(snapshot_results)


def main():
    init_app_data_step()

    st.title("Assets Dashboard (snapshoty DATA_STEP)")
    render_sold_filter_control()
    render_export_product_excel_control()

    with st.spinner("Ladowanie snapshotow..."):
        try:
            data = build_data()
        except Exception as e:
            st.error("Wystapil blad podczas wczytywania snapshotow.")
            st.exception(e)
            return

    left, right = st.columns([1, 1])
    with left:
        label = "Ostatni snapshot"
        if data["latest_snapshot_date"]:
            label += f" ({data['latest_snapshot_date']:%Y-%m-%d})"
        st.metric(label, f"{data['snapshot_total_pln']:,.0f} PLN".replace(",", " "))
    with right:
        file_name = "assets_evaluation.xlsx"
        if data["latest_snapshot_date"]:
            file_name = f"assets_evaluation_{data['latest_snapshot_date']:%Y-%m-%d}.xlsx"
        latest_snapshot = data["latest_snapshot"]

        def _snapshot_xlsx_bytes() -> bytes:
            buf = io.BytesIO()
            latest_snapshot.to_excel(buf, index=False)
            return buf.getvalue()

        opt_in_download_button(
            prepare_label="Przygotuj pobieranie snapshotu (xlsx)",
            prepare_key="prepare_snapshot_xlsx",
            button_label="Pobierz ostatni snapshot (xlsx)",
            data_factory=_snapshot_xlsx_bytes,
            file_name=file_name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            download_key="snapshot_xlsx_download",
            disabled=not isinstance(latest_snapshot, pd.DataFrame) or latest_snapshot.empty,
        )

    if TABS_STATE_KEY not in st.session_state or st.session_state[TABS_STATE_KEY] not in TAB_LABELS:
        st.session_state[TABS_STATE_KEY] = load_last_tab()

    tab_objs = st.tabs(
        TAB_LABELS,
        key=TABS_STATE_KEY,
        default=st.session_state[TABS_STATE_KEY],
        on_change=on_tab_changed,
    )
    active_tab = st.session_state.get(TABS_STATE_KEY, TAB_LABELS[0])
    latest = data["latest_snapshot_date"]

    # Tylko aktywna zakładka — równoległy render wszystkich (Altair + wiele downloadów)
    # na Python 3.14/pyarrow potrafi ubić proces bez tracebacku.
    for tab, label in zip(tab_objs, TAB_LABELS):
        with tab:
            if label != active_tab:
                continue
            if label == TAB_PORTFOLIO:
                render_portfolio_shell(latest, data["latest_snapshot"])
            elif label == "FX":
                render_fx()
            elif label == "Global momentum":
                render_global_momentum()
            elif label == "Rejestr":
                render_rejestr()
            elif label == "Import wyciągów":
                render_import_wyciagow()
            elif label == "Wyszukiwanie transakcji":
                render_transaction_search()
            elif label == "Waliduj":
                render_validate()
            elif label == TAB_VALIDATE_CF:
                render_validate_cf()
            elif label == TAB_MAINTENANCE:
                render_maintenance()

if __name__ == "__main__":
    # infer_string + pyarrow na CPython 3.14 bywa przyczyną segfaultu Streamlit.
    faulthandler.enable(all_threads=True)
    # pd.options.future.infer_string = False
    main()
