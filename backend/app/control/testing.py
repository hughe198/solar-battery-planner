"""A step-by-step write test, so a user can build trust in the planner's inverter writes
before letting it change anything that matters.

Each step does a little more than the one before, reads the result back and is logged:

1. Read: read the schedule. Nothing is written. It is saved as the baseline for the test.
2. Write back unchanged: write the schedule exactly as read. Proves the write call works
   with nothing meant to change.
3. Add a test period: add a 10-minute, low-power force charge hours away, so it won't run
   before step 4 takes it out.
4. Remove it: take the test period out and check the schedule matches the baseline exactly.
   Passing this unlocks applying the plan.
5. Watch a live charge (optional): a 10-minute low-power charge starting in a few minutes, to
   watch in the Fox app.
6. Remove the live test period and check the schedule matches the baseline again.

Test periods are recorded, so "Remove test periods" and "Restore" always take them out. If one
is left behind it is at most a 10-minute charge at the test power each day.
"""

from datetime import datetime, timedelta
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
from app.importers.fox_ess import FoxEssClient, FoxEssError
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
UNLOCKS_APPLY = 4

STEPS = {
    1: "Read your schedule (nothing is written)",
    2: "Write your schedule back unchanged",
    3: "Add a test period hours from now",
    4: "Remove it and check the schedule is as it was",
    5: "Optional: watch a 10-minute low-power charge",
    6: "Remove the live test period",
}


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


def run_step(
    db: Session,
    system: System,
    control: InverterControl,
    client: FoxEssClient,
    step: int,
    now: datetime,
) -> ControlAction:
    if step not in STEPS:
        raise ControlError("Unknown test step")
    if step > control.test_level + 1 and not (step == 6 and control.test_level >= 4):
        raise ControlError(f"Pass step {control.test_level + 1} first.")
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
                f"{test.fd_pwr:g} W, then stop. Run step 6 afterwards."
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
    else:
        ours = [Period.from_fox(g) for g in control.test_groups or []]
        after, removed = without(schedule.periods, ours)
        if not removed:
            control.test_groups = []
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
                f"Step {step}: test period removed; your schedule reads back exactly as it was.",
            )
            if action.status != ControlStatus.failed:
                control.test_groups = []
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

    if action.status == ControlStatus.ok:
        control.test_level = max(control.test_level, step)
    return action


def reset(db: Session, system: System, control: InverterControl) -> ControlAction:
    """Start the write test again from step 1, for when a step failed partway, or the schedule
    has changed since step 1 so its baseline no longer fits. Applying the plan locks again
    until step 4 passes. Nothing is written to the inverter.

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
