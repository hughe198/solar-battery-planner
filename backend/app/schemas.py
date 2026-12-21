from datetime import date, datetime, time, timezone
from typing import Literal
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models import (
    ControlActionKind,
    ControlStatus,
    ControlTrigger,
    DataSourceKind,
    JobStatus,
    PlanningMode,
    RateDays,
    RateDirection,
    UsageLevel,
    UsageSource,
)
from app.tariffs import coverage_problems


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    has_system: bool


class BatteryIn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    capacity_kwh: float = Field(gt=0, le=200)
    min_soc_percent: float = Field(default=10, ge=0, lt=100)
    max_charge_kw: float = Field(gt=0, le=50)
    max_discharge_kw: float = Field(gt=0, le=50)
    round_trip_efficiency_percent: float = Field(default=90, gt=50, le=100)
    wear_pence_per_cycle: float = Field(default=0, ge=0, le=1000)
    # The highest level charged to from the grid, leaving room for solar.
    max_grid_charge_percent: float = Field(default=100, ge=50, le=100)


class SolarArrayIn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str = Field(default="Array", max_length=100)
    kwp: float = Field(gt=0, le=100)
    tilt_degrees: float = Field(ge=0, le=90)
    azimuth_degrees: float = Field(ge=0, lt=360)


class TariffBandIn(BaseModel):
    """A rate for a window of the day, in local time on half-hour boundaries. The window
    may cross midnight; end 00:00 means midnight and start == end means all day."""

    model_config = ConfigDict(from_attributes=True)

    direction: RateDirection
    days: RateDays = RateDays.all
    start: time
    end: time
    rate: float = Field(ge=-100, le=200, description="Pence per kWh")

    @field_validator("start", "end")
    @classmethod
    def on_half_hour(cls, value: time) -> time:
        if value.minute % 30 or value.second or value.microsecond:
            raise ValueError("times must be on the hour or half hour")
        return value.replace(tzinfo=None)


class TariffIn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str = Field(default="My tariff", max_length=100)
    preset: str | None = Field(default=None, max_length=40)
    standing_charge_pence_per_day: float = Field(default=0, ge=0, le=500)
    bands: list[TariffBandIn] = Field(min_length=2, max_length=96)

    @model_validator(mode="after")
    def complete(self) -> "TariffIn":
        problems = coverage_problems(self.bands)
        if problems:
            raise ValueError("; ".join(problems))
        return self


class TariffPeriodOut(BaseModel):
    """One tariff and the local days it applied; a null end means it's the current tariff, and a
    null start that it goes back to the start of the data."""

    name: str
    standing_charge_pence_per_day: float
    valid_from: date | None
    valid_until: date | None
    bands: list[TariffBandIn]


class TariffPresetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    standing_charge_pence_per_day: float
    bands: list[TariffBandIn]


class SystemIn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str = Field(default="My system", max_length=100)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str = "Europe/London"
    planning_mode: PlanningMode = PlanningMode.maximise_own_usage
    data_source: DataSourceKind = DataSourceKind.none
    battery: BatteryIn
    tariff: TariffIn
    # The local day changed rates began; today if not given. Ignored when the rates are the same.
    tariff_effective_from: date | None = None
    arrays: list[SolarArrayIn] = Field(min_length=1, max_length=6)
    # Big loads the usage forecast allows for.
    has_heat_pump: bool = False
    has_electric_car: bool = False
    car_charger_kw: float = Field(default=7.0, gt=0, le=22)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        if value not in available_timezones():
            raise ValueError("unknown timezone")
        return value


class SystemOut(SystemIn):
    id: int


