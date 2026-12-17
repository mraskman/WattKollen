from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from wattkollen.models import load_devices, load_settings
from wattkollen.scenarios import (
    Scenario,
    berakna_arsenergi_for_scenario,
    berakna_effekt_for_scenario,
    hamta_forvalda_scenarier,
    jamfor_scenarier,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def devices():
    return load_devices(ROOT / "data" / "devices.json")


@pytest.fixture
def settings():
    return load_settings(ROOT / "data" / "settings.json")


def _scenario_by_id(scenarios, scenario_id: str):
    return next(s for s in scenarios if s.id == scenario_id)


def test_julstjarna_can_be_activated_even_when_device_is_unplugged(devices):
    julstjarna = next(d for d in devices if d.id == "julstjarna")
    assert julstjarna.inkopplad is False

    scenario = _scenario_by_id(hamta_forvalda_scenarier(), "julmys")
    assert berakna_effekt_for_scenario([julstjarna], scenario) == pytest.approx(4.5)
    assert berakna_arsenergi_for_scenario([julstjarna], scenario) == pytest.approx(
        4.5 * 6 * 365 / 1000
    )


def test_sonos_off_scenario_removes_exactly_12_6_w_from_idle_effect(devices):
    scenarios = hamta_forvalda_scenarier()
    baseline = _scenario_by_id(scenarios, "nulage")
    sonos_off = _scenario_by_id(scenarios, "sonos-urkopplade")
    sonos_devices = [d for d in devices if d.id.startswith("sonos-") and d.id != "sonos-playbar"]

    before = berakna_effekt_for_scenario(sonos_devices, baseline)
    after = berakna_effekt_for_scenario(sonos_devices, sonos_off)
    assert before - after == pytest.approx(12.6)


def test_sonos_scenario_calculates_annual_kwh_and_variable_kr_savings(devices, settings):
    scenarios = hamta_forvalda_scenarier()
    result = jamfor_scenarier(
        devices,
        _scenario_by_id(scenarios, "nulage"),
        _scenario_by_id(scenarios, "sonos-urkopplade"),
        antaget_spot_kr_exkl=1.0,
        manadssnitt_spot_kr_exkl=1.0,
        settings=settings,
    )
    # Beräknat från respektive apparats vardags-/helgschema, inte 12,6 W * 8760 h.
    expected_kwh = 173.4412
    assert result["besparing_kwh_ar"] == pytest.approx(expected_kwh)
    assert result["besparing_kr_ar"] == pytest.approx(expected_kwh * (result["bas_kr_ar"] / result["bas_kwh_ar"]))
    assert result["besparing_kr_ar"] > 0
    assert result["besparing_kr_manad"] == pytest.approx(result["besparing_kr_ar"] / 12)


def test_semester_mode_leaves_only_router_running(devices):
    scenario = _scenario_by_id(hamta_forvalda_scenarier(), "semesterlage")
    assert berakna_effekt_for_scenario(devices, scenario) == pytest.approx(12.0)
    assert berakna_arsenergi_for_scenario(devices, scenario) == pytest.approx(0.288 * 365)


def test_fixed_fees_do_not_change_scenario_savings_by_even_one_ore(devices, settings):
    scenarios = hamta_forvalda_scenarier()
    baseline = _scenario_by_id(scenarios, "nulage")
    reduced = _scenario_by_id(scenarios, "sonos-urkopplade")
    original = jamfor_scenarier(devices, baseline, reduced, 1.0, 1.0, settings)

    changed_elhandel = replace(settings.elhandel, fast_avgift_per_manad_exkl=99999.0)
    changed_elnat = replace(settings.elnat, abonnemang_per_ar_exkl=88888.0)
    changed_settings = replace(settings, elhandel=changed_elhandel, elnat=changed_elnat)
    changed = jamfor_scenarier(devices, baseline, reduced, 1.0, 1.0, changed_settings)

    assert changed["besparing_kr_ar"] == pytest.approx(original["besparing_kr_ar"], abs=0.0)
    assert changed["besparing_kr_manad"] == pytest.approx(original["besparing_kr_manad"], abs=0.0)


def test_scenario_rejects_invalid_current_mode(devices):
    scenario = Scenario(id="bad", namn="Fel läge", lage_override={"router": "boost"})
    with pytest.raises(ValueError, match="Ogiltigt driftläge"):
        berakna_effekt_for_scenario(devices, scenario)


def test_standby_list_is_ranked_by_annual_vila_energy(devices):
    from wattkollen.scenarios import topp_viloforbrukare

    rows = topp_viloforbrukare(devices, antal=5)
    assert len(rows) == 5
    assert [row["kwh_ar"] for row in rows] == sorted(
        [row["kwh_ar"] for row in rows], reverse=True
    )
    assert all(row["id"] != "julstjarna" for row in rows)
