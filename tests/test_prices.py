from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests

from wattkollen.prices import (
    PricePoint,
    calculate_month_to_date_average_spot_exkl,
    get_current_price_point,
    get_prices_for_date,
    summarize_day_prices,
)


STOCKHOLM = ZoneInfo("Europe/Stockholm")


def make_payload(day: date, count: int, start_price: float = 1.0) -> list[dict[str, Any]]:
    """Bygg API-liknande prisdata med intervall som täcker ett normalt dygn."""
    interval_minutes = 60 if count == 24 else 15 if count in {92, 96, 100} else 1440 // count
    midnight = datetime(day.year, day.month, day.day, tzinfo=STOCKHOLM)
    midnight_utc = midnight.astimezone(timezone.utc)
    payload = []
    for index in range(count):
        # Stega i UTC så 23- och 25-timmarsdygn får korrekta lokala tidsstämplar.
        start = (midnight_utc + timedelta(minutes=index * interval_minutes)).astimezone(STOCKHOLM)
        end = (midnight_utc + timedelta(minutes=(index + 1) * interval_minutes)).astimezone(STOCKHOLM)
        payload.append(
            {
                "SEK_per_kWh": start_price + index / 100,
                "time_start": start.isoformat(),
                "time_end": end.isoformat(),
            }
        )
    return payload


class FakeResponse:
    def __init__(self, payload: Any = None, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload


class FakeSession:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, int]] = []

    def get(self, url: str, timeout: int) -> FakeResponse:
        self.calls.append((url, timeout))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def write_cache(cache_dir: Path, day: date, area: str, payload: list[dict[str, Any]]) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{day.isoformat()}_{area}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_fetches_96_quarter_hour_prices_and_caches_raw_json(tmp_path: Path) -> None:
    target = date(2026, 12, 16)
    payload = make_payload(target, 96, start_price=-0.1)
    session = FakeSession(FakeResponse(payload))

    result = get_prices_for_date(target, "SE4", tmp_path, session=session)

    assert result is not None
    assert result.source == "api"
    assert result.target_date == target
    assert result.area == "SE4"
    assert len(result.points) == 96
    assert result.points[0].sek_per_kwh_exkl == pytest.approx(-0.1)
    assert session.calls[0][1] == 10
    cache_path = tmp_path / f"{target.isoformat()}_SE4.json"
    assert json.loads(cache_path.read_text(encoding="utf-8")) == payload


@pytest.mark.parametrize(
    ("target", "count"),
    [(date(2026, 3, 29), 92), (date(2026, 10, 25), 100)],
)
def test_fetches_dst_days_with_92_or_100_quarters(
    tmp_path: Path, target: date, count: int
) -> None:
    payload = make_payload(target, count, start_price=0.5)
    session = FakeSession(FakeResponse(payload))

    result = get_prices_for_date(target, "SE4", tmp_path, session=session)

    assert result is not None
    assert len(result.points) == count
    assert result.points[0].time_start.astimezone(STOCKHOLM).date() == target


def test_fetches_24_hourly_prices_without_hardcoded_quarter_count(tmp_path: Path) -> None:
    target = date(2024, 4, 10)
    payload = make_payload(target, 24, start_price=0.25)
    session = FakeSession(FakeResponse(payload))

    result = get_prices_for_date(target, "SE3", tmp_path, session=session)

    assert result is not None
    assert len(result.points) == 24
    assert result.points[1].time_start.hour == 1
    assert result.points[1].sek_per_kwh_exkl == pytest.approx(0.26)


def test_second_request_uses_exact_cache_without_api_call(tmp_path: Path) -> None:
    target = date(2026, 12, 15)
    session = FakeSession(FakeResponse(make_payload(target, 96)))

    first = get_prices_for_date(target, "SE4", tmp_path, session=session)
    second = get_prices_for_date(target, "SE4", tmp_path, session=session)

    assert first is not None and first.source == "api"
    assert second is not None and second.source == "cache"
    assert len(session.calls) == 1


def test_future_404_returns_none_and_does_not_create_cache_file(tmp_path: Path) -> None:
    tomorrow = datetime.now(STOCKHOLM).date() + timedelta(days=1)
    session = FakeSession(FakeResponse(status_code=404))

    result = get_prices_for_date(tomorrow, "SE4", tmp_path, session=session)

    assert result is None
    assert not (tmp_path / f"{tomorrow.isoformat()}_SE4.json").exists()
    assert list(tmp_path.iterdir()) == []


