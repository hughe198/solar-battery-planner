"""A step-by-step write test, so a user can build trust in the planner's inverter writes
before letting it change anything that matters.

Each step does a little more than the one before, reads the result back and is logged:

1. Read: read the schedule. Nothing is written. It is saved as the baseline for the test.
2. Write back unchanged: write the schedule exactly as read. Proves the write call works
   with nothing meant to change.
3. Add a test period: add a 10-minute, low-power force charge hours away, so it won't run
   before step 4 takes it out.
4. Remove it: take the test period out and check the schedule matches the baseline exactly.
5. Allow a live charge: a 10-minute low-power charge starting in a few minutes, to watch in
   the Fox app. Only written when the user says they allow it, and not when the battery is too
   full to take it.
6. Check it charged, then remove it: from a few minutes after the charge ends, when Fox has
   its readings, check that the grid charged the battery, take the test period out and check
   the schedule matches the baseline again. It passes only if the charge was seen, and passing
   it unlocks applying the plan.

Test periods are recorded, so "Remove test periods" and "Restore" always take them out. If one
is left behind it is at most a 10-minute charge at the test power each day.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.control.schedule import (
    FORCE_CHARGE,
    Period,
    Schedule,
    fill_gaps,
    is_copy,
    merge,
    rejoin,
    without,
)
from app.control.service import (
    MIN_SOC_FLOOR,
    ControlError,
    _log,
    _run_write,
    all_day_period,
    read_schedule,
)
from app.importers.fox_ess import SOC_VARIABLE, FoxEssClient, FoxEssError, parse_fox_time
from app.models import (
    ControlAction,
    ControlActionKind,
    ControlStatus,
    ControlTrigger,
    InverterControl,
    System,
)

TEST_MINUTES = 10
TEST_POWER_W = 500
FUTURE_FROM = timedelta(hours=3)
LIVE_FROM = timedelta(minutes=5)
# Fox's history has readings about every 5 minutes, and they take a few minutes to arrive.
READINGS_DELAY = timedelta(minutes=5)
# Grid import beyond what the house used, in one reading, that shows the grid charging the
# battery: 60% of the test power, allowing for losses and the inverter ramping up.
CHARGE_SEEN_KW = 0.3
# From this level the battery may not take a charge to see.
FULL_PERCENT = 95
UNLOCKS_APPLY = 6

STEPS = {
    1: "Read your schedule (nothing is written)",
    2: "Write your schedule back unchanged",
    3: "Add a test period hours from now",
    4: "Remove it and check the schedule is as it was",
    5: "Allow a 10-minute low-power charge, and watch it",
    6: "Check the battery charged, then remove it",
}


def apply_blocked(control: InverterControl) -> str | None:
    """Why the plan can't be applied yet because of the write test, or None if it can. It
    needs the live charge seen charging the battery (step 6), and no test period left on the
    inverter, as Apply doesn't know to keep or remove one (21 December 2026)."""
    if control.test_level < UNLOCKS_APPLY:
        return f"Pass the write test up to step {UNLOCKS_APPLY} first."
    if control.test_groups:
        return (
            "A test period is still on your inverter. Remove it first (the next removal step, "
            "or Remove planner periods)."
        )
    return None


def _test_period(
    schedule: Schedule,
    tz: str,
    earliest: datetime,
    search: timedelta,
    all_day: Period | None = None,
) -> Period:
    """A 10-minute force charge at the test power, in the first place from `earliest` that
    doesn't cross midnight and that taking it out again leaves exactly as it was:

    - free time, or time covered only by a copy of the all-day default, which removing the
      test period fills again (D13);
    - inside one period that isn't forced, with some of it left on both sides, which removing
      the test period joins up again (`rejoin`). Whole-day control leaves no free time, so
      once the planner has applied a night's charge this is the only place there is (8
      December 2026).

    It never goes into a forced period, so the night's charge is never touched."""
    zone = ZoneInfo(tz)
    power = schedule.clamp("fdpwr", TEST_POWER_W)
    soc = schedule.clamp("fdsoc", 100)
    min_soc = schedule.clamp("minsocongrid", MIN_SOC_FLOOR)
    max_soc = schedule.ranges["maxsoc"][1] if "maxsoc" in schedule.reported else None
    moment = earliest.astimezone(zone)
    moment = moment.replace(second=0, microsecond=0) + timedelta(minutes=5 - moment.minute % 5)
    end = earliest + search
    while moment < end:
        start = moment.hour * 60 + moment.minute
        if start + TEST_MINUTES <= 24 * 60:
            candidate = Period(
                start,
                start + TEST_MINUTES - 1,
                FORCE_CHARGE,
                fd_soc=soc,
                fd_pwr=power,
                min_soc_on_grid=min_soc,
                max_soc=max_soc,
            )
            over = [p for p in schedule.periods if candidate.overlaps(p)]
            if all(is_copy(p, all_day) for p in over) or (
                len(over) == 1
                and not over[0].forced
                and over[0].start < candidate.start
                and candidate.end < over[0].end
            ):
                return candidate
        moment += timedelta(minutes=5)
    raise ControlError(
        "There's no place in your schedule for a 10-minute test period: it needs free time, "
        "or a period that isn't a forced charge or discharge with time left either side."
    )


