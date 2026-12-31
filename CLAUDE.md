# Solar Battery Planner

See `README.md` for what the project does and how to run it.

## Tasks

- [x] **Expected usage:** let the user mark a day as Away, Low, Normal or High so the forecast and
      plan can allow for it. See [the plan](Usage_plan.md), and confirm its decisions with the user
      before starting.
- [x] **New layout and information priority:** rebuild the frontend phone first, with Home led by
      last night's charge and today's forecast, three-step explanations and weather explanations.
      See [the plan](Frontend_plan.md), and confirm its decisions with the user before starting.
- [ ] **Hand automation over to the VPS** (now, status 31 Dec 2026). Live site runs main
      `8cdf0f5` as `20261231-115846-8cdf0f5` (D17 #34 and ruff #35), healthy; rollback target
      `20261221-133723-8b4cc9a`. Server `SBP_INVERTER_WRITES=true` and `SBP_AUTO_APPLY=true`
      (the loop runs, `--workers 1`); nginx `proxy_read_timeout 120s` on `/api/`. Local
      `backend/.env` writes are off. Write path proven: write test step 6 passed 21 Dec, and
      every send since (Apply by hand 21 Dec, last-minute sends 23–31 Dec) was written and read
      back as written, with the battery charging to the target and stopping. The inverter
      repeats its last write each night, so don't Restore.
      **Trial count restarted 31 Dec** (agreed with Hugh): every earlier "send at lock" night
      planned from stale data (D17: the plan locked from Hugh's last manual sync, up to 15 hours
      old; fixed and deployed 31 Dec) and a wrong live battery capacity (4.55 kWh, should be
      10), so they don't count towards the plan's choices. Night 1 is the 1 Jan charge (locks
      01:50 on 1 Jan), provided the capacity is corrected first and Hugh doesn't override the
      target by hand. The "last 7 nights" verdicts before then used 4.55 kWh. Next:
      1. Hugh: correct the live battery capacity to 10 kWh on the System page before 01:50,
         then look at the night's plan on Home; if the target looks wrong, send by hand and
         don't count the night.
      2. Each morning: the locked plan's reading is from about 01:30 (the sync before the lock
         ran); the target was sensible against the forecast and the day; the battery reached it;
         no import 16:00–19:00. After 3–5 clean nights, every night.
      3. Hugh to confirm stage 0: goldens S2, S3, S5 (shown 6 Dec), then record it in
         `docs/inverter-trust-ladder.md`. The write test changes (#30, #31) and D17 (#34) touch
         `backend/app/control/`, so confirm their stage 0 with D16's.
      4. Two dry-run nights and a supervised no-charge night (L9) for D16.
      5. Local: turn Inverter control off on the Automation page next time it runs (logged).
      6. Live site: check the saved "original" schedule (may still be 8 Nov's 80% charge; if
         so, control off/on to re-save).
- [ ] **Algorithm lab** (next; `lab/`, `backend/lab/`, merged in #32). Agreed 6 Dec: (a)
      bench a winter afternoon top-up (buy at the 25.75p day rate before the 16:00 peak if the
      battery will run short; meter shows only 20 Oct and 5 Nov short since the planner took
      over, ~27p). **Benched 8 Dec** (`lab.topup`): hindsight ceiling
      +32p over 1 Oct–22 Nov, so it isn't worth building yet; rerun on December–January data
      from the server; (b) review forced discharge. **Done 8 Dec:** export is capped at 5 kW
      (battery and solar), which changes almost nothing (+£28.76 ceiling). The +£31 wasn't a
      bug: it's measured against the planner's own charge, and its real ceiling is +£36.50
      (+£7.74 better charge, +£28.76 discharge). Still open for Hugh: if Fox idles at the stop
      level, the planner earns only +£7.70 of a +£34.70 ceiling, because it refuses any extra
      peak import on the dull day; (c) a
      supervised daylight test on the server of what Fox does at the discharge stop level.
