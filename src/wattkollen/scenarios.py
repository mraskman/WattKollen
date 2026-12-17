"""Scenarier, apparatkombinationer och rörliga besparingskalkyler.

Modulen är fristående från användargränssnittet. Fasta abonnemangsavgifter
hanteras avsiktligt inte här eftersom de inte påverkas av apparaternas drift.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .calc import DAYS_PER_YEAR_WEEKDAY, DAYS_PER_YEAR_WEEKEND, total_rorlig_kostnad_per_kwh_inkl
from .models import DailySchedule, Device, Settings, VALID_POWER_STATES


@dataclass(frozen=True)
class Scenario:
    """Ett drift-/avstängningsscenario för en uppsättning apparater."""

    id: str
    namn: str
    beskrivning: str = ""
    avaktiverade_ids: set[str] = field(default_factory=set)
    aktiverade_ids: set[str] = field(default_factory=set)
    lage_override: dict[str, str] = field(default_factory=dict)
    schema_override_vardag: dict[str, DailySchedule] = field(default_factory=dict)
    schema_override_helg: dict[str, DailySchedule] = field(default_factory=dict)


def _is_enabled(device: Device, scenario: Scenario) -> bool:
    # Explicit avaktivering har företräde om ett ID av misstag finns i båda set.
    return device.id not in scenario.avaktiverade_ids and (
        device.inkopplad or device.id in scenario.aktiverade_ids
    )


def berakna_effekt_for_scenario(devices: list[Device], scenario: Scenario) -> float:
    """Summera aktuell effekt enligt scenario, inklusive aktivering av valfria enheter."""
    total = 0.0
    for device in devices:
        if not _is_enabled(device, scenario):
            continue
        lage = scenario.lage_override.get(device.id, device.standard_lage)
        if lage not in VALID_POWER_STATES:
            raise ValueError(f"Ogiltigt driftläge {lage!r} för {device.id}")
        total += device.lagen[lage].watt
    return total


def berakna_arsenergi_for_scenario(devices: list[Device], scenario: Scenario) -> float:
    """Beräkna årsenergi med 261 vardagar och 104 helgdagar."""
    total_kwh = 0.0
    for device in devices:
        if not _is_enabled(device, scenario):
            continue

        weekday = scenario.schema_override_vardag.get(device.id, device.schema_vardag)
        weekend = scenario.schema_override_helg.get(device.id, device.schema_helg)

        weekday_wh = (
            device.lagen["pa"].watt * weekday.pa_timmar
            + device.lagen["vila"].watt * weekday.vila_timmar
            + device.lagen["av"].watt * weekday.av_timmar
        )
        weekend_wh = (
            device.lagen["pa"].watt * weekend.pa_timmar
            + device.lagen["vila"].watt * weekend.vila_timmar
            + device.lagen["av"].watt * weekend.av_timmar
        )
        total_kwh += (
            DAYS_PER_YEAR_WEEKDAY * weekday_wh
            + DAYS_PER_YEAR_WEEKEND * weekend_wh
        ) / 1000.0

    return total_kwh


def jamfor_scenarier(
    devices: list[Device],
    bas_scenario: Scenario,
    nytt_scenario: Scenario,
    antaget_spot_kr_exkl: float,
    manadssnitt_spot_kr_exkl: float,
    settings: Settings,
) -> dict[str, float]:
    """Jämför scenarier enbart med rörlig elpriskostnad inklusive moms.

    Fasta avgifter exkluderas helt, oavsett värdet i Settings.
    """
    bas_kwh = berakna_arsenergi_for_scenario(devices, bas_scenario)
    ny_kwh = berakna_arsenergi_for_scenario(devices, nytt_scenario)
    rorligt_pris_inkl = total_rorlig_kostnad_per_kwh_inkl(
        antaget_spot_kr_exkl,
        manadssnitt_spot_kr_exkl,
        settings,
    )
    bas_kr = bas_kwh * rorligt_pris_inkl
    ny_kr = ny_kwh * rorligt_pris_inkl
    besparing_kwh = bas_kwh - ny_kwh
    besparing_kr = bas_kr - ny_kr

    return {
        "bas_kwh_ar": bas_kwh,
        "ny_kwh_ar": ny_kwh,
        "besparing_kwh_ar": besparing_kwh,
        "bas_kr_ar": bas_kr,
        "ny_kr_ar": ny_kr,
        "besparing_kr_ar": besparing_kr,
        "besparing_kr_manad": besparing_kr / 12.0,
    }


def hamta_forvalda_scenarier() -> list[Scenario]:
    """Returnera de fyra grundscenarier som följer med WattKollen."""
    jul_schema = DailySchedule(pa_timmar=6.0, vila_timmar=0.0, av_timmar=18.0)
    return [
        Scenario(
            id="nulage",
            namn="Nuläge (standard)",
            beskrivning="Alla inkopplade apparater använder sina standardlägen och scheman.",
        ),
        Scenario(
            id="sonos-urkopplade",
            namn="Sonos surround + Sub urkopplade",
            beskrivning="Play:3 vänster/höger och Sub kopplas bort helt.",
            avaktiverade_ids={"sonos-play3-vanster", "sonos-play3-hoger", "sonos-sub"},
        ),
        Scenario(
            id="semesterlage",
            namn="Semesterläge",
            beskrivning="Allt utom routern kopplas bort.",
            avaktiverade_ids={
                "sonos-playbar",
                "sonos-play3-vanster",
                "sonos-play3-hoger",
                "sonos-sub",
                "lg-nanocell-tv",
                "yamaha-forstarkare",
                "philips-dvp9000s",
                "skivspelare-1",
                "skivspelare-2",
                "kassettbandspelare",
                "julstjarna",
            },
        ),
        Scenario(
            id="julmys",
            namn="Julmys (med Julstjärna)",
            beskrivning="Standardapparaterna kompletteras med en julstjärna som lyser sex timmar per dygn.",
            aktiverade_ids={"julstjarna"},
            lage_override={"julstjarna": "pa"},
            schema_override_vardag={"julstjarna": jul_schema},
            schema_override_helg={"julstjarna": jul_schema},
        ),
    ]


def topp_viloforbrukare(devices: list[Device], antal: int = 5) -> list[dict[str, float | str]]:
    """Rangordna inkopplade apparaters uppskattade årliga vilolägesenergi."""
    if antal < 0:
        raise ValueError("antal får inte vara negativt")

    result: list[dict[str, float | str]] = []
    for device in devices:
        if not device.inkopplad:
            continue
        standby_kwh = device.lagen["vila"].watt * (
            device.schema_vardag.vila_timmar * DAYS_PER_YEAR_WEEKDAY
            + device.schema_helg.vila_timmar * DAYS_PER_YEAR_WEEKEND
        ) / 1000.0
        result.append(
            {
                "id": device.id,
                "namn": device.namn,
                "vila_watt": device.lagen["vila"].watt,
                "kwh_ar": standby_kwh,
            }
        )

    return sorted(result, key=lambda row: float(row["kwh_ar"]), reverse=True)[:antal]
