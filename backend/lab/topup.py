"""A winter afternoon top-up before the evening peak, tried on past days.

    python -m lab.topup --from 2026-10-01 --to 2026-12-05 [--wear 50] [--margin 5]

On Flux the peak (16:00-19:00) costs 35.99p and the day rate before it 25.75p. On a dull winter
day the night's charge can run out before the peak ends. Two ways to keep charge for it:

- **top-up:** a forced charge from the grid in the afternoon window to a level L, bought at the
  day rate. Each kWh delivered at the peak costs the day rate over the round trip, plus wear.
- **hold:** in the afternoon window the battery doesn't discharge, so the house runs on the grid
  at the day rate and the battery keeps what it has for the peak. No round-trip loss and no
  extra wear, but it can only save as much as the house uses in the window.

Each day is run from the decision time (`--decide-at`, local hour) with the battery's real
level then:

- **planner:** using that day's day-ahead forecast (made at 18:00 the evening before, as on the
  bench), on the planner's expected, dull and bright days weighted as the planner weights them,
  it picks nothing, a hold, or a top-up level, only if it beats doing nothing by `--margin`
  pence on average. It is then costed on what really happened.
- **hindsight:** the best option on the day's real load and solar: the most it could earn.

Costs are money from the decision time to the next night's window: imports less exports, wear
on everything stored, and what's left in the battery at the end valued at the cheap night rate
(so a top-up isn't flattered by charge that is only carried into tomorrow).

What a Fox force charge does once it reaches its level (fdSoc) is assumed here to be holding
there with the house on the grid, the same unknown as the forced discharge's floor.
"""

import argparse
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api import plan as plan_api
from app.importers.base import INTERVAL
from app.models import System
from app.planner import optimiser
from app.planner.optimiser import SCENARIO_WEIGHTS, peak_slots, scenarios
from app.planner.simulator import BatterySpec, CyclePrices, cycle_for
from lab.bench import HindsightReplayer, known_at, plan_as_of
from lab.snapshot import DEFAULT_OUT, check
from lab.weather import DEFAULT_CACHE, LabWeather

NONE, HOLD, TOP_UP = 0, 1, 2
TOP_UP_PERCENT = list(range(30, 101, 5))


@dataclass(frozen=True)
class Option:
    kind: int
    percent: float | None = None  # a top-up's level

    @property
    def label(self) -> str:
        return {NONE: "nothing", HOLD: "hold"}.get(self.kind) or f"top-up to {self.percent:g}%"


def options(max_percent: float | None) -> list[Option]:
    """Nothing, a hold, and every top-up level the owner's grid charge maximum allows."""
    top = max_percent if max_percent is not None else 100
    return [Option(NONE), Option(HOLD)] + [Option(TOP_UP, p) for p in TOP_UP_PERCENT if p <= top]


@dataclass(frozen=True)
class Afternoon:
    """Results per option (rows) and half hour from the decision (columns), in kWh."""

    stored_kwh: np.ndarray  # (n, T + 1)
    import_kwh: np.ndarray
    export_kwh: np.ndarray
    grid_charge_kwh: np.ndarray  # the top-up's own import, per option


