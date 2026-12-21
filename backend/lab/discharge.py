"""What forced discharge at the evening peak could have earned, with hindsight.

    python -m lab.discharge --from 2026-08-02 --to 2026-11-18 [--wear 50]

For each past day, on its metered load and solar, every overnight charge is tried with every
level a peak-time forced discharge could stop at (none, 95%, 90% ... down to the reserve). In
the peak half hours a forced discharge empties the battery at full power down to that level,
the house first and the rest exported at the peak export rate; otherwise the day runs in
self-use as the planner assumes. The best pair is compared with the best charge alone.

This is an upper bound: it knows the day's load and solar in advance. If even that is small,
forced discharge isn't worth building; if it's worth having, the next step is a planner that
chooses the discharge from a forecast, tried on the bench.

Costs are money, not the planner's own-usage score: imports less exports, with the energy
left in the battery at the end valued at the cheap rate, plus battery wear (`--wear`, pence
per full cycle; the snapshot's battery says 0, which flatters cycling).
"""

import argparse
from dataclasses import dataclass, replace
from datetime import date, timedelta

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.importers.base import INTERVAL
from app.models import System
from app.planner.optimiser import candidate_targets, peak_slots
from app.planner.simulator import (
    HOURS_PER_INTERVAL,
    BatterySpec,
    CyclePrices,
    Simulation,
    costs,
    cycle_for,
)
from lab.bench import HindsightReplayer
from lab.snapshot import DEFAULT_OUT, check

# The most the system has been seen to export: the meter's highest half hour Aug-Nov 2026 was
# 4.87 kW, even with solar on top of a forced discharge (G99 would allow 7.36 kW).
EXPORT_LIMIT_KW = 5.0


def simulate_with_discharge(
    battery: BatterySpec,
    start_kwh: float,
    targets_kwh: np.ndarray,
    night_load: np.ndarray,
    night_solar: np.ndarray,
    day_load: np.ndarray,
    day_solar: np.ndarray,
    peak: np.ndarray,
    floor_kwh: float | None,
    self_use_at_floor: bool = True,
    export_limit_kw: float | None = EXPORT_LIMIT_KW,
) -> Simulation:
    """As `app.planner.simulator.simulate`, plus a forced discharge down to `floor_kwh` in the
    `peak` half hours (None: no forced discharge, so exactly the planner's simulation).

    What a Fox inverter does once a forced discharge reaches its stop level is unknown: with
    `self_use_at_floor` the battery goes on covering the house down to its reserve; without
    it, it sits idle and the house is on the grid until the period ends (the worse case).

    Export, battery and solar together, is capped at `export_limit_kw` (None: no cap): a forced
    discharge slows to keep under it, and solar the battery can't take beyond it is lost."""
    targets = np.asarray(targets_kwh, dtype=float)
    added = targets - start_kwh
    night_net = night_load - night_solar
    charge_grid = (
        battery.grid_kwh_to_store(np.clip(added, 0, None))
        - np.clip(-added, 0, None) * battery.discharge_efficiency
    )
    night_grid = np.clip(night_net, 0, None).sum() + charge_grid
    n, steps = len(targets), len(day_load)
    stored = np.empty((n, steps + 1))
    stored[:, 0] = targets
    imports = np.zeros((n, steps))
    exports = np.zeros((n, steps))
    charge_cap = battery.max_charge_kw * HOURS_PER_INTERVAL
    discharge_cap = battery.max_discharge_kw * HOURS_PER_INTERVAL
    export_cap = np.inf if export_limit_kw is None else export_limit_kw * HOURS_PER_INTERVAL
    for t in range(steps):
        level = stored[:, t]
        net = day_solar[t] - day_load[t]
        forced = floor_kwh is not None and peak[t]
        if forced:
            # Full power down to the floor; the house takes what it needs, the rest is sold.
            floor = max(floor_kwh, battery.reserve_kwh)
            out = np.clip(
                np.minimum(
                    np.minimum(discharge_cap, export_cap - net),
                    (level - floor) * battery.discharge_efficiency,
                ),
                0,
                None,
            )
            # Below the floor already: self-use, covering the house down to the reserve.
            short = np.clip(-net - out, 0, None)
            idle = (out <= 0) & self_use_at_floor
            top_up = np.where(
                idle,
                np.clip(
                    np.minimum(
                        short,
                        np.minimum(
                            discharge_cap,
                            (level - battery.reserve_kwh) * battery.discharge_efficiency,
                        ),
                    ),
                    0,
                    None,
                ),
                0.0,
            )
            out = out + top_up
            stored[:, t + 1] = level - out / battery.discharge_efficiency
            grid = -net - out  # positive: import
            imports[:, t] = np.clip(grid, 0, None)
            exports[:, t] = np.clip(-grid, 0, None)
        elif net >= 0:
            room = (battery.capacity_kwh - level) / battery.charge_efficiency
            into = np.clip(np.minimum(net, np.minimum(charge_cap, room)), 0, None)
            stored[:, t + 1] = level + into * battery.charge_efficiency
            exports[:, t] = np.minimum(net - into, export_cap)
        else:
            available = (level - battery.reserve_kwh) * battery.discharge_efficiency
            out = np.clip(np.minimum(-net, np.minimum(discharge_cap, available)), 0, None)
            stored[:, t + 1] = level - out / battery.discharge_efficiency
            imports[:, t] = -net - out
    return Simulation(
        targets_kwh=targets,
        stored_kwh=stored,
        day_import_kwh=imports,
        day_export_kwh=exports,
        night_import_kwh=np.clip(night_grid, 0, None),
        night_export_kwh=np.clip(-night_grid, 0, None) + np.clip(-night_net, 0, None).sum(),
        night_net_kwh=night_net,
        charge_grid_kwh=charge_grid,
    )


