"""Run in the lab: docker compose -f lab/docker-compose.yml run --rm --entrypoint python bench
-m pytest -q lab/test_discharge.py -p no:cacheprovider"""

import numpy as np

from app.planner.simulator import BatterySpec
from lab.discharge import EXPORT_LIMIT_KW, simulate_with_discharge


def battery(**kw) -> BatterySpec:
    spec = dict(
        capacity_kwh=10.0,
        reserve_kwh=1.0,
        charge_efficiency=1.0,
        discharge_efficiency=1.0,
        max_charge_kw=5.0,
        max_discharge_kw=5.0,
    )
    spec.update(kw)
    return BatterySpec(**spec)


def run(load, solar, peak, floor, **kw):
    return simulate_with_discharge(
        battery(), 9.0, np.array([9.0]), np.zeros(1), np.zeros(1),
        np.array(load, dtype=float), np.array(solar, dtype=float), np.array(peak), floor, **kw,
    )


def test_forced_discharge_export_is_capped_with_solar():
    # 0.5 kWh solar, 0.2 kWh load in a half hour: battery at 5 kW would export 2.8 kWh.
    sim = run([0.2], [0.5], [True], 1.0)
    cap = EXPORT_LIMIT_KW * 0.5
    assert sim.day_export_kwh[0, 0] <= cap + 1e-9
    assert np.isclose(sim.day_export_kwh[0, 0], cap)
    assert np.isclose(sim.stored_kwh[0, 1], 9.0 - (cap - 0.3))


def test_no_cap_when_none():
    sim = run([0.2], [0.5], [True], 1.0, export_limit_kw=None)
    assert np.isclose(sim.day_export_kwh[0, 0], 2.8)


def test_self_use_solar_export_is_capped():
    # Full battery, 3.5 kWh spare solar in a half hour: 1 kWh over the cap is curtailed.
    sim = simulate_with_discharge(
        battery(), 10.0, np.array([10.0]), np.zeros(1), np.zeros(1),
        np.array([0.0]), np.array([3.5]), np.array([False]), None,
    )
    assert np.isclose(sim.day_export_kwh[0, 0], 2.5)
