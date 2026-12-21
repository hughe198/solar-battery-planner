import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';
import { ControlAction, ControlProposal, DryRun, InverterControl, LiveCheck } from './models';

/** Opt-in control of the user's Fox ESS inverter. Only `apply`, `clear`, `restore` and test
 * steps 2 to 6 write to the inverter. */
@Injectable({ providedIn: 'root' })
export class ControlService {
  private readonly http = inject(HttpClient);

  status(): Observable<InverterControl> {
    return this.http.get<InverterControl>('/api/control');
  }

  update(settings: {
    enabled: boolean;
    auto_apply?: boolean;
    accept?: boolean;
  }): Observable<InverterControl> {
    return this.http.put<InverterControl>('/api/control', settings);
  }

  preview(startSoc?: number): Observable<ControlProposal> {
    let params = new HttpParams();
    if (startSoc !== undefined) params = params.set('start_soc_percent', startSoc);
    return this.http.get<ControlProposal>('/api/control/preview', { params });
  }

  apply(fingerprint: string, startSoc?: number): Observable<ControlAction> {
    return this.http.post<ControlAction>('/api/control/apply', {
      fingerprint,
      start_soc_percent: startSoc ?? null,
    });
  }

  /** Have the server send the next charge once, as it stands when the plan locks. */
  sendLastMinute(): Observable<InverterControl> {
    return this.http.post<InverterControl>('/api/control/last-minute', {});
  }

  cancelLastMinute(): Observable<InverterControl> {
    return this.http.delete<InverterControl>('/api/control/last-minute');
  }

  /** Let tonight's plan, fixed when it was sent by hand, follow the forecast again. */
  releaseFixed(): Observable<InverterControl> {
    return this.http.delete<InverterControl>('/api/control/fixed');
  }

  clear(): Observable<ControlAction> {
    return this.http.post<ControlAction>('/api/control/clear', {});
  }

  restore(): Observable<ControlAction> {
    return this.http.post<ControlAction>('/api/control/restore', {});
  }

  /** Reads the schedule and works out what Apply would send tonight; writes nothing. */
  dryRun(): Observable<DryRun> {
    return this.http.post<DryRun>('/api/control/dry-run', {});
  }

  /** Whether the battery has room for the live charge test now. Only reads. */
  liveCheck(): Observable<LiveCheck> {
    return this.http.get<LiveCheck>('/api/control/test/live-check');
  }

  /** Step 5 starts a real charge, so it is sent only with the user's say-so. */
  testStep(step: number, allowCharge = false): Observable<ControlAction> {
    const body = allowCharge ? { step, allow_charge: true } : { step };
    return this.http.post<ControlAction>('/api/control/test', body);
  }

  /** Start the write test again from step 1. Writes nothing to the inverter. */
  resetTest(): Observable<InverterControl> {
    return this.http.post<InverterControl>('/api/control/test/reset', {});
  }
}
