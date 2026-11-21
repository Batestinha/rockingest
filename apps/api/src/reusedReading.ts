/** One reading shared by every caller (sidecar-31, 2026-11-20): callers that arrive while a read is in flight share it,
 * a fulfilled reading is reused for `reuseMs`, and a rejection is kept for `failureMs` (by default not at all), so the
 * first caller after that reads again.
 * RockDB's page called /background-work twice at once; both missed the 10 s reuse and both ran the activity query. */
export class ReusedReading<T> {
  private kept: { at: number; value: T } | undefined;
  private failed: { at: number; error: unknown } | undefined;
  private pending: Promise<T> | undefined;

  private readonly reuseMs: number;
  private readonly now: () => number;
  private readonly failureMs: number;

  constructor(reuseMs: number, now: () => number = Date.now, failureMs = 0) {
    this.reuseMs = reuseMs;
    this.now = now;
    this.failureMs = failureMs;
  }

  read(load: () => Promise<T>): Promise<T> {
    if (this.kept && this.now() - this.kept.at < this.reuseMs) return Promise.resolve(this.kept.value);
    if (this.pending) return this.pending;
    if (this.failed && this.now() - this.failed.at < this.failureMs) return Promise.reject(this.failed.error);
    const pending = load().then(
      value => { this.kept = { at: this.now(), value }; this.failed = undefined; return value; },
      error => { this.failed = { at: this.now(), error }; throw error; },
    );
    this.pending = pending;
    const clear = () => { if (this.pending === pending) this.pending = undefined; };
    pending.then(clear, clear);
    return pending;
  }
}
