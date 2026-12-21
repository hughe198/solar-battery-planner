# The algorithm lab

A safe place to change the planner and see what it would have done on every past night, before
anything goes near the inverter. It runs in Docker Desktop, on a snapshot of your data.

## Why it can't touch the inverter

- **No key:** the snapshot has the Fox key replaced by a placeholder, and the bench refuses to
  run on a database that still has one.
- **No secrets:** only `backend/app` and `backend/lab` are mounted into the containers, never
  `backend/.env`. Writes are off, and the Fox address is `http://fox.invalid`.
- **No network:** the snapshot and bench containers have no network at all. Only `weather`,
  which fetches past forecasts from Open-Meteo once, has one.

## Using it

From the repository root, with Docker Desktop running (in Git Bash, put `MSYS_NO_PATHCONV=1`
before each command):

```
docker compose -f lab/docker-compose.yml build              # once, or after requirements change
docker compose -f lab/docker-compose.yml run --rm snapshot  # copy backend/solar.db, minus the key
docker compose -f lab/docker-compose.yml run --rm weather   # day-ahead forecasts, once per snapshot
docker compose -f lab/docker-compose.yml run --rm bench --from 2026-09-22 --to 2026-11-19 \
    --variant current --variant no-peak-rule
```

The planner's code is mounted from your working tree, so an edit is tried on the next run
without a rebuild. Everything the lab makes goes in `lab/data/`, which is never committed.

### The bench (`backend/lab/bench.py`)

For each night it cuts the snapshot back to what was known at 18:00 the evening before
(`--known-at`), runs the real planner with that evening's day-ahead weather forecast, and judges
the charge on the day's metered load and solar exactly as the morning verdict does. It prints a
summary per variant (money lost against hindsight, peak import, average charge, verdicts) and
writes every night to a CSV in `lab/data/results/`.

Variants are in `VARIANTS` in `bench.py`: `current`, `no-peak-rule`, `darkest-day` (the dull-day
rule before 13 November 2026), `always-95` and `always-100`. To try an idea, add a variant that
patches the planner, or just edit the planner and rerun `current`.

### Forced discharge, with hindsight (`backend/lab/discharge.py`)

```
docker compose -f lab/docker-compose.yml run --rm --entrypoint python bench \
    -m lab.discharge --from 2026-08-02 --to 2026-11-18 --wear 50
```

For each past day it tries every charge with every level a forced discharge at the peak could
stop at, on the day's real load and solar, and reports what the best would have earned over the
best charge alone. It knows the day in advance, so it's the most forced discharge could ever
earn, not what a planner would.

Export, battery and solar together, is capped at 5 kW (`EXPORT_LIMIT_KW`): the meter's highest
half hour, August to November, was 4.87 kW. Tests: `cd backend; .venv/Scripts/python -m pytest
-q lab/test_discharge.py` (the lab image has no pytest).

Result, 8 December 2026 (2 Aug to 18 Nov, 109 nights, wear 50p a cycle, 5 kW cap): with
hindsight, forced discharge adds +£28.76 to the best charge. `lab.discharge_bench` (the first
planner) measures against the planner's own charge instead, so its ceiling also includes the
planner's charge mistakes: +£36.50 = +£7.74 + £28.76. If Fox keeps covering the house once
the discharge reaches its level, the planner gets +£31.71 (87%), but peak import goes from 1.1
to 6.5 kWh. If Fox sits idle there, it gets +£7.70 of +£34.70 (22%), discharging on only 19
nights, because it refuses any extra peak import on the dull day.

### A winter afternoon top-up (`backend/lab/topup.py`)

```
docker compose -f lab/docker-compose.yml run --rm --entrypoint python bench \
    -m lab.topup --from 2026-10-01 --to 2026-12-05 [--wear 50] [--margin 5] [--decide-at 12]
```

At midday, with the battery's real level and the evening before's forecast, it chooses nothing,
a hold (the battery doesn't discharge in the 3 hours before the 16:00 peak, so the house runs
on the grid at the day rate), or a forced top-up from the grid to a level. It then costs that
choice on what really happened, alongside the best choice with hindsight.

Result, 8 December 2026 (1 Oct to 22 Nov; the laptop's data stops on 25 Nov): not worth
building yet. With hindsight the best possible was +32p over 54 days, because the night charge
and the peak rule already left only 5.1 kWh short at the peak. With 50p a cycle of wear and a
5p margin the planner never acted. With no wear and no margin it acted on 36 days for +26p.
Starting at 09:00 with a 6-hour window, the hindsight best was +39p. Rerun it on the server's
data after the darkest weeks (December and January) before deciding for good.

## Still to build

1. A planner that chooses a peak discharge from the forecast, tried on the bench against the
   hindsight figure.
2. A simulated inverter: a fake Fox cloud with a simulated battery that behaves like yours
   (including the hold charging through, D16), so nightly automation can be rehearsed over
   weeks of simulated nights before stage 7.
