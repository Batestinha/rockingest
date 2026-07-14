import { readFile } from "node:fs/promises";
import { join } from "node:path";
import type { FastifyInstance } from "fastify";

export type TailscaleState = "disabled" | "starting" | "needs_login" | "connected" | "error";

export interface TailscaleStatusResponse {
  state: TailscaleState;
  loginUrl?: string | null;
  hostname?: string | null;
  tailnet?: string | null;
  tailscaleIp?: string | null;
  tailscaleUrl?: string | null;
  backendState?: string | null;
  serveTarget?: string | null;
  lastUpdatedAt?: string | null;
  errorMessage?: string | null;
}

const DEFAULT_STATUS_DIR = "/var/run/app-tailscale";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringField(record: Record<string, unknown> | null | undefined, key: string): string | null {
  const value = record?.[key];
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function recordField(record: Record<string, unknown> | null | undefined, key: string): Record<string, unknown> | null {
  const value = record?.[key];
  return isRecord(value) ? value : null;
}

function stringArrayField(record: Record<string, unknown> | null | undefined, key: string): string[] {
  const value = record?.[key];
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && item.trim().length > 0) : [];
}

function statusState(value: string | null): TailscaleState | null {
  if (value === "disabled" || value === "starting" || value === "needs_login" || value === "connected" || value === "error") {
    return value;
  }
  return null;
}

async function readJsonFile(path: string): Promise<unknown | null> {
  try {
    return JSON.parse(await readFile(path, "utf-8")) as unknown;
  } catch {
    return null;
  }
}

function tailscaleUrlFromRawStatus(rawStatus: Record<string, unknown> | null): string | null {
  const self = recordField(rawStatus, "Self");
  const dnsName = stringField(self, "DNSName")?.replace(/\.$/, "");
  return dnsName ? `https://${dnsName}` : null;
}

export function resolveTailscaleStatus(input: {
  appStatus?: unknown;
  rawStatus?: unknown;
}): TailscaleStatusResponse {
  const appStatus = isRecord(input.appStatus) ? input.appStatus : null;
  const rawStatus = isRecord(input.rawStatus) ? input.rawStatus : null;
  const self = recordField(rawStatus, "Self");
  const currentTailnet = recordField(rawStatus, "CurrentTailnet");
  const backendState = stringField(rawStatus, "BackendState");
  const stateFromFile = statusState(stringField(appStatus, "state"));
  const loginUrl = stringField(appStatus, "loginUrl");
  const hostname = stringField(self, "HostName") ?? stringField(appStatus, "hostname");
  const ips = stringArrayField(self, "TailscaleIPs");
  const tailnet = stringField(currentTailnet, "Name") ?? stringField(currentTailnet, "MagicDNSSuffix");

  let state: TailscaleState = stateFromFile ?? "disabled";
  if (backendState === "Running") {
    state = "connected";
  } else if (state === "connected") {
    state = "starting";
  } else if (loginUrl && state !== "error") {
    state = "needs_login";
  }

  return {
    state,
    loginUrl: state === "needs_login" ? loginUrl : null,
    hostname,
    tailnet,
    tailscaleIp: ips[0] ?? null,
    tailscaleUrl: state === "connected" ? tailscaleUrlFromRawStatus(rawStatus) : null,
    backendState,
    serveTarget: stringField(appStatus, "serveTarget"),
    lastUpdatedAt: stringField(appStatus, "lastUpdatedAt"),
    errorMessage: stringField(appStatus, "errorMessage")
  };
}

export async function readTailscaleStatus(statusDir = process.env.TAILSCALE_STATUS_DIR ?? DEFAULT_STATUS_DIR): Promise<TailscaleStatusResponse> {
  const [appStatus, rawStatus] = await Promise.all([
    readJsonFile(join(statusDir, "status.json")),
    readJsonFile(join(statusDir, "tailscale-status.json"))
  ]);
  const resolved = resolveTailscaleStatus({ appStatus, rawStatus });
  if (resolved.state === "disabled") {
    return {
      ...resolved,
      errorMessage: "Tailscale sidecar has not written status. Start the tailscale compose profile."
    };
  }
  return resolved;
}

export async function registerTailscaleRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/tailscale/status", async () => readTailscaleStatus());
}