def _utc(value: datetime | None) -> datetime | None:
    """SQLite and naive Postgres columns drop the zone; stored times are always UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class FoxEssConnectIn(BaseModel):
    api_key: str = Field(min_length=8, max_length=200)
    device_sn: str = Field(min_length=4, max_length=64)

    @field_validator("api_key", "device_sn")
    @classmethod
    def strip(cls, value: str) -> str:
        return value.strip()


class FoxEssOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    device_sn: str
    api_key_hint: str
    last_synced_at: datetime | None
    # Set on connect when the battery's minimum charge was read from the inverter.
    battery_min_soc_percent: float | None = None
    # Set on connect when a forced charge power was found in the inverter's schedule.
    battery_max_charge_kw: float | None = None

    _as_utc = field_validator("last_synced_at")(_utc)


class SyncRequest(BaseModel):
    """Local days in the system's time zone, inclusive."""

    start_date: date
    end_date: date

    @model_validator(mode="after")
    def ordered(self) -> "SyncRequest":
        if self.end_date < self.start_date:
            raise ValueError("end date must be on or after start date")
        return self


class ImportJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: JobStatus
    start_date: date
    end_date: date
    days_total: int
    days_done: int
    days_skipped: int
    intervals_imported: int
    message: str | None
    created_at: datetime
    finished_at: datetime | None

    _as_utc = field_validator("created_at", "finished_at")(_utc)


class CsvImportOut(BaseModel):
    intervals_imported: int
    weather_hours_added: int
    message: str | None = None


class Coverage(BaseModel):
    count: int
    first: datetime | None
    last: datetime | None


class ImportStatus(BaseModel):
    fox_ess: FoxEssOut | None
    usage: Coverage
    weather: Coverage
    # Half hours that have both usage and weather, i.e. usable for training.
    matched_intervals: int
    latest_job: ImportJobOut | None


class WeatherOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    temperature_c: float | None
    cloud_cover_percent: float | None
    shortwave_radiation_wm2: float | None
    direct_radiation_wm2: float | None
    diffuse_radiation_wm2: float | None


class MatchedInterval(BaseModel):
    """One half hour of usage with the weather for the hour it falls in. Times are UTC."""

    start: datetime
    end: datetime
    load_kwh: float
    solar_kwh: float
    grid_import_kwh: float
    grid_export_kwh: float
    battery_soc_percent: float | None
    source: UsageSource
    weather: WeatherOut | None


class IntervalForecastOut(BaseModel):
    """Predicted kWh for one half hour (UTC), with a 10th-90th percentile range."""

    model_config = ConfigDict(from_attributes=True)

    start: datetime
    end: datetime
    load_kwh: float
    load_low_kwh: float
    load_high_kwh: float
    solar_kwh: float
    solar_low_kwh: float
    solar_high_kwh: float
    temperature_c: float | None
    cloud_cover_percent: float | None


class RangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    expected: float
    low: float
    high: float


class BacktestDayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    load_actual_kwh: float
    load_predicted_kwh: float
    solar_actual_kwh: float
    solar_predicted_kwh: float
    solar_physics_kwh: float
    usage: UsageLevel = UsageLevel.normal


class BacktestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    train_days: int
    test_days: int
    load_mae_kwh: float
    load_error_percent: float
    solar_mae_kwh: float
    solar_error_percent: float | None
    solar_physics_error_percent: float | None
    days: list[BacktestDayOut]


class WeatherStoryOut(BaseModel):
    """What the weather does to a day: a headline, one sentence, and the detail."""

    model_config = ConfigDict(from_attributes=True)

    headline: str
    detail: str
    summary: str
    points: list[str]
    daylight_cloud_percent: float | None
    mean_temperature_c: float | None
    solar_kwh: float | None
    recent_solar_kwh: float | None
    recent_temperature_c: float | None
    cold_kwh: float


class DayForecastOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    intervals: list[IntervalForecastOut]
    load: RangeOut
    solar: RangeOut
    load_method: str
    solar_method: str
    history_days: int
    array_performance: list[float]
    backtest: BacktestOut | None
    usage_notes: list[str] = []
    weather: WeatherStoryOut | None = None


class AccuracyOut(BaseModel):
    history_days: int
    backtest: BacktestOut | None


class OutcomeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    load_kwh: float
    solar_kwh: float
    import_kwh: float
    export_kwh: float
    import_cost_pence: float
    export_revenue_pence: float
    net_cost_pence: float
    end_soc_percent: float
    full_at: datetime | None
    reserve_at: datetime | None


class RecommendationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mode: PlanningMode
    target_soc_percent: float
    stored_kwh: float
    charge_kwh: float
    charge_cost_pence: float
    force_charge_start: datetime | None
    force_charge_stop: datetime | None
    force_charge_minutes: int
    force_charge_reaches_target: bool
    hold_start: datetime | None
    hold_stop: datetime | None
    discharge_start: datetime | None
    discharge_stop: datetime | None
    discharge_kwh: float
    discharge_revenue_pence: float
    discharge_to_percent: float | None
    expected: OutcomeOut
    dull: OutcomeOut
    bright: OutcomeOut
    reasons: list[str]
    downsides: list[str]
    summary: str = ""


class CandidateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    target_soc_percent: float
    own_usage_pence: float
    export_revenue_pence: float


class TimelinePointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    start: datetime
    load_kwh: float
    solar_kwh: float
    import_kwh: float
    export_kwh: float
    soc_percent: float
    cheap: bool


class ChargePlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    mode: PlanningMode
    start_soc_percent: float
    max_soc_percent: float
    charge_start: datetime
    charge_end: datetime
    charge_rate_kw: float
    taper_rate_kw: float
    taper_from_percent: float
    charge_rate_samples: int
    recommendations: list[RecommendationOut]
    candidates: list[CandidateOut]
    timeline: list[TimelinePointOut]
    start_soc_source: str
    reading_at: datetime | None
    reading_soc_percent: float | None
    lead_in: list[TimelinePointOut]
    load: RangeOut
    solar: RangeOut
    load_method: str
    solar_method: str
    history_days: int
    usage_notes: list[str] = []
    weather: WeatherStoryOut | None = None
    # When this plan locks (stops following the forecast), and when it was kept, if it has.
    locks_at: datetime | None = None
    locked_at: datetime | None = None

    _as_utc = field_validator("locks_at", "locked_at")(_utc)


class PlanLockIn(BaseModel):
    """When plans lock: just before the cheap window opens, or at a set local time."""

    mode: Literal["before_window", "set_time"] = "before_window"
    time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def needs_time(self) -> "PlanLockIn":
        if self.mode == "set_time" and not self.time:
            raise ValueError("choose a time")
        return self


class PlanLockOut(BaseModel):
    mode: Literal["before_window", "set_time"]
    time: str | None  # "21:00", for a set time
    # The next charge night, when its plan locks, and when it was kept if it has been.
    day: date
    locks_at: datetime
    locked_at: datetime | None
    # Why it's kept, once it is: "time" (its lock time came) or "sent" (sent by hand first).
    fixed_by: Literal["time", "sent"] | None = None

    _as_utc = field_validator("locks_at", "locked_at")(_utc)


class ReplayDayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    load_kwh: float
    solar_kwh: float
    soc_before_percent: float
    soc_after_charge_percent: float
    actual_import_kwh: float
    actual_export_kwh: float
    actual_net_cost_pence: float
    simulated_import_kwh: float
    simulated_export_kwh: float
    soc_error_percent: float | None
    best_soc_percent: float
    missed_saving_pence: float
    wasted_export_kwh: float
    shortfall_import_kwh: float
    charge_start: datetime | None

    _charge_start_utc = field_validator("charge_start", mode="after")(_utc)


class ReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: ReplayDayOut
    comments: list[str]


class ReplayPointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    start: datetime
    load_kwh: float
    solar_kwh: float
    import_kwh: float
    export_kwh: float
    soc_percent: float | None
    cheap: bool
    best_soc_percent: float | None
    lead_up: bool

    _start_utc = field_validator("start", mode="after")(_utc)


class InProgressOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    charge_start: datetime
    charge_end: datetime
    scored_after: datetime
    window_finished: bool
    soc_before_percent: float
    soc_peak_percent: float
    soc_after_percent: float
    outcome: str
    grid_only: bool
    latest_reading_at: datetime
    points: list[ReplayPointOut]

    _times_utc = field_validator(
        "charge_start", "charge_end", "scored_after", "latest_reading_at", mode="after"
    )(_utc)


class ReplayDetailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: ReplayDayOut
    comments: list[str]
    points: list[ReplayPointOut]


class ReplayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mode: PlanningMode
    days: list[ReplayDayOut]
    import_error_percent: float | None
    export_error_percent: float | None
    soc_error_percent: float | None
    missed_saving_pence: float
    review: ReviewOut | None
    in_progress: InProgressOut | None


class PeriodOut(BaseModel):
    """One period of the inverter's schedule, in local wall-clock time; `end` is exclusive."""

    start: str
    end: str
    work_mode: str
    charge_to_percent: float | None
    power_w: float | None
    min_soc_percent: float | None


class ControlActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    kind: ControlActionKind
    trigger: ControlTrigger
    status: ControlStatus
    day: date | None
    target_soc_percent: float | None
    message: str
    sent: dict | None
    read_back: dict | None

    _as_utc = field_validator("created_at")(_utc)


class TestStepOut(BaseModel):
    step: int
    label: str
    passed: bool


class DryRunCheckOut(BaseModel):
    name: str
    status: str  # "pass", "fail" or "warn"
    detail: str


class DryRunRequestOut(BaseModel):
    path: str
    body: dict


class DryRunOut(BaseModel):
    """What applying tonight's plan would send, worked out from one read; nothing written."""

    action: "ControlActionOut"
    checks: list[DryRunCheckOut]
    requests: list[DryRunRequestOut]
    proposal: "ProposalOut"


class DryRunVerdictOut(BaseModel):
    """The suggestion judged against what really happened, once the day has been metered."""

    model_config = ConfigDict(from_attributes=True)

    suggested_percent: float
    charged_percent: float
    enough_percent: float
    lost_pence: float
    charged_lost_pence: float
    reserve_at: datetime | None
    peak_import_kwh: float
    verdict: str
    summary: str

    _as_utc = field_validator("reserve_at")(_utc)


class DryRunNightOut(BaseModel):
    """The latest dry run for one charge night, and its morning verdict once there is one."""

    day: date
    at: datetime
    passed: bool
    target_soc_percent: float | None
    message: str
    verdict: DryRunVerdictOut | None = None

    _as_utc = field_validator("at")(_utc)


class TonightSentOut(BaseModel):
    """The latest write of a night's charge to the inverter: by hand, at the last minute or
    automatically."""

    at: datetime
    trigger: ControlTrigger
    status: ControlStatus
    message: str
    target_soc_percent: float | None
    periods: list[PeriodOut]

    _as_utc = field_validator("at")(_utc)


class RecentNightOut(BaseModel):
    """One of the last few charge nights: what was sent, and how it went once metered.

    `rating` is "good" (read back as sent, and about right), "fair" (more or less than needed,
    or read back differently), "poor" (the send failed, or it ran short at the peak rate), or
    None while waiting for the day's readings, or when nothing was sent from the app."""

    day: date
    sent: TonightSentOut | None
    verdict: DryRunVerdictOut | None = None
    rating: Literal["good", "fair", "poor"] | None = None


class TonightOut(BaseModel):
    """The next charge night, as the Automation page shows it until its cheap window ends."""

    day: date
    locks_at: datetime
    # When its plan was kept, and why ("time" or "sent"); None while it follows the forecast.
    locked_at: datetime | None
    fixed_by: Literal["time", "sent"] | None
    # What was sent for it, if anything has been.
    sent: TonightSentOut | None
    # When it will be sent, if not yet: at the lock time, once ("last_minute") or because the
    # automatic apply is on ("auto").
    will_send: Literal["last_minute", "auto"] | None

    _as_utc = field_validator("locks_at", "locked_at")(_utc)


