"""Hämtning, validering och lokal cache för svenska spotpriser.

Spotpriserna från elprisetjustnu.se anges i SEK/kWh exklusive moms.
Modulen har inga beroenden till gränssnitt eller andra applikationslager.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import requests


STOCKHOLM = ZoneInfo("Europe/Stockholm")
VALID_AREAS = frozenset({"SE1", "SE2", "SE3", "SE4"})
API_URL_TEMPLATE = (
    "https://www.elprisetjustnu.se/api/v1/prices/{year}/{month_day}_{area}.json"
)
REQUEST_TIMEOUT_SECONDS = 10
_CACHE_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(SE[1-4])\.json$")


@dataclass(frozen=True)
class PricePoint:
    """Ett prisintervall; SEK/kWh exklusive moms."""

    time_start: datetime
    time_end: datetime
    sek_per_kwh_exkl: float


@dataclass(frozen=True)
class PriceFetchResult:
    """Prisintervall och uppgift om varifrån de hämtades."""

    points: list[PricePoint]
    source: Literal["api", "cache", "cache_fallback"]
    target_date: date
    area: str


def _validate_area(area: str) -> None:
    if area not in VALID_AREAS:
        allowed = ", ".join(sorted(VALID_AREAS))
        raise ValueError(f"Ogiltigt elområde {area!r}. Tillåtna områden: {allowed}")


def _as_stockholm(value: datetime) -> datetime:
    """Returnera svensk lokal tid; naiva tider tolkas som svensk tid."""
    if value.tzinfo is None:
        return value.replace(tzinfo=STOCKHOLM)
    return value.astimezone(STOCKHOLM)


def _parse_price_payload(payload: Any) -> list[PricePoint]:
    if not isinstance(payload, list):
        raise ValueError("API-svaret måste vara en JSON-lista")

    points: list[PricePoint] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ValueError(f"Prispost {index} är inte ett JSON-objekt")
        try:
            start = datetime.fromisoformat(item["time_start"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(item["time_end"].replace("Z", "+00:00"))
            price = float(item["SEK_per_kWh"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"Ogiltig prispost {index}: {exc}") from exc

        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError(f"Prispost {index}: time_start saknar tidszon")
        if end.tzinfo is None or end.utcoffset() is None:
            raise ValueError(f"Prispost {index}: time_end saknar tidszon")
        if end <= start:
            raise ValueError(f"Prispost {index}: time_end måste vara efter time_start")
        if not math.isfinite(price):
            raise ValueError(f"Prispost {index}: priset måste vara ett ändligt tal")

        points.append(
            PricePoint(
                time_start=start,
                time_end=end,
                sek_per_kwh_exkl=price,
            )
        )

    return sorted(points, key=lambda point: point.time_start.timestamp())


def _read_cache_file(path: Path) -> tuple[Any, list[PricePoint]] | None:
    """Läs en användbar cachefil; tomma eller trasiga filer ignoreras."""
    try:
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
        if not isinstance(payload, list) or not payload:
            return None
        points = _parse_price_payload(payload)
        if not points:
            return None
        return payload, points
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return None


def _latest_cache_fallback(
    cache_dir: Path, area: str
) -> tuple[date, list[PricePoint]] | None:
    if not cache_dir.is_dir():
        return None

    candidates: list[tuple[date, Path]] = []
    for path in cache_dir.glob(f"*_{area}.json"):
        match = _CACHE_FILENAME_RE.match(path.name)
        if not match or match.group(2) != area:
            continue
        try:
            cached_date = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        candidates.append((cached_date, path))

    for cached_date, path in sorted(candidates, key=lambda item: item[0], reverse=True):
        cached = _read_cache_file(path)
        if cached is not None:
            return cached_date, cached[1]
    return None


def _fallback_or_raise(
    *,
    target_date: date,
    area: str,
    cache_dir: Path,
    cause: BaseException,
) -> PriceFetchResult:
    today = datetime.now(STOCKHOLM).date()
    if target_date > today:
        raise RuntimeError(
            f"Kunde inte hämta framtida elpriser för {target_date} ({area}); "
            "äldre cache används inte för framtida datum. "
            f"Orsak: {cause}"
        ) from cause

    cached = _latest_cache_fallback(cache_dir, area)
    if cached is not None:
        _cached_date, points = cached
        return PriceFetchResult(
            points=points,
            source="cache_fallback",
            target_date=target_date,
            area=area,
        )
    raise RuntimeError(
        f"Kunde inte hämta elpriser för {target_date} ({area}) och ingen "
        f"användbar cache finns. Orsak: {cause}"
    ) from cause


def get_prices_for_date(
    target_date: date,
    area: str,
    cache_dir: Path,
    force_refresh: bool = False,
    session: Any = None,
) -> PriceFetchResult | None:
    """Hämta dygnets spotpriser eller läs dem från lokal cache.

    Cachefilen innehåller API:ets råa JSON-lista. Dagens och historiska priser
    kan visas från senaste tillgängliga cache vid nätverksfel. För framtida
    datum returneras None vid API-404 eftersom morgondagens priser kan saknas.
    """
    _validate_area(area)
    cache_dir = Path(cache_dir)
    cache_path = cache_dir / f"{target_date.isoformat()}_{area}.json"

    if not force_refresh:
        cached = _read_cache_file(cache_path)
        if cached is not None:
            return PriceFetchResult(
                points=cached[1],
                source="cache",
                target_date=target_date,
                area=area,
            )

    client = requests if session is None else session
    url = API_URL_TEMPLATE.format(
        year=target_date.year,
        month_day=target_date.strftime("%m-%d"),
        area=area,
    )

    try:
        response = client.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
        status_code = getattr(response, "status_code", 200)

        if status_code == 404:
            today = datetime.now(STOCKHOLM).date()
            if target_date > today:
                # Viktigt: skapa inte en tom cachefil för ännu opublicerade priser.
                return None
            return _fallback_or_raise(
                target_date=target_date,
                area=area,
                cache_dir=cache_dir,
                cause=requests.HTTPError(f"HTTP 404 för {url}"),
            )

        if status_code >= 400:
            raise requests.HTTPError(f"HTTP {status_code} för {url}")

        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("API-svaret måste vara en JSON-lista")
        if not payload:
            # Inget prisunderlag: lämna cache orörd.
            return None
        points = _parse_price_payload(payload)

        cache_dir.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")

        return PriceFetchResult(
            points=points,
            source="api",
            target_date=target_date,
            area=area,
        )

    except (requests.RequestException, ValueError, TypeError, json.JSONDecodeError) as exc:
        return _fallback_or_raise(
            target_date=target_date,
            area=area,
            cache_dir=cache_dir,
            cause=exc,
        )


def _clock_seconds(value: datetime) -> float:
    local = _as_stockholm(value)
    return (
        local.hour * 3600
        + local.minute * 60
        + local.second
        + local.microsecond / 1_000_000
    )


def get_current_price_point(
    points: list[PricePoint], now: datetime | None = None
) -> PricePoint:
    """Hitta aktuellt intervall, även när prislistan kommer från en annan dag.

    För en fallback-dag matchas lokal klocktid. Om inget intervall täcker
    klockslaget används närmast föregående intervall (eller dagens första om
    klockslaget ligger före samtliga intervall).
    """
    if not points:
        raise ValueError("Kan inte välja aktuellt pris från en tom prislista")

    current = _as_stockholm(now or datetime.now(STOCKHOLM))

    # Först: korrekt jämförelse av faktiska tidpunkter när datumet stämmer.
    current_utc = current.astimezone(timezone.utc)
    for point in points:
        start_utc = _as_stockholm(point.time_start).astimezone(timezone.utc)
        end_utc = _as_stockholm(point.time_end).astimezone(timezone.utc)
        if start_utc <= current_utc < end_utc:
            return point

    # Fallback: datumet skiljer sig, men lokalt klockslag kan återanvändas.
    current_clock = _clock_seconds(current)
    clock_ranges: list[tuple[float, float, PricePoint]] = []
    for point in points:
        start_clock = _clock_seconds(point.time_start)
        end_clock = _clock_seconds(point.time_end)
        if end_clock <= start_clock:
            end_clock += 24 * 3600
        clock_ranges.append((start_clock, end_clock, point))

    for start_clock, end_clock, point in clock_ranges:
        adjusted_now = current_clock
        if end_clock > 24 * 3600 and adjusted_now < start_clock:
            adjusted_now += 24 * 3600
        if start_clock <= adjusted_now < end_clock:
            return point

    previous = [entry for entry in clock_ranges if entry[0] <= current_clock]
    if previous:
        return max(previous, key=lambda entry: entry[0])[2]
    return min(clock_ranges, key=lambda entry: entry[0])[2]


def summarize_day_prices(points: list[PricePoint]) -> dict[str, float | int]:
    """Sammanfatta dygnets priser i SEK/kWh exklusive moms."""
    if not points:
        raise ValueError("Kan inte sammanfatta en tom prislista")
    values = [point.sek_per_kwh_exkl for point in points]
    return {
        "min_exkl": min(values),
        "max_exkl": max(values),
        "mean_exkl": sum(values) / len(values),
        "count": len(values),
    }


def calculate_month_to_date_average_spot_exkl(
    up_to_date: date,
    area: str,
    cache_dir: Path,
    session: Any = None,
) -> float | None:
    """Medelvärde av tillgängliga prisintervall från månadens första dag.

    Dagar som inte kan hämtas hoppas över. En fallback från en annan dag
    används inte i snittet, eftersom det annars skulle dubbelräkna ett äldre
    dygn som om det vore prisdata för den saknade dagen.
    """
    _validate_area(area)
    first_day = up_to_date.replace(day=1)
    all_prices: list[float] = []
    current_day = first_day

    while current_day <= up_to_date:
        try:
            result = get_prices_for_date(
                target_date=current_day,
                area=area,
                cache_dir=cache_dir,
                session=session,
            )
        except RuntimeError:
            result = None

        if result is not None:
            # Endast prisposter som faktiskt tillhör den efterfrågade dagen.
            day_points = [
                point
                for point in result.points
                if _as_stockholm(point.time_start).date() == current_day
            ]
            all_prices.extend(point.sek_per_kwh_exkl for point in day_points)

        current_day += timedelta(days=1)

    if not all_prices:
        return None
    return sum(all_prices) / len(all_prices)
