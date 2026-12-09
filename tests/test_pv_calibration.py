from datetime import datetime, timedelta
import pytest
from src.manager.providers import Providers
from src.manager.settings import Settings
from src.manager.domain import UTC, Telemetry
from src.manager.store import SQLiteStore
from src.manager.load_profile import LOAD_PROFILE_VERSION


@pytest.mark.asyncio
@pytest.mark.parametrize("age,usable", [(2, True), (8, True), (45, True), (46, False)])
async def test_overcast_day_uses_bounded_prior_calibration(tmp_path, age, usable):
    now = datetime(2026, 10, 21, 8, tzinfo=UTC)
    store = SQLiteStore(tmp_path / "state.db")
    store.put(
        "load_profile",
        {
            "day": "2026-10-21",
            "estimator": LOAD_PROFILE_VERSION,
            "values": {str(i): 1.0 for i in range(96)},
        },
    )
    store.put(
        "pv_scale",
        {
            "fetched": (now - timedelta(days=age)).isoformat(),
            "kw": 4.0,
            "irradiance_alignment_version": 2,
        },
    )
    store.put(
        "solar_forecast",
        {
            "fetched": now.isoformat(),
            "data": {"time": ["2026-10-21T09:00"], "global_tilted_irradiance": [100]},
        },
    )
    solar_config = tmp_path / "solar.yaml"
    solar_config.write_text("latitude: 50\nlongitude: 14\n")
    settings = Settings(solar_config_path=str(solar_config))

    class Overcast:
        async def power_history(self, day):
            return []

    provider = Providers(settings, store)
    call = provider.forecast(
        [now], Overcast(), Telemetry(now.isoformat(), 50, 17.2, 1, 0, 1, 0), now
    )
    if usable:
        load, solar = await call
        assert solar == pytest.approx([0.32])
        assert (
            store.get("pv_scale")["fetched"] == (now - timedelta(days=age)).isoformat()
        )
        assert store.get("pv_scale")["checked"] == now.isoformat()
    else:
        with pytest.raises(ValueError, match="calibrat"):
            await call


def test_intraday_ratio_follows_measured_solar_and_ignores_thin_evidence():
    from src.manager.providers import intraday_solar_ratio

    now = datetime(2026, 10, 21, 12, 5, tzinfo=UTC)
    top = now.replace(minute=0, second=0, microsecond=0)
    solar = {(top - timedelta(hours=h - 1)).isoformat(): 1.0 for h in (1, 2)}
    rows = [
        {"timestamp": (top - timedelta(hours=h, minutes=-m)).isoformat(), "solar_kw": 1.5}
        for h in (1, 2)
        for m in (0, 15, 30, 45)
    ]
    assert intraday_solar_ratio(rows, solar, now) == pytest.approx(1.5)
    assert intraday_solar_ratio(rows[:2], solar, now) is None
    assert intraday_solar_ratio([], solar, now) is None


@pytest.mark.asyncio
async def test_dark_yesterday_calibrates_from_earlier_sunny_day(tmp_path):
    now = datetime(2026, 12, 9, 8, tzinfo=UTC)
    store = SQLiteStore(tmp_path / "state.db")
    store.put(
        "load_profile",
        {
            "day": "2026-12-09",
            "estimator": LOAD_PROFILE_VERSION,
            "values": {str(i): 1.0 for i in range(96)},
        },
    )
    store.put(
        "solar_forecast",
        {
            "fetched": now.isoformat(),
            "data": {
                "time": ["2026-12-05T11:00", "2026-12-09T09:00"],
                "global_tilted_irradiance": [300, 100],
            },
        },
    )
    solar_config = tmp_path / "solar.yaml"
    solar_config.write_text("latitude: 50\nlongitude: 14\n")
    settings = Settings(solar_config_path=str(solar_config))
    requested = []

    class DarkWeek:
        async def power_history(self, day):
            requested.append(str(day))
            if str(day) != "2026-12-05":
                return []
            # 10:00-11:00 UTC samples align with the 11:00 irradiance value.
            return [
                {"time": f"2026-12-05T11:{m:02d}:00", "ppv": 1200}
                for m in range(0, 60, 5)
            ]

    provider = Providers(settings, store)
    telemetry = Telemetry(now.isoformat(), 50, 17.2, 1, 0, 1, 0)
    _, solar = await provider.forecast([now], DarkWeek(), telemetry, now)
    assert store.get("pv_scale")["kw"] == pytest.approx(4.0)
    assert requested == [f"2026-12-0{d}" for d in (8, 7, 6, 5)]
    assert solar == pytest.approx([0.32])


@pytest.mark.asyncio
async def test_failed_calibration_is_not_retried_every_cycle(tmp_path):
    now = datetime(2026, 12, 9, 8, tzinfo=UTC)
    store = SQLiteStore(tmp_path / "state.db")
    store.put(
        "load_profile",
        {
            "day": "2026-12-09",
            "estimator": LOAD_PROFILE_VERSION,
            "values": {str(i): 1.0 for i in range(96)},
        },
    )
    store.put(
        "solar_forecast",
        {
            "fetched": now.isoformat(),
            "data": {"time": ["2026-12-09T09:00"], "global_tilted_irradiance": [100]},
        },
    )
    solar_config = tmp_path / "solar.yaml"
    solar_config.write_text("latitude: 50\nlongitude: 14\n")
    calls = []

    class Dark:
        async def power_history(self, day):
            calls.append(day)
            return []

    provider = Providers(Settings(solar_config_path=str(solar_config)), store)
    telemetry = Telemetry(now.isoformat(), 50, 17.2, 1, 0, 1, 0)
    for minutes in (0, 5):
        later = now + timedelta(minutes=minutes)
        with pytest.raises(ValueError, match="calibrat"):
            await provider.forecast([later], Dark(), telemetry, later)
    assert len(calls) == 7
