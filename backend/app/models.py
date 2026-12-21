"""Database models.

A user owns one system. A system has one battery, one tariff and one or more
solar arrays (e.g. east and west roofs). Imported usage is stored per half hour
and historical weather per hour, both against the system; later steps hang
forecasts off it too.
"""

import enum
from datetime import date, datetime, time, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Time,
    UniqueConstraint,
    false,
    update,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PlanningMode(str, enum.Enum):
    maximise_own_usage = "maximise_own_usage"
    maximise_export_revenue = "maximise_export_revenue"


class DataSourceKind(str, enum.Enum):
    none = "none"
    fox_ess = "fox_ess"
    csv = "csv"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(default=_now)

    system: Mapped["System | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )


class System(Base):
    __tablename__ = "systems"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    name: Mapped[str] = mapped_column(String(100), default="My system")
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/London")
    planning_mode: Mapped[PlanningMode] = mapped_column(
        Enum(PlanningMode), default=PlanningMode.maximise_own_usage
    )
    data_source: Mapped[DataSourceKind] = mapped_column(
        Enum(DataSourceKind), default=DataSourceKind.none
    )
    # Big loads the usage model allows for (see app.forecasting.usage). A heat pump lets the
    # model learn a strong response to cold weather; an electric car's charging is taken out
    # of the history and added back only on nights the user says the car will charge.
    has_heat_pump: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    has_electric_car: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    car_charger_kw: Mapped[float] = mapped_column(Float, default=7.0, server_default="7")
    # When the next charge's plan stops following the forecast and is kept as it is (see
    # app.planner.locking): this local time, or None for just before the cheap window opens.
    plan_lock_time: Mapped[time | None] = mapped_column(Time, default=None)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)

    user: Mapped[User] = relationship(back_populates="system")
    battery: Mapped["Battery"] = relationship(
        back_populates="system", cascade="all, delete-orphan", uselist=False
    )
    tariff: Mapped["Tariff"] = relationship(
        back_populates="system", cascade="all, delete-orphan", uselist=False
    )
    tariff_history: Mapped[list["PastTariff"]] = relationship(
        back_populates="system", cascade="all, delete-orphan", order_by="PastTariff.valid_until"
    )
    arrays: Mapped[list["SolarArray"]] = relationship(
        back_populates="system", cascade="all, delete-orphan", order_by="SolarArray.id"
    )
    fox_ess: Mapped["FoxEssConnection | None"] = relationship(
        back_populates="system", cascade="all, delete-orphan", uselist=False
    )
    usage: Mapped[list["UsageRecord"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )
    weather: Mapped[list["WeatherRecord"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )
    import_jobs: Mapped[list["ImportJob"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )
    inverter_control: Mapped["InverterControl | None"] = relationship(
        back_populates="system", cascade="all, delete-orphan", uselist=False
    )
    control_actions: Mapped[list["ControlAction"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )
    usage_expectations: Mapped[list["UsageExpectation"]] = relationship(
        back_populates="system", cascade="all, delete-orphan", order_by="UsageExpectation.day"
    )
    forecast_snapshots: Mapped[list["ForecastSnapshot"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )
    locked_plans: Mapped[list["LockedPlan"]] = relationship(
        back_populates="system", cascade="all, delete-orphan"
    )


class Battery(Base):
    __tablename__ = "batteries"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), unique=True)
    capacity_kwh: Mapped[float] = mapped_column(Float)
    min_soc_percent: Mapped[float] = mapped_column(Float, default=10)
    max_charge_kw: Mapped[float] = mapped_column(Float)
    max_discharge_kw: Mapped[float] = mapped_column(Float)
    round_trip_efficiency_percent: Mapped[float] = mapped_column(Float, default=90)
    # What one full charge cycle wears off the battery, in pence (price / rated cycles).
    wear_pence_per_cycle: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    # The highest level the planner charges to from the grid, leaving room for solar.
    max_grid_charge_percent: Mapped[float] = mapped_column(
        Float, default=100, server_default="100"
    )

    system: Mapped[System] = relationship(back_populates="battery")


class SolarArray(Base):
    __tablename__ = "solar_arrays"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), index=True)
    name: Mapped[str] = mapped_column(String(100), default="Array")
    kwp: Mapped[float] = mapped_column(Float)
    # Degrees from horizontal (0 = flat, 90 = vertical).
    tilt_degrees: Mapped[float] = mapped_column(Float)
    # Compass bearing the panels face (0 = north, 90 = east, 180 = south).
    azimuth_degrees: Mapped[float] = mapped_column(Float)

    system: Mapped[System] = relationship(back_populates="arrays")


class RateDays(str, enum.Enum):
    all = "all"
    weekdays = "weekdays"  # Monday to Friday
    weekends = "weekends"  # Saturday and Sunday


class RateDirection(str, enum.Enum):
    import_ = "import"
    export = "export"


class Tariff(Base):
    """An import and export tariff described as time-of-day rate bands.

    Use `app.tariffs.TariffSchedule` to price a moment or a half hour rather than reading
    the bands directly.
    """

    __tablename__ = "tariffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), unique=True)
    name: Mapped[str] = mapped_column(String(100), default="My tariff")
    # The preset the user started from, if any (see app.tariffs.PRESETS).
    preset: Mapped[str | None] = mapped_column(String(40), default=None)
    standing_charge_pence_per_day: Mapped[float] = mapped_column(Float, default=0)

    system: Mapped[System] = relationship(back_populates="tariff")
    bands: Mapped[list["TariffBand"]] = relationship(
        back_populates="tariff",
        cascade="all, delete-orphan",
        order_by="TariffBand.id",
    )


class PastTariff(Base):
    """A tariff the system used to be on, so past days are priced at what they really cost.

    It applied from the previous row's `valid_until` (or from the start of the data, for the
    first row) up to its own. The current `Tariff` applies from the last row's `valid_until`.
    """

    __tablename__ = "past_tariffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), index=True)
    # UTC: local midnight at the start of the day the next tariff began.
    valid_until: Mapped[datetime]
    name: Mapped[str] = mapped_column(String(100))
    standing_charge_pence_per_day: Mapped[float] = mapped_column(Float)
    # [{direction, days, start, end, rate}], as `TariffBand` holds them.
    bands: Mapped[list] = mapped_column(JSON)

    system: Mapped[System] = relationship(back_populates="tariff_history")


class TariffBand(Base):
    """One rate for a window of the day. Times are local wall-clock time in the system's
    zone, on half-hour boundaries; the window may cross midnight and end 00:00 means
    midnight. For each direction, the bands for any day cover all 24 hours exactly once."""

    __tablename__ = "tariff_bands"

    id: Mapped[int] = mapped_column(primary_key=True)
    tariff_id: Mapped[int] = mapped_column(
        ForeignKey("tariffs.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[RateDirection] = mapped_column(Enum(RateDirection))
    days: Mapped[RateDays] = mapped_column(Enum(RateDays), default=RateDays.all)
    start: Mapped[time] = mapped_column(Time)
    end: Mapped[time] = mapped_column(Time)
    # Pence per kWh.
    rate: Mapped[float] = mapped_column(Float)

    tariff: Mapped[Tariff] = relationship(back_populates="bands")


class FoxEssConnection(Base):
    """A user's Fox ESS Cloud API key and inverter. The key is stored encrypted."""

    __tablename__ = "fox_ess_connections"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), unique=True)
    api_key_encrypted: Mapped[str] = mapped_column(String(512))
    api_key_hint: Mapped[str] = mapped_column(String(8))
    device_sn: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    last_synced_at: Mapped[datetime | None] = mapped_column(default=None)

    system: Mapped[System] = relationship(back_populates="fox_ess")


class UsageSource(str, enum.Enum):
    fox_ess = "fox_ess"
    csv = "csv"


class UsageRecord(Base):
    """Energy totals for one half hour, in kWh. Times are naive UTC."""

    __tablename__ = "usage_records"
    __table_args__ = (UniqueConstraint("system_id", "start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id", ondelete="CASCADE"))
    start: Mapped[datetime]
    load_kwh: Mapped[float] = mapped_column(Float)
    solar_kwh: Mapped[float] = mapped_column(Float)
    grid_import_kwh: Mapped[float] = mapped_column(Float)
    grid_export_kwh: Mapped[float] = mapped_column(Float)
    # State of charge at the end of the interval, when the source reports it.
    battery_soc_percent: Mapped[float | None] = mapped_column(Float, default=None)
    source: Mapped[UsageSource] = mapped_column(Enum(UsageSource))

    system: Mapped[System] = relationship(back_populates="usage")


class WeatherRecord(Base):
    """Observed weather for the hour starting at `start` (naive UTC) at the system's location.

    Radiation values are the mean over the hour; temperature and cloud cover are taken at the
    start of the hour.
    """

    __tablename__ = "weather_records"
    __table_args__ = (UniqueConstraint("system_id", "start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id", ondelete="CASCADE"))
    start: Mapped[datetime]
    temperature_c: Mapped[float | None] = mapped_column(Float)
    cloud_cover_percent: Mapped[float | None] = mapped_column(Float)
    # Global horizontal irradiance and its direct/diffuse parts, W/m².
    shortwave_radiation_wm2: Mapped[float | None] = mapped_column(Float)
    direct_radiation_wm2: Mapped[float | None] = mapped_column(Float)
    diffuse_radiation_wm2: Mapped[float | None] = mapped_column(Float)

    system: Mapped[System] = relationship(back_populates="weather")


class JobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


class ImportJob(Base):
    """A background Fox ESS backfill. Dates are local days in the system's time zone."""

    __tablename__ = "import_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id", ondelete="CASCADE"), index=True)
    status: Mapped[JobStatus] = mapped_column(Enum(JobStatus), default=JobStatus.queued)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    days_total: Mapped[int] = mapped_column(Integer)
    days_done: Mapped[int] = mapped_column(Integer, default=0)
    days_skipped: Mapped[int] = mapped_column(Integer, default=0)
    intervals_imported: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(500), default=None)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)

    system: Mapped[System] = relationship(back_populates="import_jobs")

    @classmethod
    def fail_interrupted(cls, db: Session) -> None:
        """Jobs run in-process, so any still open at startup were cut off by a restart."""
        db.execute(
            update(cls)
            .where(cls.status.in_([JobStatus.queued, JobStatus.running]))
            .values(
                status=JobStatus.failed,
                message="Interrupted by a server restart. Start the import again to resume.",
                finished_at=_now(),
            )
        )
        db.commit()


