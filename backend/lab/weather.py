"""The weather the planner would have been told: Open-Meteo's day-ahead forecasts, fetched once
and kept in a file, so the bench runs offline and every run sees the same forecasts.

    python -m lab.weather --from 2026-08-01 --to 2026-11-21     (needs the network, once)
"""

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from app.config import settings
from app.weather.open_meteo import (
    DAY_AHEAD_SUFFIX,
    HourlyWeather,
    OpenMeteoClient,
    WeatherError,
)

REPO = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = REPO / "lab" / "data" / "day_ahead.json"
FIELDS = (
    "temperature_c",
    "cloud_cover_percent",
    "shortwave_radiation_wm2",
    "direct_radiation_wm2",
    "diffuse_radiation_wm2",
)


def fetch(lat: float, lon: float, start: date, end: date) -> list[HourlyWeather]:
    client = OpenMeteoClient()
    return client._in_range(
        client._get(
            settings.open_meteo_previous_runs_url, lat, lon, start, end, DAY_AHEAD_SUFFIX
        ),
        start,
        end,
    )


def save(path: Path, lat: float, lon: float, rows: list[HourlyWeather]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "latitude": lat,
                "longitude": lon,
                "hours": [
                    {"start": r.start.isoformat(), **{f: getattr(r, f) for f in FIELDS}}
                    for r in rows
                ],
            }
        )
    )


class LabWeather:
    """Stands in for OpenMeteoClient: every forecast is the day-ahead one from the file."""

    def __init__(self, path: Path = DEFAULT_CACHE) -> None:
        if not path.exists():
            raise SystemExit(f"No weather file at {path}: run `python -m lab.weather` first")
        data = json.loads(path.read_text())
        self.rows = [
            HourlyWeather(start=datetime.fromisoformat(h["start"]), **{f: h[f] for f in FIELDS})
            for h in data["hours"]
        ]

    def _between(self, start: date, end: date) -> list[HourlyWeather]:
        rows = [r for r in self.rows if start <= r.start.date() <= end]
        if not rows:
            raise WeatherError(f"The lab has no weather for {start} to {end}")
        return rows

    def forecast(self, lat: float, lon: float, start: date, end: date) -> list[HourlyWeather]:
        return self._between(start, end)

    def day_ahead(self, lat: float, lon: float, start: date, end: date) -> list[HourlyWeather]:
        return self._between(start, end)

    def hourly(self, lat: float, lon: float, start: date, end: date) -> list[HourlyWeather]:
        raise WeatherError("The lab doesn't fetch weather history: it's in the snapshot")


def main() -> None:
    import sqlite3

    from lab.snapshot import DEFAULT_OUT

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--from", dest="start", type=date.fromisoformat)
    parser.add_argument("--to", dest="end", type=date.fromisoformat)
    parser.add_argument("--out", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    lat, lon = db.execute("SELECT latitude, longitude FROM systems").fetchone()
    first, last = db.execute("SELECT min(start), max(start) FROM usage_records").fetchone()
    db.close()
    start = args.start or date.fromisoformat(first[:10])
    end = args.end or date.fromisoformat(last[:10]) + timedelta(days=2)
    rows = fetch(lat, lon, start, end)
    save(args.out, lat, lon, rows)
    print(f"Saved {len(rows)} hours of day-ahead forecasts, {start} to {end}, to {args.out}")


if __name__ == "__main__":
    main()