def _ends_at(test: Period, tz: str, after: datetime) -> datetime:
    """When `test` next ends after `after`, in UTC. Test periods start within the hour and
    never cross midnight, so this is today or, just before midnight, tomorrow."""
    local = after.astimezone(ZoneInfo(tz))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end = midnight + timedelta(minutes=test.end + 1)
    if end <= local:
        end += timedelta(days=1)
    return end.astimezone(timezone.utc)


def _utc(moment: datetime) -> datetime:
    """A time read back from the database, which stores UTC without a zone."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def live_until(control: InverterControl, now: datetime) -> datetime | None:
    """When step 6 can check step 5's live charge (once it has ended and Fox has its
    readings), while the charge is still on the inverter and that time hasn't come."""
    if not control.test_groups or control.test_live_until is None:
        return None
    until = _utc(control.test_live_until) + READINGS_DELAY
    return until if now < until else None


def _readings(series: list[dict], start: datetime, end: datetime) -> list[dict[str, float]]:
    """Fox history readings taken after `start` and up to `end`, each {variable: value}."""
    by_time: dict[datetime, dict[str, float]] = defaultdict(dict)
    for s in series:
        for point in s.get("data", []):
            if point.get("value") is None:
                continue
            moment = parse_fox_time(point["time"])
            if start < moment <= end:
                by_time[moment][s.get("variable")] = float(point["value"])
    return [by_time[t] for t in sorted(by_time)]


def grid_charge_kw(series: list[dict], start: datetime, end: datetime) -> float | None:
    """The most the grid put into the battery in one reading between `start` and `end`: grid
    import beyond what the house used that solar didn't cover. None with no readings. In
    self-use the battery covers the house, so import stays near nothing; a force charge
    imports the house's use plus the charge."""
    charge = [
        r["gridConsumptionPower"] - max(0.0, r["loadsPower"] - r.get("pvPower", 0.0))
        for r in _readings(series, start, end)
        if "gridConsumptionPower" in r and "loadsPower" in r
    ]
    return max(charge) if charge else None


def latest_soc(series: list[dict]) -> float | None:
    """The battery level in the latest reading, if any."""
    socs = [
        (parse_fox_time(p["time"]), float(p["value"]))
        for s in series
        if s.get("variable") == SOC_VARIABLE
        for p in s.get("data", [])
        if p.get("value") is not None
    ]
    return max(socs)[1] if socs else None


def live_charge_blocked(client: FoxEssClient, sn: str, now: datetime) -> str | None:
    """Why the live charge test (step 5) can't be done now, or None if it can: the battery
    needs room to take a charge for step 6 to see. Only reads from Fox ESS."""
    try:
        soc = latest_soc(client.history(sn, now - timedelta(hours=1), now))
    except FoxEssError as exc:
        return (
            f"Couldn't read your battery level from Fox ESS ({exc}), so the live charge test "
            "can't be done right now. Try again in a few minutes."
        )
    if soc is not None and soc >= FULL_PERCENT:
        return (
            f"Your battery is at {soc:g}%, so it hasn't room to show a 10-minute charge. The "
            f"live charge test can't be done now: try again when it's below {FULL_PERCENT}%."
        )
    return None


