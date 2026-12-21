import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { ControlProposal, InverterControl, RecentNight } from '../../core/models';
import { Control } from './control';

const STEPS = [1, 2, 3, 4, 5, 6].map((step) => ({ step, label: `Step ${step}`, passed: false }));

const OFF: InverterControl = {
  connected: true,
  enabled: false,
  auto_apply: false,
  auto_apply_available: false,
  writes_allowed: true,
  consented_at: null,
  test_level: 0,
  test_steps: STEPS,
  dry_run_nights: [],
  dry_run_nights_needed: 3,
  can_apply: false,
  can_auto_apply: false,
  has_original: false,
  original_saved_at: null,
  original: [],
  original_enabled: null,
  planner_periods: [],
  test_periods: [],
  actions: [],
};

const PROPOSAL: ControlProposal = {
  day: '2026-11-01',
  mode: 'maximise_own_usage',
  planned_soc_percent: 63.4,
  charge_kwh: 4.2,
  start: '2026-11-01T02:10:00Z',
  stop: '2026-11-01T05:30:00Z',
  hold_start: '2026-10-31T23:30:00Z',
  hold_stop: '2026-11-01T02:10:00Z',
  discharge_start: '2026-10-31T22:30:00Z',
  discharge_stop: '2026-10-31T23:30:00Z',
  discharge_soc_percent: 10,
  discharge_power_w: 5000,
  target_soc_percent: 64,
  power_w: 3600,
  min_soc_on_grid: 10,
  schedule_enabled: true,
  max_periods: 8,
  current: [],
  added: [
    {
      start: '02:10',
      end: '05:30',
      work_mode: 'ForceCharge',
      charge_to_percent: 64,
      power_w: 3600,
      min_soc_percent: 10,
    },
  ],
  removed: [],
  after: [
    {
      start: '02:10',
      end: '05:30',
      work_mode: 'ForceCharge',
      charge_to_percent: 64,
      power_w: 3600,
      min_soc_percent: 10,
    },
    {
      start: '05:30',
      end: '00:00',
      work_mode: 'SelfUse',
      charge_to_percent: null,
      power_w: null,
      min_soc_percent: 10,
    },
  ],
  filled: [
    {
      start: '05:30',
      end: '00:00',
      work_mode: 'SelfUse',
      charge_to_percent: null,
      power_w: null,
      min_soc_percent: 10,
    },
  ],
  request: { deviceSN: 'INV1', isDefault: false, groups: [] },
  calls: [
    {
      method: 'POST',
      path: '/op/v3/device/scheduler/get',
      body: { deviceSN: 'INV1' },
      purpose: 'Read your schedule again, and stop if it has changed since this preview.',
      writes: false,
    },
    {
      method: 'POST',
      path: '/op/v3/device/scheduler/enable',
      body: { deviceSN: 'INV1', isDefault: false, groups: [] },
      purpose: "Replace your inverter's schedule with the 1 period shown above.",
      writes: true,
    },
    {
      method: 'POST',
      path: '/op/v3/device/scheduler/get',
      body: { deviceSN: 'INV1' },
      purpose: 'Read the schedule back and check it matches what was sent.',
      writes: false,
    },
  ],
  notes: ['Fox schedules repeat every day'],
  fingerprint: 'abc123',
};

