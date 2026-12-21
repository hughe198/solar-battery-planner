"""The backtest bench: replan past nights as they would have been planned, and score each plan
against what really happened.

    python -m lab.bench --from 2026-09-22 --to 2026-11-19 --variant current --variant no-peak-rule

For each night the snapshot is cut back to what was known the evening before (readings and
weather history up to `--known-at`, 18:00 by default), the planner is run with that evening's
day-ahead weather forecast, and the charge it chooses is judged on the day's metered load and
solar exactly as the morning verdict is (`Replayer.judge`). Nothing is saved to the snapshot.
"""

import argparse
import csv
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.plan import make_plan
from app.models import System, UsageRecord, WeatherRecord
from app.planner.replay import Replayer, _utc
from lab.snapshot import DEFAULT_OUT, check
from lab.weather import DEFAULT_CACHE, LabWeather

REPO = Path(__file__).resolve().parents[2]
RESULTS = REPO / "lab" / "data" / "results"


# --- Variants: each changes the planner for the length of a run ------------------------------

Planner = Callable[[Session, System, LabWeather, date], float | None]


def _planned(db: Session, system: System, weather: LabWeather, day: date) -> float | None:
    return make_plan(db, system, weather, day).recommendations[0].target_soc_percent


@contextmanager
def _unchanged() -> Iterator[Planner]:
    yield _planned


@contextmanager
def _no_peak_rule() -> Iterator[Planner]:
    with mock.patch("app.planner.optimiser.peak_floor", lambda sim, peak: 0):
        yield _planned


@contextmanager
def _darkest_day() -> Iterator[Planner]:
    """The dull day from the darkest recent day (the rule before 13 November 2026)."""
    with mock.patch(
        "app.forecasting.service.HistoryForecaster._solar_shortfall", lambda *a: None
    ):
        yield _planned


@contextmanager
def _always(percent: float) -> Iterator[Planner]:
    yield lambda *a: percent


VARIANTS: dict[str, Callable[[], "contextmanager[Planner]"]] = {
    "current": _unchanged,
    "no-peak-rule": _no_peak_rule,
    "darkest-day": _darkest_day,
    "always-100": lambda: _always(100.0),
    "always-95": lambda: _always(95.0),
}


# --- The bench --------------------------------------------------------------------------------


class HindsightReplayer(Replayer):
    """Judges any past day, not only the last few: all the readings, loaded once."""

    def _records(self, days: int) -> dict[datetime, UsageRecord]:
        if not hasattr(self, "_all"):
            rows = self.db.scalars(
                select(UsageRecord).where(UsageRecord.system_id == self.system.id)
            )
            self._all = {_utc(r.start): r for r in rows}
        return self._all


@dataclass
class Night:
    variant: str
    day: date
    planned_percent: float | None
    before_percent: float | None = None
    enough_percent: float | None = None
    lost_pence: float | None = None
    peak_import_kwh: float | None = None
    verdict: str | None = None
    note: str = ""


def known_at(system: System, day: date, hour: int) -> datetime:
    """When the plan for `day`'s charge is made: `hour` o'clock local the evening before, as
    naive UTC like the stored readings."""
    local = datetime.combine(day - timedelta(days=1), time(hour), ZoneInfo(system.timezone))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def plan_as_of(
    db: Session, planner: Planner, weather: LabWeather, day: date, cutoff: datetime
) -> float | None:
    """The planner's charge for `day`, knowing only what was known at `cutoff`. The later
    readings are deleted inside a transaction that's always rolled back."""
    system = db.scalars(select(System)).first()
    try:
        for table in (UsageRecord, WeatherRecord):
            db.execute(
                delete(table).where(table.system_id == system.id, table.start >= cutoff)
            )
        return planner(db, system, weather, day)
    finally:
        db.rollback()


def run(
    db_path: Path,
    weather_path: Path,
    start: date,
    end: date,
    variants: list[str],
    hour: int = 18,
) -> list[Night]:
    check(db_path)
    engine = create_engine(f"sqlite:///{db_path}")
    make = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    weather = LabWeather(weather_path)
    nights: list[Night] = []
    with make() as judge_db:
        system = judge_db.scalars(select(System)).first()
        judge = HindsightReplayer(judge_db, system).judge
        for name in variants:
            with VARIANTS[name]() as planner, make() as db:
                day = start
                while day <= end:
                    cutoff = known_at(system, day, hour)
                    try:
                        planned = plan_as_of(db, planner, weather, day, cutoff)
                    except Exception as exc:  # a night that can't be planned is reported
                        nights.append(Night(name, day, None, note=f"not planned: {exc}"))
                        day += timedelta(days=1)
                        continue
                    v = judge(day, planned)
                    if v is None:
                        nights.append(Night(name, day, planned, note="not metered"))
                    else:
                        nights.append(
                            Night(
                                name,
                                day,
                                round(planned, 1) if planned is not None else None,
                                v.before_percent,
                                v.enough_percent,
                                v.lost_pence,
                                v.peak_import_kwh,
                                v.verdict,
                            )
                        )
                    day += timedelta(days=1)
    return nights


def summarise(nights: list[Night]) -> str:
    lines = [
        f"{'variant':<14} {'nights':>6} {'lost':>8} {'peak kWh':>9} {'peak nights':>11} "
        f"{'avg charge':>10} {'about right':>11} {'too little':>10} {'more':>5}"
    ]
    for name in dict.fromkeys(n.variant for n in nights):
        judged = [n for n in nights if n.variant == name and n.verdict]
        if not judged:
            lines.append(f"{name:<14} no nights judged")
            continue
        planned = [n.planned_percent for n in judged if n.planned_percent is not None]
        count = {v: sum(n.verdict == v for n in judged) for v in
                 ("about right", "too little", "more than needed")}
        lines.append(
            f"{name:<14} {len(judged):>6} {sum(n.lost_pence for n in judged):>7.0f}p "
            f"{sum(n.peak_import_kwh for n in judged):>9.1f} "
            f"{sum(n.peak_import_kwh > 0.05 for n in judged):>11} "
            f"{sum(planned) / len(planned) if planned else 0:>9.0f}% "
            f"{count['about right']:>11} {count['too little']:>10} "
            f"{count['more than needed']:>5}"
        )
    skipped = [n for n in nights if not n.verdict]
    if skipped:
        lines.append(f"\n{len(skipped)} night(s) not judged, e.g. {skipped[0].day}: "
                     f"{skipped[0].note}")
    return "\n".join(lines)


def save(nights: list[Night], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(nights[0])))
        writer.writeheader()
        writer.writerows(asdict(n) for n in nights)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--weather", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument(
        "--variant", action="append", choices=sorted(VARIANTS), help="repeat to compare"
    )
    parser.add_argument("--known-at", type=int, default=18, help="local hour plans are made")
    parser.add_argument("--out", type=Path, help="CSV of every night (default: lab/data/results)")
    args = parser.parse_args()
    variants = args.variant or ["current"]
    nights = run(args.db, args.weather, args.start, args.end, variants, args.known_at)
    print(summarise(nights))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = args.out or RESULTS / f"{stamp}-{'-'.join(variants)}.csv"
    save(nights, out)
    print(f"\nEvery night: {out}")


if __name__ == "__main__":
    main()
