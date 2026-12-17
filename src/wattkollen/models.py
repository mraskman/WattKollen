"""Datamodeller och JSON-laddning för WattKollen."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

PowerState = Literal["av", "vila", "pa"]
VALID_POWER_STATES = ("av", "vila", "pa")
VALID_SOURCES = ("tillverkare", "energimarkning", "uppskattning", "uppmatt")


@dataclass(frozen=True)
class DailySchedule:
    pa_timmar: float
    vila_timmar: float
    av_timmar: float

    def __post_init__(self) -> None:
        values = (self.pa_timmar, self.vila_timmar, self.av_timmar)
        if any(value < 0 for value in values):
            raise ValueError("Schematimmar får inte vara negativa")
        if abs(sum(values) - 24.0) > 1e-6:
            raise ValueError("pa_timmar + vila_timmar + av_timmar måste vara 24")


@dataclass(frozen=True)
class PowerMode:
    watt: float
    kalla: str
    min_watt: float | None = None
    max_watt: float | None = None

    def __post_init__(self) -> None:
        if self.watt < 0:
            raise ValueError("watt får inte vara negativt")
        if self.kalla not in VALID_SOURCES:
            raise ValueError(f"Ogiltig källa: {self.kalla!r}")
        if self.min_watt is not None and self.min_watt < 0:
            raise ValueError("min_watt får inte vara negativt")
        if self.max_watt is not None and self.max_watt < 0:
            raise ValueError("max_watt får inte vara negativt")
        if self.min_watt is not None and self.max_watt is not None:
            if self.min_watt > self.max_watt:
                raise ValueError("min_watt får inte överstiga max_watt")


@dataclass(frozen=True)
class Device:
    id: str
    namn: str
    rum: str
    kategori: str
    inkopplad: bool
    standard_lage: PowerState
    lagen: dict[str, PowerMode]
    schema_vardag: DailySchedule
    schema_helg: DailySchedule

    def __post_init__(self) -> None:
        if self.standard_lage not in VALID_POWER_STATES:
            raise ValueError(f"Ogiltigt standard_lage: {self.standard_lage!r}")
        missing = set(VALID_POWER_STATES) - set(self.lagen)
        if missing:
            raise ValueError(f"Apparaten saknar driftlägen: {sorted(missing)}")


@dataclass(frozen=True)
class ElhandelSettings:
    leverantor: str
    fast_avgift_per_manad_exkl: float
    rorliga_kostnader_ore_exkl: dict[str, float]


@dataclass(frozen=True)
class ElnatSettings:
    leverantor: str
    tariff: str
    abonnemang_per_ar_exkl: float
    overforing_fast_ore_per_kwh_exkl: float
    overforing_spot_procent: float


@dataclass(frozen=True)
class SkattSettings:
    energiskatt_ore_per_kwh_exkl: float


@dataclass(frozen=True)
class Settings:
    el_omrade: str
    avtalstyp: str
    moms_faktor: float
    ar: int
    elhandel: ElhandelSettings
    elnat: ElnatSettings
    skatt: SkattSettings

    def __post_init__(self) -> None:
        if self.moms_faktor < 1.0:
            raise ValueError("moms_faktor måste vara minst 1.0")


def _schedule(data: dict[str, Any]) -> DailySchedule:
    return DailySchedule(**data)


def _power_mode(data: dict[str, Any]) -> PowerMode:
    return PowerMode(**data)


def load_settings(path: str | Path) -> Settings:
    """Läs och validera inställningar från en JSON-fil."""
    with Path(path).open("r", encoding="utf-8") as file:
        data = json.load(file)
    return Settings(
        el_omrade=data["el_omrade"],
        avtalstyp=data["avtalstyp"],
        moms_faktor=float(data["moms_faktor"]),
        ar=int(data["ar"]),
        elhandel=ElhandelSettings(**data["elhandel"]),
        elnat=ElnatSettings(**data["elnat"]),
        skatt=SkattSettings(**data["skatt"]),
    )


def load_devices(path: str | Path) -> list[Device]:
    """Läs apparatlistan och bygg validerade datamodeller."""
    with Path(path).open("r", encoding="utf-8") as file:
        rows = json.load(file)
    devices: list[Device] = []
    for row in rows:
        devices.append(
            Device(
                id=row["id"],
                namn=row["namn"],
                rum=row["rum"],
                kategori=row["kategori"],
                inkopplad=bool(row.get("inkopplad", True)),
                standard_lage=row["standard_lage"],
                lagen={key: _power_mode(value) for key, value in row["lagen"].items()},
                schema_vardag=_schedule(row["schema_vardag"]),
                schema_helg=_schedule(row["schema_helg"]),
            )
        )
    return devices
