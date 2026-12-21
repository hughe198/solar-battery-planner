"""A first forced-discharge planner, tried on past nights.

    python -m lab.discharge_bench --from 2026-08-02 --to 2026-11-18 [--wear 50] [--margin 5]

Each evening (as on the bench: only what was known at 18:00, that evening's day-ahead forecast)
the real planner chooses its charge. This planner then also considers a forced discharge at
the evening peak: every charge it could make, with every level the discharge could stop at,
on the planner's own expected, dull and bright days, weighted as the planner weights them, in
money (imports less exports, battery wear, and what's left in the battery valued at the cheap
rate). It discharges only when that beats the planner's own charge by `--margin` pence on
average, and never if it would buy more at the peak on the dull day.

Every night is then costed on what really happened: the planner's charge alone, the charge and
discharge chosen here, and the best of all with hindsight (the ceiling from lab.discharge).
"""

import argparse
from dataclasses import dataclass, replace
from datetime import date, timedelta
from unittest import mock

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api import plan as plan_api
from app.importers.base import INTERVAL
from app.models import System
from app.planner import optimiser
from app.planner.optimiser import SCENARIO_WEIGHTS, candidate_targets, peak_slots, scenarios
from app.planner.charging import ChargeRate, grid_charge_limit_kwh, reachable_kwh
from app.planner.simulator import BatterySpec, CyclePrices, costs, cycle_for
from app.tariffs import TariffSchedule
from lab.bench import HindsightReplayer, known_at, plan_as_of
from lab.discharge import FLOORS_PERCENT, simulate_with_discharge
from lab.snapshot import DEFAULT_OUT, check
from lab.weather import DEFAULT_CACHE, LabWeather


def money(sim, battery: BatterySpec, prices: CyclePrices, start_kwh: float) -> np.ndarray:
    c = costs(sim, battery, prices, start_kwh)
    return c.import_cost - c.export_revenue - c.stored_value + c.wear


@dataclass
class Choice:
    charge_percent: float  # the planner's own
    with_discharge_percent: float
    floor_percent: float | None  # None: no forced discharge
    expected_gain: float  # pence, weighted over the planner's three days


def choose(
    system, forecast, start_soc, rate, drain, chosen_percent, wear, margin, at_floor=True
) -> Choice:
    battery = BatterySpec.of(system.battery)
    if drain is not None:
        battery = battery.with_drain(drain.efficiency)
    if wear is not None:
        battery = replace(battery, wear_pence_per_kwh=wear / battery.capacity_kwh)
    rate = rate or ChargeRate.rated(battery)
    schedule = TariffSchedule.from_system(system)
    cycle = cycle_for(forecast.day, schedule, system.timezone)
    by_start = {i.start: i for i in forecast.intervals}
    night = [by_start[s] for s in cycle.night_starts() if s in by_start]
    day = [by_start[s] for s in cycle.day_starts() if s in by_start]
    prices = CyclePrices.of(schedule, [i.start for i in night], [i.start for i in day])
    peak = peak_slots(prices)
    start_kwh = float(np.clip(battery.kwh(start_soc), 0, battery.capacity_kwh))
    max_kwh = grid_charge_limit_kwh(
        battery,
        getattr(system.battery, "max_grid_charge_percent", None),
        start_kwh,
        reachable_kwh(rate, battery, start_kwh, cycle.window),
    )
    targets = candidate_targets(battery, start_kwh, max_kwh)
    base = int(np.argmin(np.abs(battery.percent(targets) - max(chosen_percent, 0))))
    runs = scenarios(forecast, night, day)

    def score(floor):
        total = np.zeros(len(targets))
        dull_peak = None
        for name, s in runs.items():
            sim = simulate_with_discharge(
                battery, start_kwh, targets, s.night_load, s.night_solar, s.day_load,
                s.day_solar, peak, None if floor is None else float(battery.kwh(floor)),
                at_floor,
            )
            total += SCENARIO_WEIGHTS[name] * money(sim, battery, prices, start_kwh)
            if name == "dull":
                dull_peak = sim.day_import_kwh[:, peak].sum(axis=1)
        return total, dull_peak

    plain, plain_peak = score(None)
    best = Choice(chosen_percent, chosen_percent, None, 0.0)
    if not peak.any():
        return best
    for floor in FLOORS_PERCENT[1:]:
        total, dull_peak = score(floor)
        ok = dull_peak <= plain_peak[base] + 0.05
        if not ok.any():
            continue
        i = int(np.flatnonzero(ok)[np.argmin(total[ok])])
        gain = float(plain[base] - total[i])
        if gain > margin and gain > best.expected_gain:
            best = Choice(
                chosen_percent, round(float(battery.percent(targets[i])), 1), floor, gain
            )
    return best


@dataclass
class NightResult:
    day: date
    choice: Choice
    planner_cost: float
    discharge_cost: float
    hindsight_charge_cost: float
    hindsight_best_cost: float
    planner_peak_kwh: float
    discharge_peak_kwh: float