@dataclass
class DayResult:
    day: date
    start_percent: float
    best_charge_percent: float
    best_charge_cost: float
    with_discharge_charge_percent: float
    discharge_floor_percent: float | None
    with_discharge_cost: float
    exported_kwh: float

    @property
    def gain(self) -> float:
        return self.best_charge_cost - self.with_discharge_cost


FLOORS_PERCENT = [None, *range(95, 9, -5)]


def study(db_path, start: date, end: date, wear_per_cycle: float | None) -> list[DayResult]:
    check(db_path)
    make = sessionmaker(bind=create_engine(f"sqlite:///{db_path}"))
    out: list[DayResult] = []
    with make() as db:
        system = db.scalars(select(System)).first()
        replayer = HindsightReplayer(db, system)
        records = replayer._records(0)
        b = replayer.battery
        if wear_per_cycle is not None:
            b = replace(b, wear_pence_per_kwh=wear_per_cycle / b.capacity_kwh)
        cap = system.battery.max_grid_charge_percent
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
            start_kwh = float(b.kwh(before.battery_soc_percent))
            reach = replayer._reachable(b, start_kwh, cycle.window)
            targets = candidate_targets(b, start_kwh, reach)
            prices = CyclePrices.of(replayer.book, night, daytime)
            peak = peak_slots(prices)

            def series(starts, field):
                return np.array([getattr(records[s], field) for s in starts], dtype=float)

            args = (
                series(night, "load_kwh"),
                series(night, "solar_kwh"),
                series(daytime, "load_kwh"),
                series(daytime, "solar_kwh"),
            )
            best: dict[float | None, tuple[float, int, Simulation]] = {}
            for floor in FLOORS_PERCENT:
                if floor is not None and not peak.any():
                    continue
                floor_kwh = None if floor is None else float(b.kwh(floor))
                sim = simulate_with_discharge(b, start_kwh, targets, *args, peak, floor_kwh)
                c = costs(sim, b, prices, start_kwh)
                money = c.import_cost - c.export_revenue - c.stored_value + c.wear
                i = int(np.argmin(money))
                best[floor] = (float(money[i]), i, sim)
            plain_cost, plain_i, _ = best[None]
            floor = min(best, key=lambda f: best[f][0])
            cost, i, sim = best[floor]
            pct = lambda kwh: round(float(b.percent(kwh)), 1)  # noqa: E731
            out.append(
                DayResult(
                    day,
                    round(float(before.battery_soc_percent), 1),
                    pct(targets[plain_i]),
                    plain_cost,
                    pct(targets[i]),
                    floor,
                    cost,
                    float(sim.day_export_kwh[i][peak].sum()) if peak.any() else 0.0,
                )
            )
            day += timedelta(days=1)
    return out


def report(results: list[DayResult], wear: float | None) -> str:
    used = [r for r in results if r.discharge_floor_percent is not None and r.gain > 0.5]
    total = sum(r.gain for r in results)
    lines = [
        f"{len(results)} days; battery wear {wear if wear is not None else 0:g}p a full cycle.",
        f"With hindsight, forced discharge at the peak would have earned {total:.0f}p "
        f"(£{total / 100:.2f}) more than the best charge alone, on {len(used)} days.",
        "",
        f"{'month':<8} {'days':>4} {'used':>4} {'gain':>7} {'exported':>9} "
        f"{'charge alone':>12} {'charge w/ discharge':>19}",
    ]
    by_month: dict[str, list[DayResult]] = {}
    for r in results:
        by_month.setdefault(r.day.strftime("%Y-%m"), []).append(r)
    for month, rs in by_month.items():
        u = [r for r in rs if r.discharge_floor_percent is not None and r.gain > 0.5]
        lines.append(
            f"{month:<8} {len(rs):>4} {len(u):>4} {sum(r.gain for r in rs):>6.0f}p "
            f"{sum(r.exported_kwh for r in u):>7.1f}kWh "
            f"{np.mean([r.best_charge_percent for r in rs]):>11.0f}% "
            f"{np.mean([r.with_discharge_charge_percent for r in rs]):>18.0f}%"
        )
    top = sorted(results, key=lambda r: -r.gain)[:5]
    lines += ["", "Best days:"]
    for r in top:
        lines.append(
            f"  {r.day}: charge {r.with_discharge_charge_percent:.0f}% (alone "
            f"{r.best_charge_percent:.0f}%), discharge to {r.discharge_floor_percent}% "
            f"exporting {r.exported_kwh:.1f} kWh, +{r.gain:.0f}p"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=DEFAULT_OUT)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument("--wear", type=float, help="battery wear, pence per full cycle")
    args = parser.parse_args()
    print(report(study(args.db, args.start, args.end, args.wear), args.wear))


if __name__ == "__main__":
    main()
