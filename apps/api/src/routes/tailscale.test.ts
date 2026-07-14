import assert from "node:assert/strict";
import test from "node:test";

import { resolveTailscaleStatus } from "./tailscale.js";

test("reports disabled when the sidecar has not written status", () => {
  assert.deepEqual(resolveTailscaleStatus({}), {
    state: "disabled",
    loginUrl: null,
    hostname: null,
    tailnet: null,
    tailscaleIp: null,
    tailscaleUrl: null,
    backendState: null,
    serveTarget: null,
    lastUpdatedAt: null,
    errorMessage: null
  });
});

test("reports a Tailscale login URL from sidecar status", () => {
  const status = resolveTailscaleStatus({
    appStatus: {
      state: "needs_login",
      loginUrl: "https://login.tailscale.com/a/example",
      hostname: "climbing-guide-ingest",
      serveTarget: "http://console:8080",
      lastUpdatedAt: "2026-07-12T12:00:00Z"
    },
    rawStatus: {
      BackendState: "NeedsLogin"
    }
  });

  assert.equal(status.state, "needs_login");
  assert.equal(status.loginUrl, "https://login.tailscale.com/a/example");
  assert.equal(status.hostname, "climbing-guide-ingest");
  assert.equal(status.serveTarget, "http://console:8080");
});

test("reports connected details from raw Tailscale status", () => {
  const status = resolveTailscaleStatus({
    appStatus: {
      state: "starting",
      serveTarget: "http://console:8080"
    },
    rawStatus: {
      BackendState: "Running",
      Self: {
        HostName: "climbing-guide-ingest",
        DNSName: "climbing-guide-ingest.example.ts.net.",
        TailscaleIPs: ["100.64.1.2"]
      },
      CurrentTailnet: {
        Name: "example.ts.net"
      }
    }
  });

  assert.equal(status.state, "connected");
  assert.equal(status.hostname, "climbing-guide-ingest");
  assert.equal(status.tailnet, "example.ts.net");
  assert.equal(status.tailscaleIp, "100.64.1.2");
  assert.equal(status.tailscaleUrl, "https://climbing-guide-ingest.example.ts.net");
});