def test_future_network_error_does_not_use_an_old_price_as_future_price(
    tmp_path: Path,
) -> None:
    today = datetime.now(STOCKHOLM).date()
    tomorrow = today + timedelta(days=1)
    write_cache(tmp_path, today, "SE4", make_payload(today, 96, 1.0))
    session = FakeSession(requests.ConnectionError("offline"))

    with pytest.raises(RuntimeError, match="äldre cache används inte"):
        get_prices_for_date(tomorrow, "SE4", tmp_path, session=session)


def test_request_exception_uses_latest_cache_for_same_area(tmp_path: Path) -> None:
    older = date(2026, 12, 10)
    latest = date(2026, 12, 12)
    requested = date(2026, 12, 16)
    write_cache(tmp_path, older, "SE4", make_payload(older, 24, 1.0))
    latest_payload = make_payload(latest, 96, 2.0)
    write_cache(tmp_path, latest, "SE4", latest_payload)
    write_cache(tmp_path, latest, "SE3", make_payload(latest, 96, 9.0))
    session = FakeSession(requests.Timeout("offline"))

    result = get_prices_for_date(requested, "SE4", tmp_path, session=session)

    assert result is not None
    assert result.source == "cache_fallback"
    assert result.target_date == requested
    assert result.points[0].sek_per_kwh_exkl == pytest.approx(2.0)


def test_offline_without_any_cache_raises_clear_runtime_error(tmp_path: Path) -> None:
    target = date(2026, 12, 16)
    session = FakeSession(requests.ConnectionError("offline"))

    with pytest.raises(RuntimeError, match="ingen användbar cache"):
        get_prices_for_date(target, "SE4", tmp_path, session=session)


def test_invalid_swedish_electricity_area_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Ogiltigt elområde"):
        get_prices_for_date(date(2026, 12, 16), "DK1", tmp_path, session=FakeSession())


def test_empty_or_corrupt_exact_cache_is_not_treated_as_a_hit(tmp_path: Path) -> None:
    target = date(2026, 12, 16)
    cache_path = tmp_path / f"{target.isoformat()}_SE4.json"
    cache_path.write_text("[]", encoding="utf-8")
    session = FakeSession(FakeResponse(make_payload(target, 24)))

    result = get_prices_for_date(target, "SE4", tmp_path, session=session)

    assert result is not None and result.source == "api"
    assert len(result.points) == 24
    assert len(session.calls) == 1


def test_get_current_price_point_matches_exact_same_date_interval() -> None:
    target = date(2026, 12, 17)
    payload = make_payload(target, 96)
    points = [
        PricePoint(
            time_start=datetime.fromisoformat(item["time_start"]),
            time_end=datetime.fromisoformat(item["time_end"]),
            sek_per_kwh_exkl=float(item["SEK_per_kWh"]),
        )
        for item in payload
    ]
    now = datetime(2026, 12, 17, 14, 8, tzinfo=STOCKHOLM)

    current = get_current_price_point(points, now)

    assert current.time_start.hour == 14
    assert current.time_start.minute == 0
    assert current.sek_per_kwh_exkl == pytest.approx(1.0 + 56 / 100)


def test_get_current_price_point_matches_clock_time_on_fallback_date() -> None:
    fallback_day = date(2026, 12, 10)
    payload = make_payload(fallback_day, 96, start_price=2.0)
    points = [
        PricePoint(
            time_start=datetime.fromisoformat(item["time_start"]),
            time_end=datetime.fromisoformat(item["time_end"]),
            sek_per_kwh_exkl=float(item["SEK_per_kWh"]),
        )
        for item in payload
    ]
    now = datetime(2026, 12, 17, 10, 37, tzinfo=STOCKHOLM)

    current = get_current_price_point(points, now)

    assert current.time_start.hour == 10
    assert current.time_start.minute == 30
    assert current.sek_per_kwh_exkl == pytest.approx(2.0 + 42 / 100)


