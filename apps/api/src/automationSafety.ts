import { readFileSync } from "node:fs";

import type { RuntimeSettings } from "./runtimeSettings.js";

export interface HostPressure {
  load1: number | null;
  availableMemoryMb: number | null;
}

function readNumber(value: string | undefined): number | null {
  if (!value) {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function readHostPressure(
  loadavgPath = "/proc/loadavg",
  meminfoPath = "/proc/meminfo"
): HostPressure {
  let load1: number | null = null;
  let availableMemoryMb: number | null = null;

  try {
    load1 = readNumber(readFileSync(loadavgPath, "utf8").trim().split(/\s+/)[0]);
  } catch {
    load1 = null;
  }

  try {
    const meminfo = readFileSync(meminfoPath, "utf8");
    const match = /^MemAvailable:\s+(\d+)\s+kB$/m.exec(meminfo);
    availableMemoryMb = match ? Math.floor(Number(match[1]) / 1024) : null;
  } catch {
    availableMemoryMb = null;
  }

  return { load1, availableMemoryMb };
}

export function automationPauseReason(
  settings: RuntimeSettings,
  pressure: HostPressure = readHostPressure()
): string | null {
  if (settings.automation.safeModeEnabled) {
    const reason = settings.automation.safeModeReason?.trim();
    return reason ? `Automation safe mode is enabled: ${reason}` : "Automation safe mode is enabled.";
  }

  if (
    settings.automation.maxHostLoad1m > 0
    && pressure.load1 !== null
    && pressure.load1 >= settings.automation.maxHostLoad1m
  ) {
    return `Host one-minute load ${pressure.load1.toFixed(2)} is at or above automation limit ${settings.automation.maxHostLoad1m}.`;
  }

  if (
    settings.automation.minAvailableMemoryMb > 0
    && pressure.availableMemoryMb !== null
    && pressure.availableMemoryMb < settings.automation.minAvailableMemoryMb
  ) {
    return `Host available memory ${pressure.availableMemoryMb} MB is below automation minimum ${settings.automation.minAvailableMemoryMb} MB.`;
  }

  return null;
}
