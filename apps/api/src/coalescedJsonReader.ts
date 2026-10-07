import { EvidenceReviewError } from './evidenceReviewStore.js';

/** Serialize large read projections before admitting another load. Responses
 * are shared only while the read is in flight; a later read always reloads.
 * Callers must authorize every request before using this reader. */
export class CoalescedJsonReader {
  private readonly pending = new Map<string, Promise<string>>();
  private tail: Promise<void> = Promise.resolve();

  constructor(private readonly maximumPending = 32) {}

  read(key: string, load: () => Promise<unknown>): Promise<string> {
    const existing = this.pending.get(key);
    if (existing) return existing;
    if (this.pending.size >= this.maximumPending) {
      return Promise.reject(new EvidenceReviewError(503, 'source_read_busy',
        'Source workspace reads are busy; retry shortly'));
    }
    const previous = this.tail;
    const response = previous.then(async () => JSON.stringify(await load()))
      .finally(() => { this.pending.delete(key); });
    this.pending.set(key, response);
    this.tail = response.then(() => undefined, () => undefined);
    return response;
  }
}
