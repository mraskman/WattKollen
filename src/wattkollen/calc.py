"""Rena beräkningsfunktioner. Alla kostnader är i kronor om inget annat anges."""

from __future__ import annotations

from .models import Device, Settings, VALID_POWER_STATES


DAYS_PER_YEAR_WEEKDAY = 261
DAYS_PER_YEAR_WEEKEND = 104


def summa_elhandel_paslag_kr_exkl(settings: Settings) -> float:
    """Summa elhandelns rörliga påslag, konverterad från öre till kr/kWh."""
    ore = sum(settings.elhandel.rorliga_kostnader_ore_exkl.values())
    return ore / 100.0


def rorligt_elnat_kr_per_kwh_exkl(
    manadssnitt_spot_kr_exkl: float, settings: Settings
) -> float:
    elnat = settings.elnat
    return (
        elnat.overforing_fast_ore_per_kwh_exkl / 100.0
        + manadssnitt_spot_kr_exkl * elnat.overforing_spot_procent
    )


def total_rorlig_kostnad_per_kwh_exkl(
    spot_kr_exkl: float, manadssnitt_spot_kr_exkl: float, settings: Settings
) -> float:
    return (
        spot_kr_exkl
        + summa_elhandel_paslag_kr_exkl(settings)
        + rorligt_elnat_kr_per_kwh_exkl(manadssnitt_spot_kr_exkl, settings)
        + settings.skatt.energiskatt_ore_per_kwh_exkl / 100.0
    )


def total_rorlig_kostnad_per_kwh_inkl(
    spot_kr_exkl: float, manadssnitt_spot_kr_exkl: float, settings: Settings
) -> float:
    """Slutlig rörlig kostnad inklusive moms; moms läggs på här en gång."""
    return total_rorlig_kostnad_per_kwh_exkl(
        spot_kr_exkl, manadssnitt_spot_kr_exkl, settings
    ) * settings.moms_faktor


def fast_arskostnad_exkl(settings: Settings) -> float:
    return (
        settings.elhandel.fast_avgift_per_manad_exkl * 12
        + settings.elnat.abonnemang_per_ar_exkl
    )


def fast_arskostnad_inkl(settings: Settings) -> float:
    """Separat fast årskostnad inklusive moms; aldrig del av rörlig kWh-kostnad."""
    return fast_arskostnad_exkl(settings) * settings.moms_faktor


def berakna_total_effekt_w(
    devices: list[Device],
    lage_override: dict[str, str] | None = None,
    avaktiverade_ids: set[str] | None = None,
) -> float:
    lage_override = lage_override or {}
    avaktiverade_ids = avaktiverade_ids or set()
    total = 0.0
    for device in devices:
        if not device.inkopplad or device.id in avaktiverade_ids:
            continue
        lage = lage_override.get(device.id, device.standard_lage)
        if lage not in VALID_POWER_STATES:
            raise ValueError(f"Ogiltigt driftläge {lage!r} för {device.id}")
        total += device.lagen[lage].watt
    return total


def berakna_timkostnad_kr(effekt_w: float, kwh_pris_kr_inkl: float) -> float:
    """Beräkna timkostnad; negativt elpris är tillåtet, negativ effekt inte."""
    if effekt_w < 0:
        raise ValueError("Effekt får inte vara negativ")
    return (effekt_w / 1000.0) * kwh_pris_kr_inkl


def berakna_dygnsenergi_kwh(
    device: Device,
    ar_helg: bool = False,
    avaktiverade_ids: set[str] | None = None,
) -> float:
    avaktiverade_ids = avaktiverade_ids or set()
    if not device.inkopplad or device.id in avaktiverade_ids:
        return 0.0
    schedule = device.schema_helg if ar_helg else device.schema_vardag
    energy_wh = (
        device.lagen["pa"].watt * schedule.pa_timmar
        + device.lagen["vila"].watt * schedule.vila_timmar
        + device.lagen["av"].watt * schedule.av_timmar
    )
    return energy_wh / 1000.0


def berakna_arsenergi_kwh(
    devices: list[Device], avaktiverade_ids: set[str] | None = None
) -> float:
    """Årsenergi med 261 vardagar + 104 helgdagar = 365 dagar."""
    return sum(
        DAYS_PER_YEAR_WEEKDAY * berakna_dygnsenergi_kwh(device, False, avaktiverade_ids)
        + DAYS_PER_YEAR_WEEKEND * berakna_dygnsenergi_kwh(device, True, avaktiverade_ids)
        for device in devices
    )