def test_get_current_price_point_uses_nearest_previous_interval() -> None:
    fallback_day = date(2026, 12, 10)
    payload = make_payload(fallback_day, 24, start_price=1.0)
    points = [
        PricePoint(
            time_start=datetime.fromisoformat(item["time_start"]),
            time_end=datetime.fromisoformat(item["time_end"]),
            sek_per_kwh_exkl=float(item["SEK_per_kWh"]),
        )
        for item in payload
    ]
    now = datetime(2026, 12, 17, 10, 59, tzinfo=STOCKHOLM)

    current = get_current_price_point(points, now)

    assert current.time_start.hour == 10


def test_get_current_price_point_rejects_empty_list() -> None:
    with pytest.raises(ValueError, match="tom prislista"):
        get_current_price_point([])


def test_summarize_day_prices_returns_min_max_mean_and_count() -> None:
    day = date(2026, 12, 17)
    payload = make_payload(day, 3, start_price=-0.2)
    points = [
        PricePoint(
            datetime.fromisoformat(item["time_start"]),
            datetime.fromisoformat(item["time_end"]),
            float(item["SEK_per_kWh"]),
        )
        for item in payload
    ]

    summary = summarize_day_prices(points)

    assert summary["min_exkl"] == pytest.approx(-0.2)
    assert summary["max_exkl"] == pytest.approx(-0.18)
    assert summary["mean_exkl"] == pytest.approx(-0.19)
    assert summary["count"] == 3


def test_summarize_day_prices_rejects_empty_list() -> None:
    with pytest.raises(ValueError, match="tom prislista"):
        summarize_day_prices([])


def test_month_to_date_average_uses_all_available_intervals(tmp_path: Path) -> None:
    jan_1 = date(2026, 1, 1)
    jan_2 = date(2026, 1, 2)
    jan_3 = date(2026, 1, 3)
    write_cache(
        tmp_path,
        jan_1,
        "SE4",
        [
            {
                "SEK_per_kWh": 1.0,
                "time_start": datetime(2026, 1, 1, 0, tzinfo=STOCKHOLM).isoformat(),
                "time_end": datetime(2026, 1, 1, 1, tzinfo=STOCKHOLM).isoformat(),
            },
            {
                "SEK_per_kWh": 3.0,
                "time_start": datetime(2026, 1, 1, 1, tzinfo=STOCKHOLM).isoformat(),
                "time_end": datetime(2026, 1, 1, 2, tzinfo=STOCKHOLM).isoformat(),
            },
        ],
    )
    write_cache(
        tmp_path,
        jan_2,
        "SE4",
        [
            {
                "SEK_per_kWh": 5.0,
                "time_start": datetime(2026, 1, 2, 0, tzinfo=STOCKHOLM).isoformat(),
                "time_end": datetime(2026, 1, 2, 1, tzinfo=STOCKHOLM).isoformat(),
            }
        ],
    )
    session = FakeSession(FakeResponse(make_payload(jan_3, 1, start_price=7.0)))

    average = calculate_month_to_date_average_spot_exkl(
        up_to_date=jan_3,
        area="SE4",
        cache_dir=tmp_path,
        session=session,
    )

    assert average == pytest.approx(4.0)
    assert len(session.calls) == 1


def test_month_average_skips_fallback_points_from_other_dates(tmp_path: Path) -> None:
    jan_1 = date(2026, 1, 1)
    jan_2 = date(2026, 1, 2)
    write_cache(
        tmp_path,
        jan_1,
        "SE4",
        [
            {
                "SEK_per_kWh": 2.0,
                "time_start": datetime(2026, 1, 1, 0, tzinfo=STOCKHOLM).isoformat(),
                "time_end": datetime(2026, 1, 1, 1, tzinfo=STOCKHOLM).isoformat(),
            }
        ],
    )
    session = FakeSession(requests.ConnectionError("offline"))

    average = calculate_month_to_date_average_spot_exkl(
        up_to_date=jan_2,
        area="SE4",
        cache_dir=tmp_path,
        session=session,
    )

    assert average == pytest.approx(2.0)


def test_month_average_returns_none_when_no_prices_are_available(tmp_path: Path) -> None:
    session = FakeSession(requests.ConnectionError("offline"))

    average = calculate_month_to_date_average_spot_exkl(
        up_to_date=date(2026, 1, 1),
        area="SE4",
        cache_dir=tmp_path,
        session=session,
    )

    assert average is None
