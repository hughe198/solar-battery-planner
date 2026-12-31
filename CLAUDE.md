# Solar Battery Planner

See `README.md` for what the project does and how to run it.

## Tasks

- [x] **Expected usage:** let the user mark a day as Away, Low, Normal or High so the forecast and
      plan can allow for it. See [the plan](Usage_plan.md), and confirm its decisions with the user
      before starting.
- [x] **New layout and information priority:** rebuild the frontend phone first, with Home led by
      last night's charge and today's forecast, three-step explanations and weather explanations.
      See [the plan](Frontend_plan.md), and confirm its decisions with the user before starting.
- [ ] **Hand automation over to the VPS** (now, status 21 Dec 2026). Done: D16 hold fix merged
      (#29) and deployed (`20261206-183351-6ed3d47`); server `SBP_INVERTER_WRITES=true`,
      `SBP_AUTO_APPLY=false`, nginx `proxy_read_timeout 120s` on `/api/`, restarted and healthy.
      Local `backend/.env` writes are off. 21 Dec: live charge write test (#31) deployed
      (`20261221-133723-8b4cc9a`); on the live site step 6 passed (grid charge up to 729 W,
      14:10–14:20) and the first Apply by hand wrote ForceCharge 02:00–04:59 to 81%, read back
      as written. Service healthy; rollback target is the previous release
      `20261220-231605-a9d4dd0` (PR #30, closed as superseded by #31). The inverter repeats its
      last write each night, so don't Restore. Next:
      1. Hugh to confirm stage 0: goldens S2, S3, S5 (shown 6 Dec), then record it in
         `docs/inverter-trust-ladder.md`. The write test changes (#30, #31) touch
         `backend/app/control/`, so confirm their stage 0 with D16's, and D17's (31 Dec: the
         plan locked from the last reading Hugh had synced, 15 hours old; the loop now syncs
         from Fox just before each lock, branch `claude/sync-before-lock`). Deploy D17 before
         relying on send at lock. Also 31 Dec: the live battery capacity said 4.55 kWh, not
         10; Hugh to correct it on the System page.
      2. Local: turn Inverter control off on the Automation page next time it runs (logged).
      3. Live site: check the saved "original" schedule (may still be 8 Nov's 80% charge; if so,
         control off/on to re-save). Write test and one Apply by hand done 21 Dec.
      4. Two dry-run nights and a supervised no-charge night (L9) for D16, then 3–5 nights of
         "send at lock" (`SBP_AUTO_APPLY=true` needs a sudo line), then every night.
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