class InverterControl(Base):
    """A user's opt-in to letting the planner write tonight's charge to their inverter.

    No row, or `enabled` false, means the planner never writes to the inverter.
    """

    __tablename__ = "inverter_controls"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("systems.id"), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Apply the plan by itself each evening, before the charge window opens.
    auto_apply: Mapped[bool] = mapped_column(Boolean, default=False)
    consented_at: Mapped[datetime | None] = mapped_column(default=None)
    # The user's latest manual schedule: saved before the planner replaces one it didn't
    # write, for Restore to put back.
    original_schedule: Mapped[dict | None] = mapped_column(JSON, default=None)
    original_saved_at: Mapped[datetime | None] = mapped_column(default=None)
    # The force charge periods the planner last wrote, so they can be taken out again.
    written_groups: Mapped[list | None] = mapped_column(JSON, default=None)
    # The whole schedule as read back after the planner's last write, so a change made by
    # hand since is noticed (and saved before it's replaced).
    written_schedule: Mapped[dict | None] = mapped_column(JSON, default=None)
    # Highest step of the write test passed (see app.control.testing); applying needs 4.
    test_level: Mapped[int] = mapped_column(Integer, default=0)
    # The schedule read at the start of the write test, which the test must end back at.
    test_baseline: Mapped[dict | None] = mapped_column(JSON, default=None)
    # Test periods currently on the inverter, so they can always be taken out.
    test_groups: Mapped[list | None] = mapped_column(JSON, default=None)
    # When step 5's live charge ends (UTC). Removing it is refused until then, so it is seen
    # to run and stop.
    test_live_until: Mapped[datetime | None] = mapped_column(default=None)
    # The local day the last automatic apply was for, so each night is tried once.
    last_auto_day: Mapped[date | None] = mapped_column(Date, default=None)
    # The local day the user asked to have sent at the last minute: the server sends the plan
    # as it stands when it locks, once, without full automation.
    last_minute_day: Mapped[date | None] = mapped_column(Date, default=None)

    system: Mapped[System] = relationship(back_populates="inverter_control")