describe('Control', () => {
  let http: HttpTestingController;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [Control],
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  function render(status: InverterControl) {
    const fixture = TestBed.createComponent(Control);
    fixture.detectChanges();
    http.expectOne('/api/system').flush({ timezone: 'UTC' });
    http.expectOne('/api/control').flush(status);
    fixture.detectChanges();
    return fixture;
  }

  it('is off until the user confirms they understand it changes the inverter', () => {
    const fixture = render(OFF);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('change');
    const button = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Turn on'),
    )!;
    expect(button.disabled).toBe(true);
    (el.querySelector('input[type=checkbox]') as HTMLInputElement).click();
    fixture.detectChanges();
    expect(button.disabled).toBe(false);
    button.click();
    const req = http.expectOne('/api/control');
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toEqual({ enabled: true, accept: true });
  });

  it('runs the write test in order and keeps apply locked until step 6', () => {
    const fixture = render({ ...OFF, enabled: true, test_level: 1 });
    const el = fixture.nativeElement as HTMLElement;
    const run = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Run step'),
    )!;
    expect(run.textContent).toContain('Run step 2');
    run.click();
    const req = http.expectOne('/api/control/test');
    expect(req.request.body).toEqual({ step: 2 });

    fixture.componentInstance.proposal.set(PROPOSAL);
    fixture.detectChanges();
    const apply = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Authorise and send'),
    )!;
    expect(apply.disabled).toBe(true);
    expect(el.textContent).toContain('Pass the write test up to step 6');
  });

  it('starts the write test again once confirmed, but not while a test period is on', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const fixture = render({ ...OFF, enabled: true, test_level: 2, writes_allowed: false });
    const el = fixture.nativeElement as HTMLElement;
    const again = () =>
      Array.from(el.querySelectorAll('button')).find((b) =>
        b.textContent?.includes('Start the test again'),
      )!;
    // It writes nothing, so it works with writes switched off.
    expect(again().disabled).toBe(false);
    again().click();
    expect(confirm).toHaveBeenCalled();
    http
      .expectOne((r) => r.url === '/api/control/test/reset' && r.method === 'POST')
      .flush({ ...OFF, enabled: true, test_level: 0 });
    fixture.detectChanges();
    expect(el.textContent).toContain('Run step 1');
    expect(again()).toBeUndefined(); // nothing to start again

    fixture.componentInstance.status.set({
      ...OFF,
      enabled: true,
      test_level: 3,
      test_periods: [
        {
          start: '05:05',
          end: '05:15',
          work_mode: 'ForceCharge',
          charge_to_percent: 100,
          power_w: 500,
          min_soc_percent: 10,
        },
      ],
    });
    fixture.detectChanges();
    expect(again().disabled).toBe(true);
  });

  it('waits for the live test charge to finish before removing it', () => {
    const live = {
      start: '16:05',
      end: '16:15',
      work_mode: 'ForceCharge',
      charge_to_percent: 100,
      power_w: 500,
      min_soc_percent: 10,
    };
    const until = new Date(Date.now() + 8 * 60_000).toISOString();
    const fixture = render({
      ...OFF,
      enabled: true,
      test_level: 5,
      test_periods: [live],
      test_live_until: until,
    });
    const el = fixture.nativeElement as HTMLElement;
    const run = () =>
      Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes('Run step'))!;
    expect(el.textContent).not.toContain('Optional');
    expect(run().textContent).toContain('Run step 6');
    expect(run().disabled).toBe(true);
    expect(el.textContent).toContain('The live test charge is on');
    // Apply stays locked until step 6 has seen it charge.
    expect(fixture.componentInstance.applyLocked(fixture.componentInstance.status()!)).toContain(
      'up to step 6',
    );

    // Once it has finished the server stops reporting it, and step 6 can run.
    fixture.componentInstance.status.set({
      ...OFF,
      enabled: true,
      test_level: 5,
      test_periods: [live],
    });
    fixture.detectChanges();
    expect(run().disabled).toBe(false);
    expect(el.textContent).not.toContain('The live test charge is on');
  });

  it('warns when the battery has no room, and runs the live charge only once allowed', () => {
    const confirm = vi.spyOn(window, 'confirm');
    // Step 6 found no charge and removed the period: the test is back at step 5.
    const fixture = render({ ...OFF, enabled: true, test_level: 5 });
    const el = fixture.nativeElement as HTMLElement;
    const run = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('run step 5'),
    )!;
    expect(run.textContent).toContain('Allow the live charge');
    expect(el.textContent).toContain("wasn't seen charging your battery");

    // A full battery: the user is warned, and isn't asked to allow a charge.
    run.click();
    http
      .expectOne('/api/control/test/live-check')
      .flush({ ready: false, message: "Your battery is at 97%. The test can't be done now." });
    fixture.detectChanges();
    expect(confirm).not.toHaveBeenCalled();
    expect(el.textContent).toContain("The test can't be done now");
    expect(run.disabled).toBe(false);

    confirm.mockReturnValue(false);
    run.click();
    http.expectOne('/api/control/test/live-check').flush({ ready: true, message: null });
    fixture.detectChanges();
    expect(confirm).toHaveBeenCalled();
    http.expectNone('/api/control/test');
    expect(el.textContent).not.toContain("The test can't be done now");

    confirm.mockReturnValue(true);
    run.click();
    http.expectOne('/api/control/test/live-check').flush({ ready: true, message: null });
    const req = http.expectOne('/api/control/test');
    expect(req.request.body).toEqual({ step: 5, allow_charge: true });
  });

  it('only lets the read-only step run while the server blocks writes', () => {
    const fixture = render({ ...OFF, enabled: true, test_level: 1, writes_allowed: false });
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('Writes to inverters are switched off on this server');
    const buttons = Array.from(el.querySelectorAll('button'));
    const named = (text: string) => buttons.find((b) => b.textContent?.includes(text))!;
    expect(named('Run step 2').disabled).toBe(true);
    expect(named('Remove planner periods').disabled).toBe(true);
    expect(named('Preview').disabled).toBe(false);
  });

  it('runs dry runs with writes off and ticks off each night', () => {
    const night = {
      day: '2026-11-06',
      at: '2026-11-05T18:00:00Z',
      passed: true,
      target_soc_percent: 65,
      message: 'Dry run for Fri 06 Nov: hold 02:00–03:30. 9 checks passed, 2 notes.',
      verdict: null,
    };
    const judged = {
      ...night,
      day: '2026-11-05',
      verdict: {
        suggested_percent: 65,
        charged_percent: 67,
        enough_percent: 60,
        lost_pence: 0.4,
        charged_lost_pence: 0.2,
        reserve_at: '2026-11-05T21:30:00Z',
        peak_import_kwh: 0,
        verdict: 'about right' as const,
        summary: 'Suggested 65%; the battery was charged to 67%. Verdict: about right.',
      },
    };
    const fixture = render({
      ...OFF,
      enabled: true,
      test_level: 4,
      writes_allowed: false,
      dry_run_nights: [night, judged],
    });
    const el = fixture.nativeElement as HTMLElement;
    const section = Array.from(el.querySelectorAll('section')).find((s) =>
      s.textContent?.includes('Three nights of dry runs'),
    )!;
    const nights = Array.from(section.querySelectorAll('li'));
    expect(nights.length).toBe(3);
    // Oldest first: the judged night, then tonight's, waiting for its readings.
    expect(nights[0].classList).toContain('passed');
    expect(nights[0].textContent).toContain('Thu 5 Nov');
    expect(nights[0].querySelector('.night-verdict.rating-good')?.textContent).toContain(
      'About right',
    );
    expect(nights[1].textContent).toContain('Fri 6 Nov');
    expect(nights[1].textContent).toContain('waiting for the next day');
    expect(nights[2].textContent).toContain('Not run yet');
    const run = Array.from(section.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Run tonight'),
    )!;
    expect(run.disabled).toBe(false); // reads only, so writes off doesn't block it
    run.click();
    const req = http.expectOne('/api/control/dry-run');
    expect(req.request.method).toBe('POST');
    req.flush({
      action: { ...night, id: 9, kind: 'dry_run', status: 'ok' },
      checks: [{ name: 'Values within the inverter’s ranges', status: 'pass', detail: 'ok' }],
      requests: [{ path: '/op/v3/device/scheduler/enable', body: {} }],
      proposal: PROPOSAL,
    });
    http
      .expectOne('/api/control')
      .flush({ ...OFF, enabled: true, test_level: 4, dry_run_nights: [night] });
    fixture.detectChanges();
    expect(el.textContent).toContain('Values within the inverter’s ranges');
    expect(el.textContent).toContain('1 request would be sent');
  });

  it('lists every call and sends nothing until the user authorises them', () => {
    const fixture = render({ ...OFF, enabled: true, test_level: 6, can_apply: true });
    fixture.componentInstance.loadPreview();
    http.expectOne('/api/control/preview').flush(PROPOSAL);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const calls = Array.from(el.querySelectorAll('ol.api-calls > li'));
    expect(calls.length).toBe(3);
    expect(calls[1].textContent).toContain('Changes inverter');
    expect(calls[1].textContent).toContain('/op/v3/device/scheduler/enable');
    expect(calls[0].textContent).toContain('Read only');
    expect(el.textContent).toContain('1 of them changes your inverter');
    const send = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Authorise and send'),
    )!;
    expect(send.disabled).toBe(true);
    send.click();
    http.expectNone('/api/control/apply');
  });

  it('says so when nothing would change the inverter', () => {
    const fixture = render({ ...OFF, enabled: true, test_level: 6, can_apply: true });
    fixture.componentInstance.loadPreview();
    http.expectOne('/api/control/preview').flush({ ...PROPOSAL, calls: [PROPOSAL.calls[0]] });
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('no call would change your inverter');
    expect(el.querySelector('ol.api-calls')).toBeNull();
  });

  it('applies exactly the previewed schedule once authorised', () => {
    const fixture = render({ ...OFF, enabled: true, test_level: 6, can_apply: true });
    fixture.componentInstance.loadPreview();
    http.expectOne('/api/control/preview').flush(PROPOSAL);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('64%');
    expect(el.textContent).toContain('02:10');
    expect(el.textContent).toContain('force discharge to 10%');
    expect(el.textContent).toContain("Planner's charge");
    // The rest of the day, which the planner writes as self-use.
    expect(el.textContent).toContain('Self-use');
    const apply = Array.from(el.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Authorise and send'),
    )!;
    const authorise = Array.from(el.querySelectorAll('input[type=checkbox]')).find((i) =>
      i.parentElement?.textContent?.includes('authorise them'),
    ) as HTMLInputElement;
    authorise.click();
    fixture.detectChanges();
    expect(apply.disabled).toBe(false);
    apply.click();
    const req = http.expectOne('/api/control/apply');
    expect(req.request.body).toEqual({ fingerprint: 'abc123', start_soc_percent: null });
  });
  const LOCK = {
    mode: 'before_window' as const,
    time: null,
    day: '2026-11-11',
    locks_at: '2026-11-10T23:20:00Z',
    locked_at: null,
  };

  function named(el: HTMLElement, text: string) {
    return Array.from(el.querySelectorAll('button')).find((b) => b.textContent?.includes(text))!;
  }

  /** Picks how tonight's charge is sent: 0 now, 1 once when fixed, 2 every night. */
  function route(fixture: { detectChanges(): void; nativeElement: unknown }, n: number) {
    const el = fixture.nativeElement as HTMLElement;
    el.querySelectorAll<HTMLInputElement>('input[name=send-route]')[n].click();
    fixture.detectChanges();
  }

  const READY: InverterControl = { ...OFF, enabled: true, test_level: 6, can_apply: true };
  const TONIGHT = {
    day: '2026-11-11',
    locks_at: '2026-11-10T23:20:00Z',
    locked_at: null,
    fixed_by: null,
    sent: null,
    will_send: null,
  };

  it('says when the plan is fixed and saves a set time, beside the sends that use it', () => {
    const fixture = render({ ...READY, tonight: TONIGHT });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    // Sending by hand doesn't wait for it, so it isn't shown then.
    expect(el.querySelector('input[name=lock-mode]')).toBeNull();
    route(fixture, 1);
    expect(el.textContent).toContain('When the plan is fixed');
    expect(el.textContent).toContain('locks at');
    expect(el.textContent).toContain('23:20');
    const save = named(el, 'Save');
    expect(save.disabled).toBe(true);
    const radios = el.querySelectorAll<HTMLInputElement>('input[name=lock-mode]');
    radios[1].click();
    const time = el.querySelector<HTMLInputElement>('input[type=time]')!;
    time.value = '21:30';
    time.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(save.disabled).toBe(false);
    save.click();
    const req = http.expectOne('/api/plan/lock');
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toEqual({ mode: 'set_time', time: '21:30' });
  });

  it('sends at the last minute only once authorised, and can cancel', () => {
    const fixture = render({ ...READY, can_send_last_minute: true, tonight: TONIGHT });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    route(fixture, 1);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('Not sent yet');
    const send = named(el, 'Send at the last minute');
    expect(send.disabled).toBe(true);
    const box = Array.from(el.querySelectorAll<HTMLLabelElement>('label')).find((l) =>
      l.textContent?.includes('when it locks'),
    )!;
    box.querySelector('input')!.click();
    fixture.detectChanges();
    expect(send.disabled).toBe(false);
    send.click();
    const req = http.expectOne('/api/control/last-minute');
    expect(req.request.method).toBe('POST');
    req.flush({
      ...READY,
      can_send_last_minute: true,
      last_minute_day: '2026-11-11',
      tonight: { ...TONIGHT, will_send: 'last_minute' },
    });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    expect(el.textContent).toContain('Will be sent at 23:20');
    expect(el.textContent).toContain('once, at the last minute');
    named(el, "Don't send it").click();
    expect(http.expectOne('/api/control/last-minute').request.method).toBe('DELETE');
  });

  it('explains why sending at the last minute needs the automatic apply on the server', () => {
    const fixture = render({ ...READY, tonight: TONIGHT });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    route(fixture, 1);
    const el = fixture.nativeElement as HTMLElement;
    expect(named(el, 'Send at the last minute').disabled).toBe(true);
    expect(el.textContent).toContain("doesn't run the automatic apply");
  });

  it('keeps showing what was sent tonight, and can let the plan follow the forecast again', () => {
    const sent = {
      ...TONIGHT,
      locks_at: '2099-01-01T01:50:00Z', // still to come, so the plan can be let go
      locked_at: '2026-11-10T18:06:00Z',
      fixed_by: 'sent' as const,
      sent: {
        at: '2026-11-10T18:06:00Z',
        trigger: 'manual' as const,
        status: 'ok' as const,
        message: 'Hold 02:00–03:00; force charge to 89% 03:00–05:00 written and read back.',
        target_soc_percent: 89,
        periods: [
          {
            start: '00:00',
            end: '02:00',
            work_mode: 'SelfUse',
            charge_to_percent: null,
            power_w: null,
            min_soc_percent: 10,
          },
          {
            start: '03:00',
            end: '05:00',
            work_mode: 'ForceCharge',
            charge_to_percent: 89,
            power_w: 12000,
            min_soc_percent: 10,
          },
        ],
      },
    };
    const fixture = render({ ...READY, tonight: sent });
    http.expectOne('/api/plan/lock').flush({ ...LOCK, fixed_by: 'sent' });
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const card = el.querySelector('.sent-charge')!;
    expect(card.textContent).toContain('Sent by hand at 18:06');
    expect(card.textContent).toContain('read back as written');
    expect(card.textContent).toContain('fixed at what was sent');
    expect(card.querySelectorAll('tbody tr').length).toBe(2);
    expect(card.textContent).toContain('89');
    named(el, 'Make a fresh plan').click();
    expect(http.expectOne('/api/control/fixed').request.method).toBe('DELETE');
  });

  it('opens on how the charge is already arranged to be sent', () => {
    const fixture = render({
      ...READY,
      auto_apply: true,
      tonight: { ...TONIGHT, will_send: 'auto' },
    });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const radios = el.querySelectorAll<HTMLInputElement>('input[name=send-route]');
    expect(radios[2].checked).toBe(true);
    expect(el.textContent).toContain('by the nightly apply');
  });

  it('lists the last seven nights coloured by how each went', () => {
    const verdict = (says: 'about right' | 'too little', peak = 0) => ({
      suggested_percent: 80,
      charged_percent: 80,
      enough_percent: 60,
      lost_pence: says === 'about right' ? 0 : 9,
      charged_lost_pence: 0,
      reserve_at: null,
      peak_import_kwh: peak,
      verdict: says,
      summary: `Verdict: ${says}.`,
    });
    const sent = (status: 'ok' | 'failed') => ({
      at: '2026-11-09T18:06:00Z',
      trigger: 'manual' as const,
      status,
      message: 'Written.',
      target_soc_percent: 89,
      periods: [],
    });
    const nights = [
      { day: '2026-11-11', sent: sent('ok'), verdict: null, rating: null },
      { day: '2026-11-10', sent: sent('ok'), verdict: verdict('about right'), rating: 'good' },
      { day: '2026-11-09', sent: sent('ok'), verdict: verdict('too little'), rating: 'fair' },
      { day: '2026-11-08', sent: sent('ok'), verdict: verdict('too little', 0.8), rating: 'poor' },
      { day: '2026-11-07', sent: sent('failed'), verdict: null, rating: 'poor' },
      { day: '2026-11-06', sent: null, verdict: null, rating: null },
      { day: '2026-11-05', sent: null, verdict: null, rating: null },
    ] as RecentNight[];
    const fixture = render({
      ...READY,
      tonight: { ...TONIGHT, sent: sent('ok') },
      recent_nights: nights,
      recent_nights_needed: 7,
    });
    http.expectOne('/api/plan/lock').flush(LOCK);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('The last 7 nights');
    expect(el.textContent).toContain('1 of 7 good so far');
    const rows = Array.from(el.querySelectorAll('ol.recent-nights > li'));
    expect(rows.length).toBe(7);
    // Oldest first, as the dry runs are.
    expect(rows[0].textContent).toContain('Thu 5 Nov');
    expect(rows[0].textContent).toContain('Not sent from the app');
    expect(rows[2].querySelector('.night-verdict.rating-poor')?.textContent).toContain(
      'send failed',
    );
    expect(rows[3].querySelector('.night-verdict.rating-poor')).not.toBeNull();
    expect(rows[4].querySelector('.night-verdict.rating-fair')).not.toBeNull();
    expect(rows[5].querySelector('.night-verdict.rating-good')).not.toBeNull();
    expect(rows[5].classList).toContain('passed');
    expect(rows[6].textContent).toContain('charge to 89%, sent by hand');
    expect(rows[6].textContent).toContain('Tonight.');
  });
});