def run_step(
    db: Session,
    system: System,
    control: InverterControl,
    client: FoxEssClient,
    step: int,
    now: datetime,
    allow_charge: bool = False,
) -> ControlAction:
    """Run one step. Step 5 starts a real charge, so it needs `allow_charge`: the user's
    say-so, asked for on the page."""
    if step not in STEPS:
        raise ControlError("Unknown test step")
    if step > control.test_level + 1 and not (step == 6 and control.test_level >= 4):
        raise ControlError(f"Pass step {control.test_level + 1} first.")
    if step == 5 and not allow_charge:
        raise ControlError(
            "Step 5 starts a real 10-minute charge from the grid. Allow it first; nothing was "
            "written."
        )
    if step == 5 and control.test_groups:
        raise ControlError(
            "A test period is already on your inverter. Remove it first (the next removal "
            "step, or Remove planner periods)."
        )
    if step == 5 and (why := live_charge_blocked(client, system.fox_ess.device_sn, now)):
        raise ControlError(why)  # a warning, not a failed step: nothing is tried or logged
    if step in (4, 6) and (until := live_until(control, now)):
        zone = ZoneInfo(system.timezone)
        ends = _utc(control.test_live_until).astimezone(zone)
        raise ControlError(
            f"The live test charge runs until {ends:%H:%M}. Watch it charge in the Fox app. "
            f"Step 6 checks Fox's readings of it from {until.astimezone(zone):%H:%M}, then "
            "removes it."
        )
    sn = system.fox_ess.device_sn

    def log(status: ControlStatus, message: str, **values) -> ControlAction:
        return _log(
            db,
            system,
            ControlActionKind.test,
            ControlTrigger.manual,
            status,
            f"Step {step}: {message}",
            **values,
        )

    try:
        schedule = read_schedule(client, sn)
    except FoxEssError as exc:
        return log(ControlStatus.failed, f"Couldn't read the inverter's schedule: {exc}")

    action: ControlAction
    if step == 1:
        control.test_baseline = schedule.to_snapshot()
        if control.original_schedule is None:
            control.original_schedule = schedule.to_snapshot()
            control.original_saved_at = now
        periods = ", ".join(f"{p.work_mode} {p.label()}" for p in schedule.periods) or "none"
        action = log(
            ControlStatus.ok,
            f"Read your schedule: it is {'on' if schedule.enabled else 'off'}, with periods: "
            f"{periods}. Nothing was written.",
            read_back=schedule.to_snapshot(),
        )
    elif step == 2:
        action, _ = _run_write(
            db,
            system,
            client,
            ControlActionKind.test,
            ControlTrigger.manual,
            schedule,
            schedule.periods,
            schedule.enabled,
            "Step 2: your schedule was written back unchanged and read back the same.",
        )
    elif step in (3, 5):
        if not schedule.enabled and schedule.periods:
            return log(
                ControlStatus.failed,
                "Your schedule is switched off but has periods in it. Adding a test period "
                "would switch them on too, so nothing was written.",
            )
        all_day = all_day_period(schedule, control)
        try:
            if step == 3:
                test = _test_period(
                    schedule, system.timezone, now + FUTURE_FROM, timedelta(hours=18), all_day
                )
            else:
                test = _test_period(
                    schedule, system.timezone, now + LIVE_FROM, timedelta(minutes=30), all_day
                )
        except ControlError as exc:
            return log(ControlStatus.failed, str(exc))
        # It overlaps only copies of the all-day default or one period that isn't forced, so
        # merge only trims those, keeping what's left either side.
        after, _, _ = merge(schedule.periods, [test])
        if len(after) > schedule.max_groups:
            return log(
                ControlStatus.failed,
                f"Adding a test period would need {len(after)} periods, but your inverter holds "
                f"at most {schedule.max_groups}. Nothing was written.",
            )
        when = (
            "It won't run before step 4 removes it."
            if step == 3
            else (
                "Watch the battery in the Fox app: it should charge from the grid at about "
                f"{test.fd_pwr:g} W, then stop. A few minutes after it ends, step 6 checks "
                "Fox's readings of it, then removes it."
            )
        )
        action, reached = _run_write(
            db,
            system,
            client,
            ControlActionKind.test,
            ControlTrigger.manual,
            schedule,
            after,
            True,
            f"Step {step}: test charge period {test.label()} at {test.fd_pwr:g} W added and "
            f"read back as written. {when}",
        )
        if reached:
            control.test_groups = [*(control.test_groups or []), test.to_fox()]
            if step == 5:
                # Stored as UTC without a zone, as the database keeps times.
                control.test_live_until = _ends_at(test, system.timezone, now).replace(
                    tzinfo=None
                )
    else:
        ours = [Period.from_fox(g) for g in control.test_groups or []]
        after, removed = without(schedule.periods, ours)
        # Step 6 passes only if the live charge was seen charging the battery.
        seen: str | None = None
        unseen: str | None = None
        if step == 6 and removed and control.test_live_until is not None:
            ends = _utc(control.test_live_until)
            starts = ends - timedelta(minutes=TEST_MINUTES)
            zone = ZoneInfo(system.timezone)
            window = f"{starts.astimezone(zone):%H:%M}–{ends.astimezone(zone):%H:%M}"
            try:
                kw = grid_charge_kw(client.history(sn, starts, ends), starts, ends)
            except FoxEssError as exc:
                # Nothing is removed, so the check can be tried again.
                return log(
                    ControlStatus.failed,
                    f"Couldn't read Fox's readings for the live charge: {exc}. Nothing was "
                    "removed: try step 6 again, or use Remove planner periods.",
                )
            if kw is None:
                return log(
                    ControlStatus.failed,
                    f"Fox has no readings for {window} yet. Nothing was removed: try step 6 "
                    "again in a few minutes.",
                )
            if kw >= CHARGE_SEEN_KW:
                seen = (
                    f"The battery charged from the grid at up to {kw * 1000:.0f} W during "
                    f"{window}."
                )
            else:
                unseen = (
                    f"the battery didn't charge from the grid during {window}: the most Fox "
                    f"read was {max(kw, 0.0) * 1000:.0f} W beyond what the house used, "
                    f"against the {CHARGE_SEEN_KW * 1000:.0f} W needed"
                )
        if not removed:
            control.test_groups = []
            control.test_live_until = None
            action = log(ControlStatus.failed, "No test period was found on the inverter.")
        else:
            baseline = Schedule.from_fox(control.test_baseline or schedule.to_snapshot())
            # A period split around the test period becomes one again, as in step 1.
            after = rejoin(after, removed, baseline.periods)
            action, _ = _run_write(
                db,
                system,
                client,
                ControlActionKind.test,
                ControlTrigger.manual,
                schedule,
                after,
                baseline.enabled,
                f"Step {step}: "
                + (f"{seen} " if seen else "")
                + "Test period removed; your schedule reads back exactly as it was.",
            )
            if action.status != ControlStatus.failed:
                control.test_groups = []
                control.test_live_until = None
            if action.status == ControlStatus.ok:
                back = Schedule.from_fox(action.read_back or {})
                # As it was in step 1, with the times only Fox's all-day default covered
                # written as copies of it, since Fox drops the default on a write (D13).
                expected, _ = fill_gaps(baseline.periods, all_day_period(baseline, control))
                if back.periods != expected or back.enabled != baseline.enabled:
                    action.status = ControlStatus.mismatch
                    action.message = (
                        f"Step {step}: the test period was removed, but the schedule doesn't "
                        "match the one read in step 1. Check it in the Fox app, or use Restore."
                    )
            if unseen and action.status != ControlStatus.failed:
                action.status = ControlStatus.failed
                action.message = (
                    f"Step {step}: the test period was removed, but {unseen}. Check the Fox "
                    "app's history, then run step 5 again."
                )

    passed = action.status == ControlStatus.ok
    if step == 6 and not seen:
        passed = False  # only a charge seen charging the battery passes step 6
    if passed:
        control.test_level = max(control.test_level, step)
    return action