def simulate_afternoon(
    battery: BatterySpec,
    start_kwh: float,
    load: np.ndarray,
    solar: np.ndarray,
    window: np.ndarray,
    opts: list[Option],
) -> Afternoon:
    """Self-use from `start_kwh`, except in the `window` half hours: a hold keeps the battery at
    least at its level when the window opens, and a top-up charges it from the grid towards its
    level and keeps it at least there. Solar surplus still goes into the battery in the window."""
    n, steps = len(opts), len(load)
    kind = np.array([o.kind for o in opts])
    target = np.array(
        [battery.kwh(o.percent) if o.kind == TOP_UP else -np.inf for o in opts], dtype=float
    )
    stored = np.empty((n, steps + 1))
    stored[:, 0] = start_kwh
    imports = np.zeros((n, steps))
    exports = np.zeros((n, steps))
    grid_charge = np.zeros(n)
    charge_cap = battery.max_charge_kw * INTERVAL.total_seconds() / 3600
    discharge_cap = battery.max_discharge_kw * INTERVAL.total_seconds() / 3600
    floor = np.full(n, -np.inf)
    opened = False
    for t in range(steps):
        level = stored[:, t]
        if window[t] and not opened:
            floor = np.where(kind == HOLD, level, target)
            opened = True
        lowest = np.maximum(floor if window[t] else -np.inf, battery.reserve_kwh)
        net = solar[t] - load[t]
        if net >= 0:
            room = (battery.capacity_kwh - level) / battery.charge_efficiency
            into = np.clip(np.minimum(net, np.minimum(charge_cap, room)), 0, None)
            after = level + into * battery.charge_efficiency
            exports[:, t] = net - into
        else:
            into = np.zeros(n)
            available = np.clip((level - lowest) * battery.discharge_efficiency, 0, None)
            out = np.minimum(-net, np.minimum(discharge_cap, available))
            after = level - out / battery.discharge_efficiency
            imports[:, t] = -net - out
        if window[t]:
            need = np.clip(target - after, 0, None) / battery.charge_efficiency
            grid = np.where(kind == TOP_UP, np.minimum(need, charge_cap - into), 0.0)
            grid = np.clip(grid, 0, None)
            after = after + grid * battery.charge_efficiency
            imports[:, t] += grid
            grid_charge += grid
        stored[:, t + 1] = after
    return Afternoon(stored, imports, exports, grid_charge)


def money(
    sim: Afternoon,
    battery: BatterySpec,
    import_rates: np.ndarray,
    export_rates: np.ndarray,
    cheap_rate: float,
) -> np.ndarray:
    """Pence per option: imports less exports, wear on what was stored, and the change in what
    the battery holds at the end valued at what putting it back at the cheap rate costs."""
    stored_in = np.clip(np.diff(sim.stored_kwh, axis=1), 0, None).sum(axis=1)
    left = battery.grid_kwh_to_store(sim.stored_kwh[:, -1] - sim.stored_kwh[:, 0]) * cheap_rate
    return (
        sim.import_kwh @ import_rates
        - sim.export_kwh @ export_rates
        + stored_in * battery.wear_pence_per_kwh
        - left
    )


@dataclass
class DayResult:
    day: date
    soc_at_decision: float
    choice: Option
    expected_gain: float  # pence, weighted over the planner's three days
    gain: float  # pence, on what really happened, against doing nothing
    best: Option
    best_gain: float  # with hindsight
    hold_gain: float  # a hold every day, on what really happened
    peak_kwh_nothing: float
    peak_kwh_chosen: float
    grid_charge_kwh: float


def _cut(cycle, zone: ZoneInfo, decide_hour: int, window_hours: float, peak: np.ndarray):
    """The decision's index in the day's half hours, and the window before the peak, or None
    if the day has no peak after the decision."""
    starts = cycle.day_starts()
    if not peak.any():
        return None
    first_peak = int(np.flatnonzero(peak)[0])
    k = next(
        (i for i, s in enumerate(starts) if s.astimezone(zone).hour >= decide_hour), None
    )
    if k is None or k == 0 or k >= first_peak:
        return None
    window = np.zeros(len(starts), dtype=bool)
    window[max(k, first_peak - int(window_hours * 2)) : first_peak] = True
    return k, window