def run(
    db_path, weather_path, start, end, wear, margin, at_floor=True, hour=18
) -> list[NightResult]:
    check(db_path)
    make = sessionmaker(bind=create_engine(f"sqlite:///{db_path}"), autoflush=False)
    weather = LabWeather(weather_path)
    results = []
    original = optimiser.plan
    with make() as judge_db, make() as db:
        system = judge_db.scalars(select(System)).first()
        replayer = HindsightReplayer(judge_db, system)
        records = replayer._records(0)
        b = replayer.battery
        if wear is not None:
            b = replace(b, wear_pence_per_kwh=wear / b.capacity_kwh)

        def planner(db, system, weather, day):
            seen = {}

            def capture(system, forecast, start_soc, rate=None, drain=None):
                plan = original(system, forecast, start_soc, rate, drain)
                seen["choice"] = choose(
                    system, forecast, start_soc, rate, drain,
                    plan.recommendations[0].target_soc_percent, wear, margin, at_floor,
                )
                return plan

            with mock.patch.object(plan_api.optimiser, "plan", capture):
                plan_api.make_plan(db, system, weather, day)
            return seen["choice"]

        day = start
        while day <= end:
            cycle = cycle_for(day, replayer.book, system.timezone)
            night, daytime = cycle.night_starts(), cycle.day_starts()
            before = records.get(cycle.night_start - INTERVAL)
            if (
                not daytime
                or any(s not in records for s in night + daytime)
                or before is None
                or before.battery_soc_percent is None
            ):
                day += timedelta(days=1)
                continue
            try:
                c = plan_as_of(db, planner, weather, day, known_at(system, day, hour))
            except Exception as exc:
                print(f"{day}: not planned ({exc})")
                day += timedelta(days=1)
                continue

            start_kwh = float(b.kwh(before.battery_soc_percent))
            reach = replayer._reachable(b, start_kwh, cycle.window)
            targets = candidate_targets(b, start_kwh, reach)
            prices = CyclePrices.of(replayer.book, night, daytime)
            peak = peak_slots(prices)

            def series(starts, field):
                return np.array([getattr(records[s], field) for s in starts], dtype=float)

            args = (
                series(night, "load_kwh"), series(night, "solar_kwh"),
                series(daytime, "load_kwh"), series(daytime, "solar_kwh"),
            )

            def row(percent):
                kwh = min(max(float(b.kwh(percent)), start_kwh), float(targets[-1]))
                return int(np.argmin(np.abs(targets - kwh)))

            def on_day(floor):
                sim = simulate_with_discharge(
                    b, start_kwh, targets, *args, peak,
                    None if floor is None else float(b.kwh(floor)), at_floor,
                )
                return money(sim, b, prices, start_kwh), sim.day_import_kwh[:, peak].sum(axis=1)

            plain, plain_peak = on_day(None)
            mine, mine_peak = on_day(c.floor_percent)
            every = [plain] + [on_day(f)[0] for f in FLOORS_PERCENT[1:] if peak.any()]
            p, d = row(c.charge_percent), row(c.with_discharge_percent)
            results.append(
                NightResult(
                    day, c, float(plain[p]), float(mine[d]), float(plain.min()),
                    float(min(m.min() for m in every)), float(plain_peak[p]), float(mine_peak[d]),
                )
            )
            day += timedelta(days=1)
    return results


def report(results: list[NightResult], wear, margin) -> str:
    used = [r for r in results if r.choice.floor_percent is not None]
    gain = sum(r.planner_cost - r.discharge_cost for r in results)
    ceiling = sum(r.planner_cost - r.hindsight_best_cost for r in results)
    lines = [
        f"{len(results)} nights; wear {wear if wear is not None else 0:g}p a cycle; "
        f"discharge only if it beats the charge alone by {margin:g}p on average.",
        f"Discharged on {len(used)} nights. Real result against the planner's charge alone: "
        f"{gain:+.0f}p (£{gain / 100:+.2f}).",
        f"With hindsight (best charge and discharge every night) it could have been "
        f"{ceiling:+.0f}p: this planner got {gain / ceiling:.0%} of that." if ceiling else "",
        f"That ceiling is the planner's charge missing the best charge "
        f"({sum(r.planner_cost - r.hindsight_charge_cost for r in results):+.0f}p) plus forced "
        f"discharge on top of the best charge "
        f"({sum(r.hindsight_charge_cost - r.hindsight_best_cost for r in results):+.0f}p, "
        f"lab.discharge's figure).",
        f"Peak import: planner alone {sum(r.planner_peak_kwh for r in results):.1f} kWh, "
        f"with discharge {sum(r.discharge_peak_kwh for r in results):.1f} kWh.",
        "",
        f"{'month':<8} {'nights':>6} {'used':>4} {'gain':>7} {'hindsight':>9} {'worst night':>12}",
    ]
    by_month: dict[str, list[NightResult]] = {}
    for r in results:
        by_month.setdefault(r.day.strftime("%Y-%m"), []).append(r)
    for month, rs in by_month.items():
        g = [r.planner_cost - r.discharge_cost for r in rs]
        lines.append(
            f"{month:<8} {len(rs):>6} {sum(r.choice.floor_percent is not None for r in rs):>4} "
            f"{sum(g):>6.0f}p "
            f"{sum(r.planner_cost - r.hindsight_best_cost for r in rs):>7.0f}p "
            f"{min(g):>11.0f}p"
        )
    losers = sorted(results, key=lambda r: r.planner_cost - r.discharge_cost)[:3]
    lines += ["", "Worst nights for the discharge:"]
    for r in losers:
        lines.append(
            f"  {r.day}: charge {r.choice.with_discharge_percent:.0f}% (planner "
            f"{r.choice.charge_percent:.0f}%), discharge to {r.choice.floor_percent}%: "
            f"{r.planner_cost - r.discharge_cost:+.0f}p (expected {r.choice.expected_gain:+.0f}p)"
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
    parser.add_argument(
        "--idle-at-floor",
        action="store_true",
        help="assume the inverter stops covering the house once the discharge reaches its level",
    )
    args = parser.parse_args()
    results = run(
        args.db, args.weather, args.start, args.end, args.wear, args.margin,
        not args.idle_at_floor,
    )
    print(report(results, args.wear, args.margin))


if __name__ == "__main__":
    main()
