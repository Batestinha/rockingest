import { setTimeout as delay } from "node:timers/promises";

// Recheck the existing admission policy without restarting already completed
// qualification stages. The caller continues to hold the heavy-work lock.
export async function waitForAdmission(check, {
  now = () => performance.now(), sleep = delay,
  report = message => process.stderr.write(`${message}\n`),
  timeoutMs = 600_000, pollMs = 15_000,
} = {}) {
  if (!Number.isSafeInteger(timeoutMs) || timeoutMs < 0 || timeoutMs > 600_000 ||
      !Number.isSafeInteger(pollMs) || pollMs < 1 || pollMs > 30_000) {
    throw new Error("invalid admission wait limits");
  }
  const deadline = now() + timeoutMs;
  let deferred;
  for (;;) {
    if (deferred && now() >= deadline) throw deferred;
    try {
      await check();
      if (deferred) report("local release host capacity available");
      return;
    } catch (error) {
      if (error?.exitCode !== 75) throw error;
      const remaining = deadline - now();
      if (remaining <= 0) throw error;
      if (!deferred) report("local release waiting for host resource limits to clear");
      deferred = error;
      await sleep(Math.min(pollMs, remaining));
    }
  }
}
