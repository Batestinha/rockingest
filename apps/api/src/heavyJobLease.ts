import { readFile } from "node:fs/promises";
import type { Pool, PoolClient } from "pg";

export const GLOBAL_HEAVY_JOB_ADVISORY_LOCK = 731058197222968115n;
export const MAX_HEAVY_JOB_LOAD_ONE = 6;
export const MIN_HEAVY_JOB_MEMORY_AVAILABLE_MB = 1536;

export interface HostPressure {
  loadOne: number;
  memoryAvailableMb: number;
}

export async function readHostPressure(input: {
  loadavgPath?: string;
  meminfoPath?: string;
} = {}): Promise<HostPressure> {
  const [loadavg, meminfo] = await Promise.all([
    readFile(input.loadavgPath ?? "/proc/loadavg", "utf8"),
    readFile(input.meminfoPath ?? "/proc/meminfo", "utf8")
  ]);
  const loadOne = Number(loadavg.trim().split(/\s+/u)[0]);
  const match = /^MemAvailable:\s+([0-9]+)\s+kB$/mu.exec(meminfo);
  const memoryAvailableMb = match ? Math.floor(Number(match[1]) / 1024) : Number.NaN;
  if (!Number.isFinite(loadOne) || !Number.isSafeInteger(memoryAvailableMb)) {
    throw new Error("Host load or MemAvailable could not be read.");
  }
  return { loadOne, memoryAvailableMb };
}

export function heavyJobPressureReason(pressure: HostPressure): string | null {
  if (pressure.loadOne >= MAX_HEAVY_JOB_LOAD_ONE) return "host_load_not_below_6";
  if (pressure.memoryAvailableMb < MIN_HEAVY_JOB_MEMORY_AVAILABLE_MB) {
    return "memory_available_below_1536mb";
  }
  return null;
}

export class HeavyJobLease {
  private finished = false;

  constructor(
    private readonly client: PoolClient,
    readonly workload: string,
    readonly runId: string
  ) {}

  async release(state: "completed" | "failed", reasonCode?: string): Promise<void> {
    if (this.finished) return;
    this.finished = true;
    try {
      await this.client.query(`
        INSERT INTO heavy_job_attempts (workload, run_id, state, reason_code)
        VALUES ($1, $2, $3, $4)
      `, [this.workload, this.runId, state, reasonCode ?? null]);
    } finally {
      await this.client.query("SELECT pg_advisory_unlock($1)", [GLOBAL_HEAVY_JOB_ADVISORY_LOCK.toString()])
        .catch(() => undefined);
      this.client.release();
    }
  }
}

export async function acquireHeavyJobLease(input: {
  database: Pool;
  workload: "candidate_review" | "targeted_repair";
  runId: string;
  pressure?: HostPressure;
}): Promise<HeavyJobLease | null> {
  const pressure = input.pressure ?? await readHostPressure();
  const reason = heavyJobPressureReason(pressure);
  const client = await input.database.connect();
  if (reason) {
    try {
      await client.query(`
        INSERT INTO heavy_job_attempts
          (workload, run_id, state, reason_code, load_one, memory_available_mb)
        VALUES ($1, $2, 'pressure_paused', $3, $4, $5)
      `, [input.workload, input.runId, reason, pressure.loadOne, pressure.memoryAvailableMb]);
    } finally {
      client.release();
    }
    return null;
  }
  let sessionLockHeld = false;
  try {
    const acquired = await client.query<{ acquired: boolean }>(
      "SELECT pg_try_advisory_lock($1) AS acquired",
      [GLOBAL_HEAVY_JOB_ADVISORY_LOCK.toString()]
    );
    if (!acquired.rows[0]?.acquired) {
      await client.query(`
        INSERT INTO heavy_job_attempts
          (workload, run_id, state, reason_code, load_one, memory_available_mb)
        VALUES ($1, $2, 'lease_busy', 'global_heavy_job_active', $3, $4)
      `, [input.workload, input.runId, pressure.loadOne, pressure.memoryAvailableMb]);
      client.release();
      return null;
    }
    sessionLockHeld = true;
    await client.query(`
      INSERT INTO heavy_job_attempts
        (workload, run_id, state, load_one, memory_available_mb)
      VALUES ($1, $2, 'started', $3, $4)
    `, [input.workload, input.runId, pressure.loadOne, pressure.memoryAvailableMb]);
    return new HeavyJobLease(client, input.workload, input.runId);
  } catch (error) {
    if (sessionLockHeld) {
      await client.query("SELECT pg_advisory_unlock($1)", [GLOBAL_HEAVY_JOB_ADVISORY_LOCK.toString()])
        .catch(() => undefined);
    }
    client.release();
    throw error;
  }
}