def run(
    db_path,
    weather_path,
    start: date,
    end: date,
    wear: float | None,
    margin: float,
    decide_hour: int = 12,
    window_hours: float = 3.0,
    hour: int = 18,
) -> list[DayResult]:
    check(db_path)
    make = sessionmaker(bind=create_engine(f"sqlite:///{db_path}"), autoflush=False)
    weather = LabWeather(weather_path)
    original = optimiser.plan
    results: list[DayResult] = []
    skipped: list[tuple[date, str]] = []
    with make() as judge_db, make() as db:
        system = judge_db.scalars(select(System)).first()
        zone = ZoneInfo(system.timezone)
        replayer = HindsightReplayer(judge_db, system)
        records = replayer._records(0)
        b = replayer.battery
        if wear is not None:
            b = replace(b, wear_pence_per_kwh=wear / b.capacity_kwh)
        opts = options(system.battery.max_grid_charge_percent)

        def forecast_for(db, system, weather, day):
            seen = {}

            def capture(system, forecast, start_soc, rate=None, drain=None):
                seen["forecast"] = forecast
                return original(system, forecast, start_soc, rate, drain)

            with mock.patch.object(plan_api.optimiser, "plan", capture):
                plan_api.make_plan(db, system, weather, day)
            return seen["forecast"]

        day = start
        while day <= end:
            cycle = cycle_for(day, replayer.book, system.timezone)
            night, daytime = cycle.night_starts(), cycle.day_starts()
            prices = CyclePrices.of(replayer.book, night, daytime)
            peak = peak_slots(prices)
            cut = _cut(cycle, zone, decide_hour, window_hours, peak)
            reason = (
                "no peak after the decision"
                if cut is None
                else "readings missing"
                if any(s not in records for s in daytime)
                else "no battery level at the decision"
                if records[daytime[cut[0] - 1]].battery_soc_percent is None
                else None
            )
            if reason:
                skipped.append((day, reason))
                day += timedelta(days=1)
                continue
            k, window = cut
            try:
                forecast = plan_as_of(db, forecast_for, weather, day, known_at(system, day, hour))
            except Exception as exc:  # a day that can't be planned is reported and skipped
                skipped.append((day, f"not planned: {exc}"))
                day += timedelta(days=1)
                continue
            by_start = {i.start: i for i in forecast.intervals}
            if any(s not in by_start for s in night + daytime):
                skipped.append((day, "forecast doesn't cover the day"))
                day += timedelta(days=1)
                continue

            soc = float(records[daytime[k - 1]].battery_soc_percent)
            start_kwh = float(b.kwh(soc))
            rest = slice(k, None)
            imp, exp = prices.day_import[rest], prices.day_export[rest]
            win, in_peak = window[rest], peak[rest]

            def cost(load, solar):
                sim = simulate_afternoon(b, start_kwh, load[rest], solar[rest], win, opts)
                return money(sim, b, imp, exp, prices.charge), sim

            # The planner's choice, from the evening before's forecast.
            runs = scenarios(
                forecast, [by_start[s] for s in night], [by_start[s] for s in daytime]
            )
            expected = sum(
                SCENARIO_WEIGHTS[name] * cost(s.day_load, s.day_solar)[0]
                for name, s in runs.items()
            )
            gains = expected[0] - expected
            i = int(np.argmax(gains))
            chosen = i if gains[i] > margin else 0

            # What really happened.
            real_load = np.array([records[s].load_kwh for s in daytime], dtype=float)
            real_solar = np.array([records[s].solar_kwh for s in daytime], dtype=float)
            real, sim = cost(real_load, real_solar)
            best = int(np.argmin(real))
            peak_kwh = sim.import_kwh[:, in_peak].sum(axis=1)
            results.append(
                DayResult(
                    day,
                    round(soc, 1),
                    opts[chosen],
                    float(gains[chosen]),
                    float(real[0] - real[chosen]),
                    opts[best],
                    float(real[0] - real[best]),
                    float(real[0] - real[1]),
                    float(peak_kwh[0]),
                    float(peak_kwh[chosen]),
                    float(sim.grid_charge_kwh[chosen]),
                )
            )
            day += timedelta(days=1)
    for d, why in skipped:
        print(f"{d}: skipped, {why}")
    return results