class ControlActionKind(str, enum.Enum):
    opt_in = "opt_in"
    opt_out = "opt_out"
    apply = "apply"
    clear = "clear"
    restore = "restore"
    test = "test"
    # Read the schedule and worked out what Apply would send; nothing written.
    dry_run = "dry_run"


class ControlTrigger(str, enum.Enum):
    manual = "manual"
    auto = "auto"


class ControlStatus(str, enum.Enum):
    ok = "ok"  # written and read back as written
    mismatch = "mismatch"  # written, but the read-back differs
    failed = "failed"  # nothing written, or Fox refused the write
    skipped = "skipped"  # nothing to do


class ControlAction(Base):
    """Audit log: every opt-in change and every write to the inverter, with what was sent."""

    __tablename__ = "control_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(
        ForeignKey("systems.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(default=_now)
    kind: Mapped[ControlActionKind] = mapped_column(Enum(ControlActionKind))
    trigger: Mapped[ControlTrigger] = mapped_column(Enum(ControlTrigger))
    status: Mapped[ControlStatus] = mapped_column(Enum(ControlStatus))
    # The local day the charge was for, and the level written, for applies.
    day: Mapped[date | None] = mapped_column(Date, default=None)
    target_soc_percent: Mapped[float | None] = mapped_column(Float, default=None)
    message: Mapped[str] = mapped_column(String(1000), default="")
    # Exactly what was sent to Fox and what it reported afterwards.
    sent: Mapped[dict | None] = mapped_column(JSON, default=None)
    read_back: Mapped[dict | None] = mapped_column(JSON, default=None)

    system: Mapped[System] = relationship(back_populates="control_actions")


class UsageLevel(str, enum.Enum):
    away = "away"
    low = "low"
    normal = "normal"
    high = "high"


class UsageExpectation(Base):
    """How the user expects a local day's usage to go, and any car charge planned for it.

    Only days that differ from normal have a row. `day` is a local date: the level applies to
    that date's half hours, and the car charge to the cheap window that leads into that day
    (the night before it, for a window that opens before midnight). Rows for past days are
    kept, so those days stay out of the usage model's training.
    """

    __tablename__ = "usage_expectations"
    __table_args__ = (UniqueConstraint("system_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(
        ForeignKey("systems.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    level: Mapped[UsageLevel] = mapped_column(Enum(UsageLevel), default=UsageLevel.normal)
    # kWh the car will take from the grid in the cheap window before `day`, or None.
    car_kwh: Mapped[float | None] = mapped_column(Float, default=None)

    system: Mapped[System] = relationship(back_populates="usage_expectations")


class ForecastSnapshot(Base):
    """What was forecast for a local day before it began, so the day can be looked back on
    honestly: the forecast is otherwise recalculated, and then it uses the actual weather.

    Saved whenever that day's plan is made, and updated until its cheap window ends; after that
    it is left alone. Totals cover the local day only.
    """

    __tablename__ = "forecast_snapshots"
    __table_args__ = (UniqueConstraint("system_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(
        ForeignKey("systems.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    made_at: Mapped[datetime] = mapped_column(default=_now)
    load_kwh: Mapped[float] = mapped_column(Float)
    load_low_kwh: Mapped[float] = mapped_column(Float)
    load_high_kwh: Mapped[float] = mapped_column(Float)
    solar_kwh: Mapped[float] = mapped_column(Float)
    solar_low_kwh: Mapped[float] = mapped_column(Float)
    solar_high_kwh: Mapped[float] = mapped_column(Float)
    # Daytime cloud cover and the day's mean temperature that the forecast used.
    cloud_percent: Mapped[float | None] = mapped_column(Float, default=None)
    temperature_c: Mapped[float | None] = mapped_column(Float, default=None)
    weather_headline: Mapped[str | None] = mapped_column(String(64), default=None)
    # The charge the plan chose in the system's mode, when it started from a real reading or
    # the battery's minimum (not a level the user typed in to try something out).
    target_soc_percent: Mapped[float | None] = mapped_column(Float, default=None)

    system: Mapped[System] = relationship(back_populates="forecast_snapshots")


class LockedPlan(Base):
    """The plan for a charge night, kept as it was when it locked (see app.planner.locking).

    Until then the plan follows each new forecast and reading; from then on this copy is shown
    and applied, so it stops moving by a few percent each time it is looked at.
    """

    __tablename__ = "locked_plans"
    __table_args__ = (UniqueConstraint("system_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(
        ForeignKey("systems.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    locked_at: Mapped[datetime] = mapped_column(default=_now)
    # The whole ChargePlan, as app.planner.locking.dump_plan writes it.
    plan: Mapped[dict] = mapped_column(JSON)
    # Why it's kept: "time" when its lock time came, "sent" when it was sent to the inverter by
    # hand before then (so what's shown matches what the inverter has).
    fixed_by: Mapped[str] = mapped_column(String(10), default="time", server_default="time")

    system: Mapped[System] = relationship(back_populates="locked_plans")
