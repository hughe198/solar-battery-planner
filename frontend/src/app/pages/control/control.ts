import { DatePipe, DecimalPipe, JsonPipe } from '@angular/common';
import { Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { EMPTY, Observable, switchMap } from 'rxjs';
import { ControlService } from '../../core/control.service';
import { errorMessage } from '../../core/errors';
import {
  ControlAction,
  ControlActionKind,
  ControlProposal,
  ControlStatus,
  DryRun,
  DryRunNight,
  DryRunVerdict,
  InverterControl,
  PlanLock,
  PlanLockMode,
  RecentNight,
  SchedulePeriod,
  Tonight,
  TonightSent,
} from '../../core/models';
import { MODE_LABELS, PlanService } from '../../core/plan.service';
import { SystemService } from '../../core/system.service';

/** What each test step does, shown before the user runs it. */
export const STEP_DETAILS: Record<number, string> = {
  1: 'Reads your schedule from Fox ESS and saves it as the starting point. Nothing is written.',
  2: 'Writes your schedule back exactly as it was read, then reads it again. Nothing should change.',
  3: 'Adds a 10-minute force charge at 500 W, at least 3 hours away so it never runs, and reads it back. Check it appears in the Fox app.',
  4: 'Removes the test period and checks your schedule matches step 1 exactly.',
  5: 'Once you allow it, adds a real 10-minute force charge at 500 W starting in about 5 minutes. Watch the battery charge in the Fox app, and stop when it ends. Not run when the battery is 95% or fuller.',
  6: "A few minutes after the live charge ends, checks Fox's readings that the battery charged from the grid, then removes it and checks your schedule matches step 1 again. Passes only if the charge was seen, and passing unlocks applying the plan.",
};

/** How tonight's charge reaches the inverter. */
export type SendRoute = 'now' | 'once' | 'nightly';

const STATUS_LABELS: Record<ControlStatus, string> = {
  ok: 'Done',
  mismatch: 'Written, but read back differently',
  failed: 'Failed',
  skipped: 'Nothing to do',
};

const KIND_LABELS: Record<ControlActionKind, string> = {
  opt_in: 'Turned on',
  opt_out: 'Turned off',
  apply: 'Apply plan',
  clear: 'Remove periods',
  restore: 'Restore',
  test: 'Write test',
  dry_run: 'Dry run',
};

@Component({
  selector: 'app-control',
  imports: [DatePipe, DecimalPipe, JsonPipe, RouterLink],
  templateUrl: './control.html',
})
export class Control implements OnInit {
  private readonly control = inject(ControlService);
  private readonly plans = inject(PlanService);
  private readonly destroyRef = inject(DestroyRef);
  readonly system = toSignal(inject(SystemService).get());

  readonly status = signal<InverterControl | null>(null);
  readonly proposal = signal<ControlProposal | null>(null);
  readonly dryRun = signal<DryRun | null>(null);
  /** Charge nights with a dry run that passed, out of those needed. */
  readonly nightsPassed = computed(
    () => (this.status()?.dry_run_nights ?? []).filter((n) => n.passed).length,
  );
  readonly checkLabels = { pass: 'Pass', warn: 'Note', fail: 'FAIL' } as const;
  /** Oldest first, one slot per night needed (more once extra nights have been run). */
  readonly nightSlots = computed<(DryRunNight | null)[]>(() => {
    const s = this.status();
    if (!s) return [];
    const run = [...(s.dry_run_nights ?? [])].reverse();
    const slots = Math.max(s.dry_run_nights_needed ?? 3, run.length);
    return Array.from({ length: slots }, (_, i) => run[i] ?? null);
  });
  readonly last = signal<ControlAction | null>(null);
  readonly busy = signal(false);
  /** Why the live charge test can't be done now (the battery has no room for it). */
  readonly liveWarning = signal<string | null>(null);
  readonly error = signal<string | null>(null);
  readonly accepted = signal(false);
  /** The user has read the calls in the current preview and authorised them. */
  readonly authorised = signal(false);
  readonly writeCount = computed(() => this.proposal()?.calls.filter((c) => c.writes).length ?? 0);
  readonly modeLabels = MODE_LABELS;
  readonly stepDetails = STEP_DETAILS;
  readonly statusLabels = STATUS_LABELS;
  readonly kindLabels = KIND_LABELS;

  /** The step to run next; step 6 is offered whenever a live test period may be left. */
  readonly nextStep = computed(() => {
    const s = this.status();
    if (!s) return null;
    if (s.test_level >= 6) return null;
    // After step 5, step 6 checks the live charge; if it wasn't seen, step 5 runs again.
    if (s.test_level === 5) return s.test_periods.length ? 6 : 5;
    return s.test_level + 1;
  });
  readonly testDone = computed(() => (this.status()?.test_level ?? 0) >= 6);
  /** Now, ticking, so the removal step unlocks when the live charge ends. */
  private readonly clock = signal(Date.now());
  /** When step 6 can check step 5's live charge, while that's still to come. */
  readonly liveUntil = computed(() => {
    const until = this.status()?.test_live_until;
    return until && new Date(until).getTime() > this.clock() ? until : null;
  });

  /** When the plan locks, as saved, and the choice being edited. */
  readonly lock = signal<PlanLock | null>(null);
  readonly lockMode = signal<PlanLockMode>('before_window');
  readonly lockTime = signal('21:00');
  readonly lockChanged = computed(() => {
    const l = this.lock();
    if (!l) return false;
    if (this.lockMode() !== l.mode) return true;
    return l.mode === 'set_time' && this.lockTime() !== l.time;
  });
  /** "23:20" or "21:00 Wednesday": when the next plan locks (or locked). */
  readonly lockAt = computed(() => {
    const l = this.lock();
    return l ? this.when(l.locked_at ?? l.locks_at) : '';
  });
  /** The user has authorised one send at the last minute. */
  readonly lastMinuteAuthorised = signal(false);

  /** How tonight's charge is sent, as picked; until then, what's already arranged. */
  readonly route = signal<SendRoute | null>(null);
  readonly chosenRoute = computed<SendRoute>(() => {
    const picked = this.route();
    if (picked) return picked;
    const s = this.status();
    if (s?.auto_apply) return 'nightly';
    if (s?.tonight?.will_send === 'last_minute') return 'once';
    return 'now';
  });
  /** Good nights among the recent ones, towards the week wanted before automatic apply. */
  readonly goodNights = computed(
    () => (this.status()?.recent_nights ?? []).filter((n) => n.rating === 'good').length,
  );
  /** Oldest first, as the dry-run nights are listed. */
  readonly recentNights = computed(() => [...(this.status()?.recent_nights ?? [])].reverse());

  /** The line under a recent night when there's no verdict to colour it. */
  nightNote(n: RecentNight, tonight: string | undefined): string {
    if (!n.sent) {
      return n.day === tonight ? 'Not sent yet.' : 'Not sent from the app.';
    }
    if (n.sent.status === 'failed') return 'The send failed: see the log below.';
    return n.day === tonight
      ? 'Tonight. Its verdict comes once the next day has been metered.'
      : "Verdict: waiting for the day's readings.";
  }

  /** Whether tonight's plan was fixed by sending it and can still be let go. */
  readonly canRelease = computed(() => {
    const t = this.status()?.tonight;
    return !!t && t.fixed_by === 'sent' && new Date(t.locks_at).getTime() > Date.now();
  });

  /** "Sent by hand at 18:06" and how it went, for the night's sent card. */
  sentLine(sent: TonightSent): string {
    const how = sent.trigger === 'manual' ? 'Sent by hand' : 'Sent automatically';
    const result: Record<ControlStatus, string> = {
      ok: 'and read back as written.',
      mismatch: 'but read back differently: see the log below.',
      failed: 'but it failed: see the log below, and check the Fox app.',
      skipped: '',
    };
    return `${how} at ${this.when(sent.at)}, ${result[sent.status]}`;
  }

  /** Whether the plan still moves, for the night's card. */
  fixedLine(t: Tonight): string {
    if (t.fixed_by === 'sent') {
      return "Tonight's plan is fixed at what was sent, so Tonight and Home show the same.";
    }
    if (t.fixed_by === 'time') {
      return `Tonight's plan locked at ${this.when(t.locked_at ?? t.locks_at)}.`;
    }
    return (
      "Tonight's plan follows the forecast again until it's fixed at " +
      `${this.when(t.locks_at)}; your inverter keeps what was sent until a new plan is sent.`
    );
  }

  releaseFixed(): void {
    this.run(this.control.releaseFixed(), (s) => {
      this.status.set(s);
      this.proposal.set(null);
      this.loadLock();
    });
  }

  ngOnInit(): void {
    this.refresh();
    this.loadLock();
    const tick = setInterval(() => this.clock.set(Date.now()), 5000);
    this.destroyRef.onDestroy(() => clearInterval(tick));
  }

  private loadLock(): void {
    this.plans.lock().subscribe({
      next: (l) => this.showLock(l),
      error: () => this.lock.set(null), // no system yet: nothing to lock
    });
  }

  private showLock(l: PlanLock): void {
    this.lock.set(l);
    this.lockMode.set(l.mode);
    if (l.time) this.lockTime.set(l.time);
  }

  saveLock(): void {
    const mode = this.lockMode();
    this.run(this.plans.setLock(mode, mode === 'set_time' ? this.lockTime() : null), (l) =>
      this.showLock(l),
    );
  }

  sendLastMinute(): void {
    if (!this.lastMinuteAuthorised()) return;
    this.lastMinuteAuthorised.set(false);
    this.run(this.control.sendLastMinute(), (s) => {
      this.status.set(s);
      this.loadLock();
    });
  }

  cancelLastMinute(): void {
    this.run(this.control.cancelLastMinute(), (s) => this.status.set(s));
  }

  /** Why "send at the last minute" isn't available, or null when it is. */
  lastMinuteBlocked(s: InverterControl): string | null {
    if (s.can_send_last_minute) return null;
    if (!s.can_apply) return this.applyLocked(s);
    if (!s.writes_allowed) return 'Writes to inverters are switched off on this server.';
    return (
      "This server doesn't run the automatic apply (SBP_AUTO_APPLY), which is what sends it " +
      'at the last minute. Use Authorise and send instead.'
    );
  }

  /** Why applying the plan is locked by the write test. */
  applyLocked(s: InverterControl): string {
    if (s.test_level >= 6 && s.test_periods.length) {
      return 'Remove the test period on your inverter to unlock this.';
    }
    return 'Pass the write test up to step 6 to unlock this.';
  }

  /** "23:20" today, otherwise "23:20 Wednesday", in the system's time zone. */
  when(iso: string): string {
    const zone = this.system()?.timezone;
    const day = (t: number) =>
      new Intl.DateTimeFormat('en-CA', { dateStyle: 'short', timeZone: zone }).format(t);
    const time = this.localTime(iso);
    if (day(new Date(iso).getTime()) === day(Date.now())) return time;
    const weekday = new Intl.DateTimeFormat('en-GB', { weekday: 'long', timeZone: zone });
    return `${time} ${weekday.format(new Date(iso))}`;
  }

  refresh(): void {
    this.control.status().subscribe({
      next: (s) => this.status.set(s),
      error: (err) => this.error.set(errorMessage(err)),
    });
  }

  private run<T>(call: Observable<T>, done: (value: T) => void): void {
    this.busy.set(true);
    this.error.set(null);
    call.subscribe({
      next: (value) => {
        done(value);
        this.busy.set(false);
      },
      error: (err) => {
        this.error.set(errorMessage(err));
        this.busy.set(false);
      },
      complete: () => this.busy.set(false), // also when nothing was sent
    });
  }

  private afterWrite = (action: ControlAction): void => {
    this.last.set(action);
    this.proposal.set(null);
    this.refresh();
    // A send by hand fixes tonight's plan.
    this.loadLock();
  };

  turnOn(): void {
    this.run(this.control.update({ enabled: true, accept: true }), (s) => this.status.set(s));
  }

  turnOff(): void {
    if (!confirm('Turn inverter control off? Your inverter is left as it is now.')) return;
    this.run(this.control.update({ enabled: false }), (s) => {
      this.status.set(s);
      this.proposal.set(null);
    });
  }

  setAutoApply(on: boolean): void {
    this.run(this.control.update({ enabled: true, auto_apply: on }), (s) => this.status.set(s));
  }

  runStep(step: number): void {
    if (step !== 5) {
      this.run(this.control.testStep(step), this.afterWrite);
      return;
    }
    // The live charge: first check the battery has room for it, warning if not, then ask the
    // user to allow it.
    this.liveWarning.set(null);
    const live = this.control.liveCheck().pipe(
      switchMap((check) => {
        if (!check.ready) {
          this.liveWarning.set(check.message);
          return EMPTY;
        }
        const allowed = confirm(
          'Allow a real 10-minute charge from the grid at 500 W, starting in about 5 minutes? ' +
            "Watch it in the Fox app. Step 6 then checks Fox's readings that the battery charged.",
        );
        return allowed ? this.control.testStep(5, true) : EMPTY;
      }),
    );
    this.run(live, this.afterWrite);
  }

  /** Back to step 1, e.g. after a step failed partway. Writes nothing to the inverter. */
  resetTest(): void {
    if (
      !confirm(
        'Start the write test again from step 1? Applying the plan locks until step 6 passes ' +
          'again, and any automatic send is turned off. Nothing is written to your inverter.',
      )
    ) {
      return;
    }
    this.run(this.control.resetTest(), (s) => this.status.set(s));
  }

  /** Trust ladder stage 3: one read, nothing written, logged for tonight's charge. */
  runDryRun(): void {
    this.run(this.control.dryRun(), (d) => {
      this.dryRun.set(d);
      this.refresh();
    });
  }

  verdictLabel(verdict: DryRunVerdict['verdict']): string {
    return verdict.charAt(0).toUpperCase() + verdict.slice(1);
  }

  /** Reuses the calendar's colours: about right is good, either way off is fair. */
  verdictClass(verdict: DryRunVerdict['verdict']): string {
    return verdict === 'about right' ? 'rating-good' : 'rating-fair';
  }

  /** "Fri 6 Nov" for a charge night. */
  nightLabel(day: string): string {
    return new Intl.DateTimeFormat('en-GB', {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      timeZone: 'UTC',
    }).format(new Date(`${day}T00:00:00Z`));
  }

  loadPreview(): void {
    this.authorised.set(false);
    this.run(this.control.preview(), (p) => this.proposal.set(p));
  }

  apply(p: ControlProposal): void {
    if (!this.authorised()) return;
    this.authorised.set(false);
    this.run(this.control.apply(p.fingerprint), this.afterWrite);
  }

  clear(): void {
    if (!confirm("Remove the planner's charge and test periods from your inverter?")) return;
    this.run(this.control.clear(), this.afterWrite);
  }

  restore(): void {
    if (!confirm('Put back your own schedule and turn off the nightly apply?')) return;
    this.run(this.control.restore(), this.afterWrite);
  }

  /** "Planner's charge" for the planner's forced stages, "Self-use" for the rest of the day the
   * planner writes, or "Kept" for a period already on the inverter exactly so. */
  changeOf(period: SchedulePeriod, p: ControlProposal): string {
    const same = (a: SchedulePeriod) => a.start === period.start && a.end === period.end;
    if (p.added.some(same)) return "Planner's charge";
    return (p.filled ?? []).some(same) ? 'Self-use' : 'Kept';
  }

  /** "HH:MM" in the system's time zone. */
  localTime(iso: string | null): string {
    if (!iso) return '–';
    return new Intl.DateTimeFormat('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
      timeZone: this.system()?.timezone,
    }).format(new Date(iso));
  }
}
