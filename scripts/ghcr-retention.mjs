#!/usr/bin/env node

import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const exactPackages = Object.freeze([
  "rockingest-database",
  "rockingest-api",
  "rockingest-web",
  "rockingest-gateway",
  "rockingest-ingestion",
  "rockingest-web-capture",
  "rockingest-automation"
]);
const digestPattern = /^sha256:[a-f0-9]{64}$/u;
const releaseTagPattern = /^rockingest-[a-f0-9]{40}$/u;

function fail(message) {
  throw new Error(`GHCR retention refused: ${message}`);
}

export function parseProtectedDigests(...values) {
  const protectedDigests = new Set();
  for (const value of values) {
    if (!value?.trim()) continue;
    let parsed;
    try {
      parsed = JSON.parse(value);
    } catch {
      fail("protected digest variable is not JSON");
    }
    if (!Array.isArray(parsed) || parsed.some((digest) => !digestPattern.test(digest))) {
      fail("protected digest variable must be an array of exact sha256 digests");
    }
    parsed.forEach((digest) => protectedDigests.add(digest));
  }
  return protectedDigests;
}

export function selectDeletableVersions(versions, protectedDigests, now = new Date()) {
  const eligible = versions.filter((version) => {
    const tags = version?.metadata?.container?.tags;
    return Number.isSafeInteger(version?.id)
      && digestPattern.test(version?.name ?? "")
      && Array.isArray(tags)
      && tags.some((tag) => releaseTagPattern.test(tag));
  }).sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at));
  const fallbackProtected = new Set(eligible.slice(0, 2).map((version) => version.name));
  const cutoff = now.getTime() - 30 * 24 * 60 * 60 * 1000;
  return eligible.filter((version) => {
    const created = Date.parse(version.created_at);
    if (!Number.isFinite(created)) fail("package version has an invalid creation time");
    return created < cutoff
      && !protectedDigests.has(version.name)
      && !fallbackProtected.has(version.name);
  });
}

async function github(path, token, options = {}) {
  const response = await fetch(`https://api.github.com${path}`, {
    ...options,
    headers: {
      accept: "application/vnd.github+json",
      authorization: `Bearer ${token}`,
      "x-github-api-version": "2022-11-28",
      ...options.headers
    }
  });
  if (!response.ok) fail(`GitHub API ${options.method ?? "GET"} ${path} returned ${response.status}`);
  return response.status === 204 ? null : response.json();
}

async function versionsForPackage(owner, packageName, token) {
  const versions = [];
  for (let page = 1; page <= 100; page += 1) {
    const batch = await github(
      `/users/${encodeURIComponent(owner)}/packages/container/${encodeURIComponent(packageName)}/versions?per_page=100&page=${page}`,
      token
    );
    if (!Array.isArray(batch)) fail(`package response is invalid for ${packageName}`);
    versions.push(...batch);
    if (batch.length < 100) return versions;
  }
  fail(`package pagination exceeded its bound for ${packageName}`);
}

async function main() {
  const arguments_ = process.argv.slice(2);
  if (arguments_.some((value) => value !== "--apply") || arguments_.length > 1) {
    fail("usage: ghcr-retention.mjs [--apply]");
  }
  const apply = arguments_[0] === "--apply";
  const repository = process.env.GITHUB_REPOSITORY;
  const token = process.env.GITHUB_TOKEN;
  if (repository !== "Batestinha/rockingest" || !token) fail("exact repository identity and token are required");
  const protectedDigests = parseProtectedDigests(
    process.env.ROCKINGEST_ACTIVE_IMAGE_DIGESTS,
    process.env.ROCKINGEST_PREVIOUS_IMAGE_DIGESTS,
    process.env.ROCKINGEST_INCIDENT_HELD_IMAGE_DIGESTS
  );
  for (const packageName of exactPackages) {
    const versions = await versionsForPackage("Batestinha", packageName, token);
    const deletable = selectDeletableVersions(versions, protectedDigests);
    for (const version of deletable) {
      process.stdout.write(`${apply ? "delete" : "would-delete"} ${packageName}@${version.name}\n`);
      if (apply) {
        await github(
          `/users/Batestinha/packages/container/${encodeURIComponent(packageName)}/versions/${version.id}`,
          token,
          { method: "DELETE" }
        );
      }
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((error) => {
    process.stderr.write(`${error instanceof Error ? error.message : "GHCR retention failed"}\n`);
    process.exitCode = 1;
  });
}

export const ghcrRetentionContract = { exactPackages, digestPattern, releaseTagPattern };
