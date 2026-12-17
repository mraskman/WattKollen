"""WattKollen – lokal kontrollpanel för vardagsrummets elförbrukning.

Startas från projektroten med: streamlit run app.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import altair as alt
import pandas as pd
import streamlit as st

from wattkollen.calc import (
    berakna_timkostnad_kr,
    berakna_total_effekt_w,
    fast_arskostnad_inkl,
    summa_elhandel_paslag_kr_exkl,
    total_rorlig_kostnad_per_kwh_exkl,
    total_rorlig_kostnad_per_kwh_inkl,
)
from wattkollen.models import DailySchedule, load_devices, load_settings
from wattkollen.prices import (
    calculate_month_to_date_average_spot_exkl,
    get_current_price_point,
    get_prices_for_date,
    summarize_day_prices,
)
from wattkollen.scenarios import (
    Scenario,
    berakna_arsenergi_for_scenario,
    berakna_effekt_for_scenario,
    hamta_forvalda_scenarier,
    jamfor_scenarier,
    topp_viloforbrukare,
)


st.set_page_config(page_title="WattKollen", page_icon="⚡", layout="wide")
STOCKHOLM = ZoneInfo("Europe/Stockholm")
DATA_DIR = ROOT / "data"
SETTINGS_PATH = DATA_DIR / "settings.json"
SETTINGS_EXAMPLE_PATH = DATA_DIR / "settings.example.json"
DEVICES_PATH = DATA_DIR / "devices.json"
PRICE_CACHE_DIR = DATA_DIR / "price_cache"

st.markdown(
    """
    <style>
      .block-container {padding-top: 1.4rem; padding-bottom: 2rem;}
      .wk-subtitle {color: #7b8490; margin-top: -0.5rem;}
      div[data-testid="stMetric"] {border: 1px solid rgba(128,128,128,.22);
        border-radius: 12px; padding: 12px 14px; background: rgba(128,128,128,.035);}
      .wk-small {font-size: .82rem; color: #78818d;}
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(ttl=900, show_spinner=False)
def _cached_prices(day_iso: str, area: str, force_refresh: bool = False):
    return get_prices_for_date(
        target_date=date.fromisoformat(day_iso),
        area=area,
        cache_dir=PRICE_CACHE_DIR,
        force_refresh=force_refresh,
    )


@st.cache_data(ttl=900, show_spinner=False)
def _cached_month_average(day_iso: str, area: str):
    return calculate_month_to_date_average_spot_exkl(
        up_to_date=date.fromisoformat(day_iso),
        area=area,
        cache_dir=PRICE_CACHE_DIR,
    )


def _read_json(path: Path, fallback: Path | None = None):
    chosen = path if path.exists() else fallback
    if chosen is None or not chosen.exists():
        raise FileNotFoundError(f"Hittar inte datafilen: {path}")
    with chosen.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temp_path.replace(path)


def _price_data(day: date, area: str, force_refresh: bool = False):
    try:
        return _cached_prices(day.isoformat(), area, force_refresh)
    except (RuntimeError, ValueError, OSError) as exc:
        st.warning(f"Kunde inte hämta elpriser för {day:%Y-%m-%d}: {exc}")
        return None


def _settings_price_inputs(settings_raw: dict) -> float:
    # Extra app-fält: Settings-modellen förblir bakåtkompatibel med Del 1/2.
    return float(settings_raw.get("fast_elpris_kr_per_kwh_exkl", 0.0))


def _effective_spot_for_contract(
    avtalstyp: str,
    current_spot: float | None,
    month_average: float | None,
    fixed_rate: float,
) -> float | None:
    if avtalstyp == "fast":
        return fixed_rate
    if avtalstyp == "manadsrorligt":
        return month_average if month_average is not None else current_spot
    return current_spot


def _fmt(value: float | None, decimals: int = 2, suffix: str = "") -> str:
    if value is None:
        return "–"
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",") + suffix


def _device_editor_frame(raw_devices: list[dict]) -> pd.DataFrame:
    rows = []
    for row in raw_devices:
        weekday = row["schema_vardag"]
        weekend = row["schema_helg"]
        rows.append(
            {
                "id": row["id"],
                "Apparat": row["namn"],
                "Av W": row["lagen"]["av"]["watt"],
                "Vila W": row["lagen"]["vila"]["watt"],
                "På W": row["lagen"]["pa"]["watt"],
                "Vardag på h": weekday["pa_timmar"],
                "Vardag vila h": weekday["vila_timmar"],
                "Vardag av h": weekday["av_timmar"],
                "Helg på h": weekend["pa_timmar"],
                "Helg vila h": weekend["vila_timmar"],
                "Helg av h": weekend["av_timmar"],
            }
        )
    return pd.DataFrame(rows)


def _apply_device_editor(raw_devices: list[dict], edited: pd.DataFrame, active: dict, modes: dict):
    updated = json.loads(json.dumps(raw_devices))
    by_id = {row["id"]: row for row in updated}
    for record in edited.to_dict("records"):
        device_id = str(record["id"])
        row = by_id[device_id]
        for col, mode in (("Av W", "av"), ("Vila W", "vila"), ("På W", "pa")):
            watts = float(record[col])
            if watts < 0:
                raise ValueError(f"{row['namn']}: effektvärde kan inte vara negativt")
            row["lagen"][mode]["watt"] = watts

        weekday = DailySchedule(
            float(record["Vardag på h"]),
            float(record["Vardag vila h"]),
            float(record["Vardag av h"]),
        )
        weekend = DailySchedule(
            float(record["Helg på h"]),
            float(record["Helg vila h"]),
            float(record["Helg av h"]),
        )
        row["schema_vardag"] = {
            "pa_timmar": weekday.pa_timmar,
            "vila_timmar": weekday.vila_timmar,
            "av_timmar": weekday.av_timmar,
        }
        row["schema_helg"] = {
            "pa_timmar": weekend.pa_timmar,
            "vila_timmar": weekend.vila_timmar,
            "av_timmar": weekend.av_timmar,
        }
        row["inkopplad"] = bool(active.get(device_id, row.get("inkopplad", True)))
        row["standard_lage"] = modes.get(device_id, row["standard_lage"])
    return updated


def _render_settings_editor(settings_raw: dict) -> None:
    st.subheader("Avtal och elnätstariff")
    st.caption("Alla belopp anges exklusive moms om inget annat uttryckligen står.")
    with st.form("settings_form"):
        c1, c2, c3 = st.columns(3)
        with c1:
            area = st.selectbox("Elområde", ["SE1", "SE2", "SE3", "SE4"], index=["SE1", "SE2", "SE3", "SE4"].index(settings_raw["el_omrade"]))
            agreement = st.selectbox(
                "Avtalstyp",
                ["kvartspris", "manadsrorligt", "fast"],
                index=["kvartspris", "manadsrorligt", "fast"].index(settings_raw["avtalstyp"]),
            )
            vat = st.number_input("Momsfaktor", min_value=1.0, max_value=2.0, value=float(settings_raw["moms_faktor"]), step=0.01, format="%.2f")
            fixed_rate = st.number_input(
                "Avtalat fast elpris (kr/kWh exkl. moms)", min_value=0.0,
                value=_settings_price_inputs(settings_raw), step=0.01, format="%.4f",
                help="Används när avtalstyp är fast. Detta är ett extra appfält eftersom grundinställningarna inte innehåller fast avtalspris.",
            )
        with c2:
            st.markdown("**Elhandel – rörliga poster (öre/kWh)**")
            components = settings_raw["elhandel"]["rorliga_kostnader_ore_exkl"]
            cert = st.number_input("Elcertifikat", value=float(components.get("elcertifikat", 0)), step=0.01, format="%.2f")
            origin = st.number_input("Ursprungsgarantier", value=float(components.get("ursprungsgarantier", 0)), step=0.01, format="%.2f")
            purchase = st.number_input("Omkostnader elinköp", value=float(components.get("omkostnader_elinkop", 0)), step=0.01, format="%.2f")
            balance = st.number_input("Balansansvar", value=float(components.get("balansansvar_se4", 0)), step=0.01, format="%.2f")
        with c3:
            st.markdown("**Elnät och skatt**")
            fixed_transfer = st.number_input("Fast överföring (öre/kWh)", value=float(settings_raw["elnat"]["overforing_fast_ore_per_kwh_exkl"]), step=0.1, format="%.2f")
            spot_share = st.number_input("Spotbaserad överföring (andel, t.ex. 0,075)", min_value=0.0, max_value=1.0, value=float(settings_raw["elnat"]["overforing_spot_procent"]), step=0.001, format="%.4f")
            tax = st.number_input("Energiskatt (öre/kWh)", value=float(settings_raw["skatt"]["energiskatt_ore_per_kwh_exkl"]), step=0.1, format="%.2f")
        st.markdown("**Fasta kostnader – ingår ej i besparingskalkyl**")
        f1, f2 = st.columns(2)
        with f1:
            monthly_fixed = st.number_input("Elhandel fast avgift (kr/mån exkl. moms)", min_value=0.0, value=float(settings_raw["elhandel"]["fast_avgift_per_manad_exkl"]), step=1.0)
        with f2:
            annual_grid = st.number_input("Elnät abonnemang (kr/år exkl. moms)", min_value=0.0, value=float(settings_raw["elnat"]["abonnemang_per_ar_exkl"]), step=10.0)

        submitted = st.form_submit_button("Spara inställningar till settings.json", type="primary")

    if submitted:
        updated = json.loads(json.dumps(settings_raw))
        updated["el_omrade"] = area
        updated["avtalstyp"] = agreement
        updated["moms_faktor"] = vat
        updated["fast_elpris_kr_per_kwh_exkl"] = fixed_rate
        updated["elhandel"]["fast_avgift_per_manad_exkl"] = monthly_fixed
        updated["elhandel"]["rorliga_kostnader_ore_exkl"] = {
            "elcertifikat": cert,
            "ursprungsgarantier": origin,
            "omkostnader_elinkop": purchase,
            "balansansvar_se4": balance,
        }
        updated["elnat"]["abonnemang_per_ar_exkl"] = annual_grid
        updated["elnat"]["overforing_fast_ore_per_kwh_exkl"] = fixed_transfer
        updated["elnat"]["overforing_spot_procent"] = spot_share
        updated["skatt"]["energiskatt_ore_per_kwh_exkl"] = tax
        _write_json(SETTINGS_PATH, updated)
        st.success("Inställningarna sparades i data/settings.json.")
        st.rerun()


# --- Läs lokala grunddata ---
try:
    settings_path_used = SETTINGS_PATH if SETTINGS_PATH.exists() else SETTINGS_EXAMPLE_PATH
    settings_raw = _read_json(SETTINGS_PATH, SETTINGS_EXAMPLE_PATH)
    settings = load_settings(settings_path_used)
    devices_raw = _read_json(DEVICES_PATH)
    devices = load_devices(DEVICES_PATH)
except Exception as exc:  # visa tydligt fel i stället för en kryptisk traceback i UI
    st.error(f"Kunde inte läsa WattKollen-data: {exc}")
    st.stop()


# --- Sidhuvud och prisuppdatering ---
head_left, head_right = st.columns([3, 1])
with head_left:
    st.title("⚡ WattKollen")
    st.markdown('<div class="wk-subtitle">Vardagsrummets effekt, elpris och besparingsmöjligheter</div>', unsafe_allow_html=True)
    refresh_clicked = st.button("↻ Uppdatera priser nu", type="secondary", key="refresh_prices_top")
with head_right:
    st.metric("Elområde", settings.el_omrade)

# --- Prisdata och avtalspris ---
now = datetime.now(STOCKHOLM)
today = now.date()
if refresh_clicked:
    _cached_prices.clear()
    _cached_month_average.clear()

today_result = _price_data(today, settings.el_omrade, force_refresh=refresh_clicked)
tomorrow_result = _price_data(today + timedelta(days=1), settings.el_omrade) if st.session_state.get("show_tomorrow_prices", False) else None

month_average: float | None = None
try:
    month_average = _cached_month_average(today.isoformat(), settings.el_omrade)
except (RuntimeError, ValueError, OSError):
    month_average = None

current_point = None
current_spot: float | None = None
if today_result and today_result.points:
    current_point = get_current_price_point(today_result.points, now)
    current_spot = current_point.sek_per_kwh_exkl

fixed_rate = _settings_price_inputs(settings_raw)
contract_spot = _effective_spot_for_contract(
    settings.avtalstyp, current_spot, month_average, fixed_rate
)
network_month_spot = month_average if month_average is not None else (current_spot or 0.0)
current_total_exkl = (
    total_rorlig_kostnad_per_kwh_exkl(contract_spot, network_month_spot, settings)
    if contract_spot is not None
    else None
)
current_total_incl = current_total_exkl * settings.moms_faktor if current_total_exkl is not None else None


if today_result and today_result.source == "cache_fallback":
    st.warning("⚠️ Elpris-API:t kunde inte nås. Priserna visas från senast tillgängliga cache-dag och är en reservuppskattning.")
elif today_result and today_result.source == "cache":
    st.caption("Prisdata läses från lokal cache.")
elif today_result and today_result.source == "api":
    st.caption("Prisdata hämtades från elprisetjustnu.se.")

if settings.avtalstyp == "manadsrorligt":
    st.info("Månadsrörligt avtal: klockslag påverkar inte elhandelspriset. Månadens genomsnittliga spotpris hittills används.")
elif settings.avtalstyp == "fast" and "fast_elpris_kr_per_kwh_exkl" not in settings_raw:
    st.warning("Fast avtal valt, men fast elpris saknas. Ange ditt avtalade pris under Inställningar för att få en korrekt kostnad.")

# Runtime state från apparatpanelen: tillfälliga val används för 'just nu'.
active_states: dict[str, bool] = {}
mode_states: dict[str, str] = {}


tab_now, tab_savings, tab_settings = st.tabs(
    ["⚡ Vardagsrummet & Nu", "📊 Elpriser & Besparingssimulator", "⚙️ Inställningar"]
)


with tab_now:
    st.subheader("Vardagsrummet just nu")
    runtime_devices: list[Device] = []
    for device in devices:
        active = st.session_state.get(f"active_{device.id}", device.inkopplad)
        mode = st.session_state.get(f"mode_{device.id}", device.standard_lage)
        active_states[device.id] = bool(active)
        mode_states[device.id] = mode
        runtime_devices.append(replace(device, inkopplad=bool(active)))

    current_effect = berakna_total_effekt_w(runtime_devices, mode_states)
    current_hour_cost = (
        berakna_timkostnad_kr(current_effect, current_total_incl)
        if current_total_incl is not None
        else None
    )
    baseline_scenario = Scenario(id="nulage", namn="Nuläge")
    annual_kwh = berakna_arsenergi_for_scenario(runtime_devices, baseline_scenario)
    annual_variable_cost = annual_kwh * current_total_incl if current_total_incl is not None else None
    fixed_annual_cost = fast_arskostnad_inkl(settings)

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.metric("Effekt just nu", _fmt(current_effect, 1, " W"))
    with k2:
        st.metric("Rörligt elpris just nu", _fmt(current_total_incl, 3, " kr/kWh"))
        with st.expander("Visa prisets uppbyggnad"):
            spot_display = contract_spot if contract_spot is not None else 0.0
            elhandel_add = summa_elhandel_paslag_kr_exkl(settings)
            grid_variable = settings.elnat.overforing_fast_ore_per_kwh_exkl / 100 + network_month_spot * settings.elnat.overforing_spot_procent
            tax_component = settings.skatt.energiskatt_ore_per_kwh_exkl / 100
            st.write(f"Spot/avtalspris: {_fmt(spot_display, 4)} kr/kWh")
            st.write(f"Elhandelns påslag: {_fmt(elhandel_add, 4)} kr/kWh")
            st.write(f"Elnät rörligt: {_fmt(grid_variable, 4)} kr/kWh")
            st.write(f"Energiskatt: {_fmt(tax_component, 4)} kr/kWh")
            st.write(f"Summa exkl. moms: {_fmt(current_total_exkl, 4)} kr/kWh")
            st.write(f"Momsfaktor: {settings.moms_faktor:.2f}")
    with k3:
        st.metric("Kostnad just nu", _fmt(current_hour_cost, 3, " kr/timme"))
    with k4:
        st.metric("Rörlig årskostnad", _fmt(annual_variable_cost, 0, " kr/år"))
        st.markdown(f'<div class="wk-small">Fasta avgifter separat: {_fmt(fixed_annual_cost, 0)} kr/år inkl. moms</div>', unsafe_allow_html=True)

    st.divider()
    threshold_low_col, threshold_high_col, current_price_col = st.columns([1, 1, 2])
    with threshold_low_col:
        cheap_limit = st.number_input("Billigt under (öre/kWh inkl. moms)", min_value=-1000.0, max_value=5000.0, value=200.0, step=5.0, key="cheap_limit_200")
    with threshold_high_col:
        expensive_limit = st.number_input("Dyrt över (öre/kWh inkl. moms)", min_value=-1000.0, max_value=5000.0, value=320.0, step=5.0, key="expensive_limit_320")
    with current_price_col:
        if current_total_incl is None:
            st.info("Prisindikatorn väntar på ett tillgängligt prisunderlag.")
        elif current_total_incl * 100 < cheap_limit:
            st.success(f"🟢 Billigt just nu – {_fmt(current_total_incl * 100, 1, ' öre/kWh')}")
        elif current_total_incl * 100 >= expensive_limit:
            st.error(f"🔴 Dyrt just nu – {_fmt(current_total_incl * 100, 1, ' öre/kWh')}")
        else:
            st.warning(f"🟡 Normalt just nu – {_fmt(current_total_incl * 100, 1, ' öre/kWh')}")

    st.divider()
    st.subheader("Apparatkontroll")
    st.caption("Aktiv/inkopplad och driftläge styr effektvärdet för stunden. Spara-knappen längre ned sparar även dessa val som standard.")
    for device in devices:
        with st.container(border=True):
            c_name, c_active, c_mode, c_power = st.columns([2.4, 1.2, 1.2, 1.3])
            with c_name:
                st.markdown(f"**{device.namn}**")
                st.caption(f"{device.kategori} · {device.id}")
            with c_active:
                active_states[device.id] = st.checkbox(
                    "Aktiv / inkopplad", value=bool(active_states[device.id]), key=f"active_{device.id}"
                )
            with c_mode:
                mode_states[device.id] = st.selectbox(
                    "Driftläge", ["av", "vila", "pa"],
                    index=["av", "vila", "pa"].index(mode_states[device.id]),
                    format_func=lambda value: {"av": "Av", "vila": "Vila", "pa": "På"}[value],
                    key=f"mode_{device.id}",
                )
            with c_power:
                selected_mode = mode_states[device.id]
                selected_power = device.lagen[selected_mode]
                displayed_watt = selected_power.watt if active_states[device.id] else 0.0
                st.metric("Aktuell effekt", _fmt(displayed_watt, 1, " W"))
                st.caption(f"Källa: {selected_power.kalla}")

    st.divider()
    st.subheader("Redigera effektvärden och dygnsscheman")
    st.caption("Kontrollera att vardag och helg summerar till 24 timmar vardera. Effekt anges i W och schema i timmar per dygn.")
    editor_df = _device_editor_frame(devices_raw)
    edited_df = st.data_editor(
        editor_df,
        use_container_width=True,
        hide_index=True,
        disabled=["id", "Apparat"],
        num_rows="fixed",
        key="device_data_editor",
        column_config={
            "Av W": st.column_config.NumberColumn(min_value=0.0, step=0.1, format="%.2f"),
            "Vila W": st.column_config.NumberColumn(min_value=0.0, step=0.1, format="%.2f"),
            "På W": st.column_config.NumberColumn(min_value=0.0, step=0.5, format="%.2f"),
        },
    )
    if st.button("Spara apparater till devices.json", type="primary"):
        try:
            updated_devices = _apply_device_editor(devices_raw, edited_df, active_states, mode_states)
            _write_json(DEVICES_PATH, updated_devices)
            st.success("Apparater, driftlägen, effekter och scheman sparades.")
            st.rerun()
        except (ValueError, KeyError, TypeError) as exc:
            st.error(f"Kunde inte spara apparaterna: {exc}")


with tab_savings:
    st.subheader("Elpriser")
    spot_or_total = st.radio(
        "Visa priskurva",
        ["Spotpris exkl. moms", "Totalt rörligt pris inkl. moms"],
        horizontal=True,
    )
    show_tomorrow = st.toggle("Visa även morgondagen om priserna är publicerade", key="show_tomorrow_prices")
    if show_tomorrow and tomorrow_result is None:
        tomorrow_result = _price_data(today + timedelta(days=1), settings.el_omrade)

    chart_points = list(today_result.points) if today_result else []
    if show_tomorrow and tomorrow_result:
        chart_points.extend(tomorrow_result.points)

    if chart_points:
        chart_rows = []
        for point in chart_points:
            local_start = point.time_start.astimezone(STOCKHOLM)
            if spot_or_total == "Spotpris exkl. moms":
                value = point.sek_per_kwh_exkl
                label = "Spotpris (kr/kWh exkl. moms)"
            elif contract_spot is not None:
                if settings.avtalstyp == "kvartspris":
                    contract_curve_spot = point.sek_per_kwh_exkl
                elif settings.avtalstyp == "manadsrorligt":
                    contract_curve_spot = month_average if month_average is not None else point.sek_per_kwh_exkl
                else:
                    contract_curve_spot = fixed_rate
                value = total_rorlig_kostnad_per_kwh_inkl(
                    contract_curve_spot,
                    network_month_spot,
                    settings,
                )
                label = "Totalt rörligt pris (kr/kWh inkl. moms)"
            else:
                value = point.sek_per_kwh_exkl
                label = "Spotpris (elhandelspris saknas)"
            chart_rows.append({"Tid": local_start, label: value, "Nuvarande kvart": value if current_point and point == current_point else None})

        chart_df = pd.DataFrame(chart_rows)
        line = (
            alt.Chart(chart_df)
            .mark_line(strokeWidth=2)
            .encode(
                x=alt.X(
                    "Tid:T",
                    title=None,
                    axis=alt.Axis(format="%H:%M", labelAngle=0, tickCount=24),
                ),
                y=alt.Y(f"{label}:Q", title=label),
                tooltip=[
                    alt.Tooltip("Tid:T", title="Tid", format="%Y-%m-%d %H:%M"),
                    alt.Tooltip(f"{label}:Q", title=label, format=".4f"),
                ],
            )
        )
        current_marker = chart_df.dropna(subset=["Nuvarande kvart"])
        if not current_marker.empty:
            current_rule = (
                alt.Chart(current_marker)
                .mark_rule(color="#F28E2B", strokeWidth=2, strokeDash=[5, 3])
                .encode(x=alt.X("Tid:T"))
            )
            current_dot = (
                alt.Chart(current_marker)
                .mark_point(color="#F28E2B", size=150, filled=True, stroke="white", strokeWidth=1)
                .encode(
                    x=alt.X("Tid:T"),
                    y=alt.Y("Nuvarande kvart:Q"),
                    tooltip=[
                        alt.Tooltip("Tid:T", title="Aktuellt intervall", format="%Y-%m-%d %H:%M"),
                        alt.Tooltip("Nuvarande kvart:Q", title=label, format=".4f"),
                    ],
                )
            )
            price_chart = line + current_rule + current_dot
        else:
            price_chart = line
        st.altair_chart(price_chart, use_container_width=True)
        if current_point:
            current_local = current_point.time_start.astimezone(STOCKHOLM)
            st.caption(f"Aktuellt intervall: {current_local:%Y-%m-%d %H:%M}–{current_point.time_end.astimezone(STOCKHOLM):%H:%M} ({'reservdag' if today_result and today_result.source == 'cache_fallback' else 'dagens prisdata'}).")
        if today_result:
            stats = summarize_day_prices(today_result.points)
            p1, p2, p3, p4 = st.columns(4)
            p1.metric("Lägsta spot", _fmt(float(stats["min_exkl"]), 4, " kr/kWh"))
            p2.metric("Medel spot", _fmt(float(stats["mean_exkl"]), 4, " kr/kWh"))
            p3.metric("Högsta spot", _fmt(float(stats["max_exkl"]), 4, " kr/kWh"))
            p4.metric("Prisintervall", str(stats["count"]))
        else:
            st.info("Priskurvan visar tillgängliga reservpriser.")
    else:
        st.warning("Inga prisintervall finns tillgängliga. Kontrollera internetanslutning eller lokal cache.")

    st.divider()
    st.subheader("Besparingssimulator")
    predefined = hamta_forvalda_scenarier()
    scenario_names = [scenario.namn for scenario in predefined] + ["Egen kombination"]
    selected_name = st.selectbox("Välj scenario", scenario_names)
    selected_scenario = next((s for s in predefined if s.namn == selected_name), None)

    if selected_name == "Egen kombination":
        disabled_ids: set[str] = set()
        activated_ids: set[str] = set()
        with st.expander("Bygg egen kombination", expanded=True):
            st.caption("Markera apparater som ska kopplas bort. En apparat som normalt är urkopplad kan aktiveras separat.")
            for device in devices:
                if device.inkopplad:
                    if st.checkbox(f"Koppla bort: {device.namn}", key=f"custom_off_{device.id}"):
                        disabled_ids.add(device.id)
                else:
                    if st.checkbox(f"Aktivera: {device.namn}", key=f"custom_on_{device.id}"):
                        activated_ids.add(device.id)
        jul_schema = DailySchedule(pa_timmar=6.0, vila_timmar=0.0, av_timmar=18.0)
        custom_modes = {
            device_id: (st.session_state.get(f"mode_{device_id}", "av") if st.session_state.get(f"mode_{device_id}", "av") != "av" else "pa")
            for device_id in activated_ids
        }
        custom_weekday = {"julstjarna": jul_schema} if "julstjarna" in activated_ids else {}
        custom_weekend = {"julstjarna": jul_schema} if "julstjarna" in activated_ids else {}
        selected_scenario = Scenario(
            id="egen-kombination",
            namn="Egen kombination",
            beskrivning="Användarens valda apparatkombination.",
            avaktiverade_ids=disabled_ids,
            aktiverade_ids=activated_ids,
            lage_override=custom_modes,
            schema_override_vardag=custom_weekday,
            schema_override_helg=custom_weekend,
        )

    if selected_scenario is not None:
        assumption = st.slider(
            "Antaget årsmedel-spotpris (kr/kWh exkl. moms)",
            min_value=-1.0,
            max_value=5.0,
            value=float(max(-1.0, min(5.0, month_average if month_average is not None else (current_spot if current_spot is not None else 1.0)))),
            step=0.05,
            help="Används som antagande för hela året. Fasta avgifter ingår inte i besparingen.",
        )
        # Runtime-device-listan tar hänsyn till apparatpanelens aktiv/inkopplad-val.
        scenario_devices = [
            replace(device, inkopplad=bool(st.session_state.get(f"active_{device.id}", device.inkopplad)))
            for device in devices
        ]
        ui_modes = {device.id: st.session_state.get(f"mode_{device.id}", device.standard_lage) for device in scenario_devices}
        baseline = Scenario(id="nulage", namn="Nuläge", lage_override=ui_modes)
        selected_scenario = replace(
            selected_scenario,
            lage_override={**ui_modes, **selected_scenario.lage_override},
        )
        scenario_elhandelspris = fixed_rate if settings.avtalstyp == "fast" else assumption
        comparison = jamfor_scenarier(
            scenario_devices,
            baseline,
            selected_scenario,
            antaget_spot_kr_exkl=scenario_elhandelspris,
            # Spotbaserad nätavgift kan fortfarande följa marknadens årsantagande
            # även om själva elhandelsavtalet har ett fast pris.
            manadssnitt_spot_kr_exkl=assumption,
            settings=settings,
        )
        if settings.avtalstyp == "fast":
            st.caption(
                f"Fast elhandelspris {_fmt(fixed_rate, 4)} kr/kWh exkl. moms används. "
                "Reglaget påverkar endast den spotbaserade nätavgiften."
            )
        baseline_effect = berakna_effekt_for_scenario(scenario_devices, baseline)
        scenario_effect = berakna_effekt_for_scenario(scenario_devices, selected_scenario)
        saved_w = baseline_effect - scenario_effect
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Sparad effekt just nu", _fmt(saved_w, 1, " W"), help="Negativt värde betyder att scenariot ökar effekten.")
        m2.metric("Sparad energi", _fmt(comparison["besparing_kwh_ar"], 1, " kWh/år"))
        m3.metric("Besparing rörligt", _fmt(comparison["besparing_kr_manad"], 0, " kr/mån"))
        m4.metric("Besparing rörligt", _fmt(comparison["besparing_kr_ar"], 0, " kr/år"))
        st.caption(
            f"Årsenergi: {_fmt(comparison['bas_kwh_ar'], 1)} → {_fmt(comparison['ny_kwh_ar'], 1)} kWh. "
            "Besparingen inkluderar endast rörlig el, nätöverföring, energiskatt och moms – aldrig fasta abonnemangsavgifter."
        )

    st.divider()
    st.subheader("Standby-tjuvarna")
    standby_rows = topp_viloforbrukare(devices, antal=10)
    if standby_rows:
        standby_df = pd.DataFrame(standby_rows).rename(
            columns={"namn": "Apparat", "kwh_ar": "Vilolägesenergi (kWh/år)", "vila_watt": "Vila (W)"}
        )
        standby_chart = (
            alt.Chart(standby_df)
            .mark_bar()
            .encode(
                x=alt.X(field="Apparat", type="nominal", sort="-y", title=None),
                y=alt.Y(
                    field="Vilolägesenergi (kWh/år)",
                    type="quantitative",
                    title="Vilolägesenergi (kWh/år)",
                ),
                tooltip=[
                    alt.Tooltip(field="Apparat", type="nominal", title="Apparat"),
                    alt.Tooltip(
                        field="Vilolägesenergi (kWh/år)",
                        type="quantitative",
                        title="kWh/år",
                        format=".2f",
                    ),
                    alt.Tooltip(field="Vila (W)", type="quantitative", title="Vila (W)", format=".1f"),
                ],
            )
        )
        st.altair_chart(standby_chart, use_container_width=True)
        st.dataframe(standby_df[["Apparat", "Vila (W)", "Vilolägesenergi (kWh/år)"]], hide_index=True, use_container_width=True)
    else:
        st.info("Inga inkopplade apparater att rangordna.")


with tab_settings:
    _render_settings_editor(settings_raw)
    st.divider()
    st.subheader("Nuvarande prisunderlag")
    s1, s2, s3 = st.columns(3)
    s1.metric("Månadssnitt spot hittills", _fmt(month_average, 4, " kr/kWh exkl. moms"))
    s2.metric("Aktuellt spotpris", _fmt(current_spot, 4, " kr/kWh exkl. moms"))
    s3.metric("Fasta avgifter", _fmt(fixed_annual_cost, 0, " kr/år inkl. moms"))
    st.caption("Fasta avgifter redovisas separat och påverkar inte scenariernas beräknade besparingar.")
