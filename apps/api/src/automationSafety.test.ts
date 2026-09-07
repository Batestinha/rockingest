import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";

import { automationPauseReason, readHostPressure } from "./automationSafety.js";
import { resolveRuntimeSettings } from "./runtimeSettings.js";

describe("automation safety", () => {
  it("reads load and available memory from proc-style files", () => {
    const dir = mkdtempSync(join(tmpdir(), "automation-safety-"));
    const loadavg = join(dir, "loadavg");
    const meminfo = join(dir, "meminfo");
    writeFileSync(loadavg, "3.25 1.0 0.5 1/100 123\n", "utf8");
    writeFileSync(meminfo, "MemTotal: 4096000 kB\nMemAvailable: 2097152 kB\n", "utf8");

    assert.deepEqual(readHostPressure(loadavg, meminfo), {
      load1: 3.25,
      availableMemoryMb: 2048
    });
  });

  it("honors operator safe mode", () => {
    const settings = resolveRuntimeSettings({
      "automation.safeModeEnabled": true,
      "automation.safeModeReason": "maintenance"
    });

    assert.equal(
      automationPauseReason(settings, { load1: 0, availableMemoryMb: 4096 }),
      "Automation safe mode is enabled: maintenance"
    );
  });

  it("honors the configured host-pressure thresholds", () => {
    assert.equal(
      automationPauseReason(
        resolveRuntimeSettings({ "automation.maxHostLoad1m": 2 }),
        { load1: 2.5, availableMemoryMb: 4096 }
      ),
      "Host one-minute load 2.50 is at or above automation limit 2."
    );
    assert.equal(
      automationPauseReason(
        resolveRuntimeSettings({ "automation.minAvailableMemoryMb": 2048 }),
        { load1: 0.5, availableMemoryMb: 1024 }
      ),
      "Host available memory 1024 MB is below automation minimum 2048 MB."
    );
  });
});