class ControlStatusOut(BaseModel):
    connected: bool
    enabled: bool
    auto_apply: bool
    # Whether this server runs the nightly automatic apply at all.
    auto_apply_available: bool
    # Whether this server lets anything write to an inverter at all (SBP_INVERTER_WRITES).
    writes_allowed: bool
    consented_at: datetime | None
    test_level: int
    test_steps: list[TestStepOut]
    # Trust ladder stage 3: the latest dry run for each charge night, newest first.
    dry_run_nights: list[DryRunNightOut] = []
    dry_run_nights_needed: int = 3
    can_apply: bool
    can_auto_apply: bool
    # The night the user asked to have sent at the last minute, when its plan locks.
    last_minute_day: date | None = None
    # Whether that can be asked for: apply unlocked, and this server runs the automatic apply
    # (which is what sends it) and allows writes.
    can_send_last_minute: bool = False
    has_original: bool
    original_saved_at: datetime | None
    original: list[PeriodOut]
    original_enabled: bool | None
    planner_periods: list[PeriodOut]
    test_periods: list[PeriodOut]
    # When step 6 can check step 5's live charge (a few minutes after it ends, when Fox has
    # its readings), while that's still to come.
    test_live_until: datetime | None = None
    actions: list[ControlActionOut]
    tonight: TonightOut | None = None
    # Trust ladder stage 6: the last few charge nights, newest first, and how many good ones
    # in a row are wanted before automatic apply.
    recent_nights: list[RecentNightOut] = []
    recent_nights_needed: int = 7

    _as_utc = field_validator("consented_at", "original_saved_at", "test_live_until")(_utc)


class ControlSettingsIn(BaseModel):
    enabled: bool
    auto_apply: bool = False
    # Must be true to turn control on: the user has read what it does.
    accept: bool = False


class ApiCallOut(BaseModel):
    method: str
    path: str
    body: dict
    # What the call does, in plain words.
    purpose: str
    # Whether it changes the inverter.
    writes: bool


class ProposalOut(BaseModel):
    day: date
    mode: PlanningMode
    planned_soc_percent: float
    charge_kwh: float
    start: datetime | None
    stop: datetime | None
    hold_start: datetime | None
    hold_stop: datetime | None
    discharge_start: datetime | None
    discharge_stop: datetime | None
    discharge_soc_percent: float | None
    discharge_power_w: float | None
    target_soc_percent: float | None
    power_w: float | None
    min_soc_on_grid: float | None
    schedule_enabled: bool
    max_periods: int
    current: list[PeriodOut]
    added: list[PeriodOut]
    removed: list[PeriodOut]
    after: list[PeriodOut]
    # Copies of Fox's all-day default for the times no other period covers (D13).
    filled: list[PeriodOut] = []
    # Exactly what would be sent to Fox ESS.
    request: dict
    # Every call Apply would make, in order, for the user to authorise.
    calls: list[ApiCallOut]
    notes: list[str]
    fingerprint: str


class ApplyIn(BaseModel):
    # From the preview, so what is written is what was shown.
    fingerprint: str
    start_soc_percent: float | None = Field(default=None, ge=0, le=100)


class LiveCheckOut(BaseModel):
    """Whether the live charge test (step 5) can be done now, and if not, why."""

    ready: bool
    message: str | None = None


class TestStepIn(BaseModel):
    step: int = Field(ge=1, le=6)
    # Step 5 starts a real charge from the grid: the user must allow it.
    allow_charge: bool = False


class UsageExpectationIn(BaseModel):
    """How a day's usage is expected to go. Normal with no car charge clears the day."""

    level: UsageLevel = UsageLevel.normal
    car_kwh: float | None = Field(default=None, ge=0, le=150)


class UsageRangeIn(BaseModel):
    """One level for every day from `start` to `end` inclusive, such as a holiday."""

    start: date
    end: date
    level: UsageLevel

    @model_validator(mode="after")
    def ordered(self) -> "UsageRangeIn":
        if self.end < self.start:
            raise ValueError("end is before start")
        if (self.end - self.start).days > 366:
            raise ValueError("a range can cover at most a year")
        return self


class UsageExpectationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    level: UsageLevel
    car_kwh: float | None


class UsageProfileOut(BaseModel):
    """The home's figures behind the options; `learned` false means fixed allowances."""

    base_daily_kwh: float | None
    low_factor: float
    high_factor: float
    learned: bool


class UsageExpectationsOut(BaseModel):
    days: list[UsageExpectationOut]
    profile: UsageProfileOut
    has_heat_pump: bool
    has_electric_car: bool
    car_charger_kw: float


# DryRunOut refers to ProposalOut, defined after it.
DryRunOut.model_rebuild()
