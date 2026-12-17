from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from wattkollen.calc import (
    berakna_dygnsenergi_kwh,
    berakna_arsenergi_kwh,
    berakna_timkostnad_kr,
    berakna_total_effekt_w,
    fast_arskostnad_exkl,
    fast_arskostnad_inkl,
    rorligt_elnat_kr_per_kwh_exkl,
    summa_elhandel_paslag_kr_exkl,
    total_rorlig_kostnad_per_kwh_exkl,
    total_rorlig_kostnad_per_kwh_inkl,
)
from wattkollen.models import DailySchedule, PowerMode, load_devices, load_settings


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = load_settings(ROOT / "data" / "settings.json")
DEVICES = load_devices(ROOT / "data" / "devices.json")


def test_daily_schedule_requires_24_hours() -> None:
    with pytest.raises(ValueError):
        DailySchedule(pa_timmar=2, vila_timmar=3, av_timmar=18)
    with pytest.raises(ValueError):
        DailySchedule(pa_timmar=-1, vila_timmar=25, av_timmar=0)


def test_daily_schedule_accepts_float_tolerance() -> None:
    DailySchedule(pa_timmar=8.0, vila_timmar=8.0, av_timmar=8.0000005)



def test_negative_power_is_rejected() -> None:
    with pytest.raises(ValueError):
        PowerMode(watt=-0.1, kalla="uppskattning")


def test_vat_factor_below_one_is_rejected() -> None:
    with pytest.raises(ValueError):
        replace(SETTINGS, moms_faktor=0.99)

def test_sonos_package_standby_is_18_7_w() -> None:
    sonos = [device for device in DEVICES if device.id.startswith("sonos-")]
    assert berakna_total_effekt_w(sonos) == pytest.approx(18.7)


def test_sonos_without_playbar_is_12_6_w() -> None:
    sonos = [device for device in DEVICES if device.id.startswith("sonos-")]
    assert berakna_total_effekt_w(sonos, avaktiverade_ids={"sonos-playbar"}) == pytest.approx(12.6)


def test_deactivated_devices_contribute_zero() -> None:
    assert berakna_total_effekt_w(DEVICES, avaktiverade_ids={d.id for d in DEVICES}) == 0.0


def test_unplugged_device_contributes_zero_even_with_override() -> None:
    julstjarna = next(d for d in DEVICES if d.id == "julstjarna")
    assert berakna_total_effekt_w([julstjarna], {"julstjarna": "pa"}) == 0.0


def test_invalid_mode_is_rejected() -> None:
    router = next(d for d in DEVICES if d.id == "router")
    with pytest.raises(ValueError):
        berakna_total_effekt_w([router], {"router": "standby"})


def test_vat_is_applied_once() -> None:
    spot = 1.0
    monthly_average = 1.0
    exkl = total_rorlig_kostnad_per_kwh_exkl(spot, monthly_average, SETTINGS)
    inkl = total_rorlig_kostnad_per_kwh_inkl(spot, monthly_average, SETTINGS)
    assert inkl == pytest.approx(exkl * 1.25)
    assert inkl != pytest.approx(exkl * 1.25 * 1.25)


def test_elhandel_addons_are_converted_from_ore_to_kronor() -> None:
    assert summa_elhandel_paslag_kr_exkl(SETTINGS) == pytest.approx(0.2071)


def test_variable_grid_charge() -> None:
    assert rorligt_elnat_kr_per_kwh_exkl(2.0, SETTINGS) == pytest.approx(0.124 + 0.15)


def test_fixed_costs_are_separate_and_vat_is_applied_once() -> None:
    expected_exkl = 55.20 * 12 + 1668.00
    assert fast_arskostnad_exkl(SETTINGS) == pytest.approx(expected_exkl)
    assert fast_arskostnad_inkl(SETTINGS) == pytest.approx(expected_exkl * 1.25)


def test_hourly_cost_uses_watts_as_fraction_of_kwh() -> None:
    assert berakna_timkostnad_kr(500, 2.0) == pytest.approx(1.0)


def test_hourly_cost_allows_negative_electricity_price() -> None:
    assert berakna_timkostnad_kr(500, -0.5) == pytest.approx(-0.25)


def test_hourly_cost_rejects_negative_power() -> None:
    with pytest.raises(ValueError):
        berakna_timkostnad_kr(-1, -0.5)


def test_daily_energy_uses_schedule_and_mode_power() -> None:
    router = next(d for d in DEVICES if d.id == "router")
    assert berakna_dygnsenergi_kwh(router) == pytest.approx(0.288)
    assert berakna_dygnsenergi_kwh(router, ar_helg=True) == pytest.approx(0.288)


def test_disabled_device_has_zero_daily_energy() -> None:
    router = next(d for d in DEVICES if d.id == "router")
    assert berakna_dygnsenergi_kwh(router, avaktiverade_ids={"router"}) == 0.0


def test_annual_energy_uses_261_weekdays_and_104_weekend_days() -> None:
    router = next(d for d in DEVICES if d.id == "router")
    assert berakna_arsenergi_kwh([router]) == pytest.approx(0.288 * 365)


def test_greenely_november_2026_invoice_arithmetic() -> None:
    """Fakturauppgifter: kontrollera elhandel exkl./inkl. moms och fast avgift."""
    kwh = 102.27
    spot_kr_per_kwh_exkl = 2.7894
    addon_kr_per_kwh_exkl = 20.71 / 100
    fixed_month_exkl = 55.20
    assert summa_elhandel_paslag_kr_exkl(SETTINGS) == pytest.approx(addon_kr_per_kwh_exkl)
    subtotal_exkl = kwh * (spot_kr_per_kwh_exkl + summa_elhandel_paslag_kr_exkl(SETTINGS)) + fixed_month_exkl
    total_inkl = subtotal_exkl * SETTINGS.moms_faktor
    assert total_inkl == pytest.approx(452.06506875)
    # Normal avrundning till ören blir 452,07 kr, inte det angivna 452,06 kr.
    assert round(total_inkl, 2) == 452.07


def test_oresundskraft_sep_oct_2026_invoice_arithmetic() -> None:
    """Abonnemang 61/365 år + överföring + skatt + månadsvisa spotpåslag."""
    kwh = 274
    fixed_grid_exkl = 1932 * 61 / 365
    invoice_settings = replace(
        SETTINGS,
        elnat=replace(
            SETTINGS.elnat,
            overforing_fast_ore_per_kwh_exkl=13.60,
            overforing_spot_procent=0.0557,
        ),
    )
    sep_spot_average = 1.202
    okt_spot_average = 1.567
    sep_rorligt_exkl = rorligt_elnat_kr_per_kwh_exkl(sep_spot_average, invoice_settings) * 137
    okt_rorligt_exkl = rorligt_elnat_kr_per_kwh_exkl(okt_spot_average, invoice_settings) * 137
    tax_exkl = kwh * (36.00 / 100)
    total_inkl = (fixed_grid_exkl + sep_rorligt_exkl + okt_rorligt_exkl + tax_exkl) * SETTINGS.moms_faktor
    assert total_inkl == pytest.approx(599.8951923510274)
    assert round(total_inkl, 2) == 599.90


def test_all_device_schedules_are_valid_and_have_source_labels() -> None:
    for device in DEVICES:
        assert set(device.lagen) == {"av", "vila", "pa"}
        for mode in device.lagen.values():
            assert mode.kalla in {"tillverkare", "energimarkning", "uppskattning", "uppmatt"}