def report(results: list[DayResult], wear, margin, decide_hour, window_hours) -> str:
    if not results:
        return "No days could be run."
    used = [r for r in results if r.choice.kind != NONE]
    gain = sum(r.gain for r in results)
    ceiling = sum(r.best_gain for r in results)
    lines = [
        f"{len(results)} days; decide at {decide_hour}:00 with the battery's real level, window "
        f"{window_hours:g} h before the peak; wear {wear if wear is not None else 0:g}p a cycle; "
        f"act only if it beats doing nothing by {margin:g}p on average.",
        f"Planner acted on {len(used)} days "
        f"({sum(r.choice.kind == HOLD for r in used)} holds, "
        f"{sum(r.choice.kind == TOP_UP for r in used)} top-ups): {gain:+.0f}p "
        f"(£{gain / 100:+.2f}) on what really happened.",
        f"With hindsight (best option every day): {ceiling:+.0f}p"
        + (f"; the planner got {gain / ceiling:.0%} of that." if ceiling > 0.5 else "."),
        f"A hold every day, regardless: {sum(r.hold_gain for r in results):+.0f}p.",
        f"Peak import: doing nothing {sum(r.peak_kwh_nothing for r in results):.1f} kWh, "
        f"planner {sum(r.peak_kwh_chosen for r in results):.1f} kWh; topped up "
        f"{sum(r.grid_charge_kwh for r in results):.1f} kWh from the grid.",
        "",
        f"{'month':<8} {'days':>4} {'holds':>5} {'top-ups':>7} {'gain':>7} {'hindsight':>9} "
        f"{'hold always':>11} {'worst day':>9}",
    ]
    by_month: dict[str, list[DayResult]] = {}
    for r in results:
        by_month.setdefault(r.day.strftime("%Y-%m"), []).append(r)
    for month, rs in by_month.items():
        lines.append(
            f"{month:<8} {len(rs):>4} {sum(r.choice.kind == HOLD for r in rs):>5} "
            f"{sum(r.choice.kind == TOP_UP for r in rs):>7} {sum(r.gain for r in rs):>6.0f}p "
            f"{sum(r.best_gain for r in rs):>8.0f}p {sum(r.hold_gain for r in rs):>10.0f}p "
            f"{min(r.gain for r in rs):>8.0f}p"
        )
    lines += ["", "Hindsight's best option, by kind: " + ", ".join(
        f"{k} {n}" for k, n in (
            ("nothing", sum(r.best.kind == NONE for r in results)),
            ("hold", sum(r.best.kind == HOLD for r in results)),
            ("top-up", sum(r.best.kind == TOP_UP for r in results)),
        )
    )]
    lines += ["", "Best days for the planner:"]
    for r in sorted(results, key=lambda r: -r.gain)[:5]:
        lines.append(
            f"  {r.day}: {r.soc_at_decision:.0f}% at {decide_hour}:00, {r.choice.label}: "
            f"{r.gain:+.0f}p (expected {r.expected_gain:+.0f}p; hindsight {r.best.label} "
            f"{r.best_gain:+.0f}p)"
        )
    lines += ["", "Worst days for the planner:"]
    for r in sorted(results, key=lambda r: r.gain)[:5]:
        lines.append(
            f"  {r.day}: {r.soc_at_decision:.0f}% at {decide_hour}:00, {r.choice.label}: "
            f"{r.gain:+.0f}p (expected {r.expected_gain:+.0f}p; hindsight {r.best.label} "
            f"{r.best_gain:+.0f}p)"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=DEFAULT_OUT)
    parser.add_argument("--weather", default=DEFAULT_CACHE)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument("--wear", type=float, default=50.0, help="pence per full cycle")
    parser.add_argument("--margin", type=float, default=5.0, help="pence, expected gain needed")
    parser.add_argument("--decide-at", type=int, default=12, help="local hour of the decision")
    parser.add_argument("--window", type=float, default=3.0, help="hours before the peak")
    args = parser.parse_args()
    results = run(
        args.db, args.weather, args.start, args.end, args.wear, args.margin,
        args.decide_at, args.window,
    )
    print(report(results, args.wear, args.margin, args.decide_at, args.window))


if __name__ == "__main__":
    main()