def reset(db: Session, system: System, control: InverterControl) -> ControlAction:
    """Start the write test again from step 1, for when a step failed partway, or the schedule
    has changed since step 1 so its baseline no longer fits. Applying the plan locks again
    until step 6 passes. Nothing is written to the inverter.

    Refused while a test period is on the inverter, as the test would forget it; remove it
    first (step 4 or 6, or "Remove planner periods")."""
    if control.test_groups:
        raise ControlError(
            "A test period is still on your inverter. Remove it first (the next removal step, "
            "or Remove planner periods), then start the test again."
        )
    was = control.test_level
    # The nightly apply doesn't look at the test, so it is stopped here, as is a send at the
    # last minute: nothing is sent automatically while applying is locked.
    stopped = control.auto_apply or control.last_minute_day is not None
    control.test_level = 0
    control.test_baseline = None
    control.auto_apply = False
    control.last_minute_day = None
    return _log(
        db,
        system,
        ControlActionKind.test,
        ControlTrigger.manual,
        ControlStatus.ok,
        f"Write test started again (it had passed {was} of {len(STEPS)} steps). Applying the "
        f"plan is locked until step {UNLOCKS_APPLY} passes again"
        + (", and the automatic send is turned off" if stopped else "")
        + ". Nothing was written.",
    )
