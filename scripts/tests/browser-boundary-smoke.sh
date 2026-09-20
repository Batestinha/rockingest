#!/usr/bin/env bash
set -euo pipefail

suffix="${$}"
network="rockingest-browser-smoke-${suffix}"
web_container="rockingest-web-smoke-${suffix}"
api_container="rockingest-api-smoke-${suffix}"
gateway_container="rockingest-gateway-smoke-${suffix}"
web_image="${ROCKINGEST_WEB_IMAGE:-rockingest-web:verification}"
gateway_image="${ROCKINGEST_GATEWAY_IMAGE:-rockingest-gateway:verification}"
node_image="${ROCKINGEST_NODE_IMAGE:-node@sha256:4d676821dff059fd00d277ee4261ef34ea712317fed0737c03941481b5760c96}"

cleanup() {
  status="$?"
  if [ "$status" -ne 0 ]; then
    for container in "$gateway_container" "$api_container" "$web_container"; do
      docker inspect "$container" --format '{{.Name}} status={{.State.Status}} exit={{.State.ExitCode}}' >&2 2>/dev/null || true
      docker logs "$container" >&2 2>/dev/null || true
    done
  fi
  docker rm -f "$gateway_container" "$api_container" "$web_container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  return "$status"
}
trap cleanup EXIT

test "$(docker image inspect --format '{{.Config.User}}' "$web_image")" = "62005:62005"
test "$(docker image inspect --format '{{.Config.User}}' "$gateway_image")" = "62005:62005"
network_options=(--internal)
if [[ -n ${ROCKINGEST_TEST_NETWORK_SUBNET:-} ]]; then
  network_options+=(--subnet "$ROCKINGEST_TEST_NETWORK_SUBNET")
fi
docker network create "${network_options[@]}" "$network" >/dev/null

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 -d --name "$web_container" --network "$network" --network-alias web \
  --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:size=32m,mode=1777 \
  "$web_image" >/dev/null

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 -d --name "$api_container" --network "$network" --network-alias api \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  "$node_image" node -e '
    const http = require("node:http");
    http.createServer((request, response) => {
      if (request.url.startsWith("/api/v1/auth/login")) {
        response.statusCode = 302;
        response.setHeader("location", "/after-login");
        response.setHeader("set-cookie", [
          "__Host-topomare-login=one; Secure; HttpOnly; SameSite=Lax; Path=/",
          "__Host-topomare-csrf=two; Secure; SameSite=Lax; Path=/"
        ]);
        response.end();
        return;
      }
      response.setHeader("content-type", "application/json");
      response.end(JSON.stringify({
        method: request.method,
        url: request.url,
        host: request.headers.host ?? null,
        origin: request.headers.origin ?? null,
        csrf: request.headers["x-topomare-csrf"] ?? null,
        cookie: request.headers.cookie ?? null,
        authorization: request.headers.authorization ?? null
      }));
    }).listen(4100, "0.0.0.0");
  ' >/dev/null

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 -d --name "$gateway_container" --network "$network" \
  --user 62005:62005 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:size=32m,uid=62005,gid=62005,mode=0700 \
  "$gateway_image" >/dev/null

test "$(docker exec "$web_container" id -u)" = "62005"
test "$(docker exec "$web_container" id -g)" = "62005"
test "$(docker exec "$gateway_container" id -u)" = "62005"
test "$(docker exec "$gateway_container" id -g)" = "62005"

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm -i --network "$network" --read-only --cap-drop ALL --security-opt no-new-privileges \
  "$node_image" node - "$gateway_container" <<'NODE'
import assert from "node:assert/strict";
import http from "node:http";
const hostname = process.argv[2];
const commonHeaders = { host: "rockingest.topomare.de" };

function request(path, input = {}) {
  return new Promise((resolve, reject) => {
    const request = http.request({
      hostname,
      port: 8080,
      path,
      method: input.method ?? "GET",
      headers: { ...commonHeaders, ...(input.headers ?? {}) }
    }, (response) => {
      const chunks = [];
      response.on("data", (chunk) => chunks.push(chunk));
      response.on("end", () => resolve({
        status: response.statusCode,
        headers: response.headers,
        body: Buffer.concat(chunks).toString("utf8")
      }));
    });
    request.on("error", reject);
    if (input.body !== undefined) request.write(input.body);
    request.end();
  });
}

async function waitUntilReady() {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    try {
      const response = await request("/");
      if (response.status === 200) return response;
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error("Caddy browser boundary did not become ready.");
}

const index = await waitUntilReady();
assert.match(index.headers["content-security-policy"] ?? "", /default-src 'none'/u);
assert.equal(index.headers["cache-control"], "no-store");
assert.match(index.body, /<div id="root"><\/div>/u);

for (const host of [
  "climbing-ingest.topomare.de",
  "rockingest.tailnet-name.ts.net",
  "127.0.0.1:8080"
]) {
  const deniedHost = await request("/", { headers: { host } });
  assert.equal(deniedHost.status, 421);
  assert.doesNotMatch(deniedHost.body, /<div id="root"><\/div>/u);
}

const bearer = await request("/api/v1/auth/session?check=exact", {
  headers: {
    origin: "https://rockingest.topomare.de",
    authorization: "Bearer must-be-removed"
  }
});
assert.equal(bearer.status, 400);

const exactCookie = "__Host-topomare-session=opaque-browser-credential.exact";
const session = await request("/api/v1/auth/session?check=exact", {
  headers: {
    origin: "https://rockingest.topomare.de",
    cookie: exactCookie
  }
});
assert.equal(session.status, 200);
assert.deepEqual(JSON.parse(session.body), {
  method: "GET",
  url: "/api/v1/auth/session?check=exact",
  host: "rockingest.topomare.de",
  origin: "https://rockingest.topomare.de",
  csrf: null,
  cookie: exactCookie,
  authorization: null
});

const proposalId = "11111111-1111-4111-8111-111111111111";
const mutation = await request(`/api/workspace/v1/review/proposals/${proposalId}/final-stamp`, {
  method: "POST",
  headers: {
    origin: "https://rockingest.topomare.de",
    "x-topomare-csrf": "exact-csrf",
    cookie: exactCookie,
    "content-type": "application/json"
  },
  body: JSON.stringify({ action: "approve" })
});
assert.equal(mutation.status, 200);
const mutationEvidence = JSON.parse(mutation.body);
assert.equal(mutationEvidence.method, "POST");
assert.equal(mutationEvidence.csrf, "exact-csrf");
assert.equal(mutationEvidence.cookie, exactCookie);
assert.equal(mutationEvidence.authorization, null);

const sourceImage = await request(`/api/workspace/v1/source-pages/${proposalId}/image`, {
  headers: { cookie: exactCookie }
});
assert.equal(sourceImage.status, 200);
const sourceImageEvidence = JSON.parse(sourceImage.body);
assert.equal(sourceImageEvidence.method, "GET");
assert.equal(sourceImageEvidence.cookie, exactCookie);
assert.equal(sourceImageEvidence.authorization, null);

const login = await request("/api/v1/auth/login?returnTo=%2F");
assert.equal(login.status, 302);
assert.equal(login.headers.location, "/after-login");
assert.equal(login.headers["set-cookie"].length, 2);

for (const retiredPath of [
  "/api/documents",
  `/api/review/catalog-proposals/${proposalId}/finalize`,
  `/api/review/source-pages/${proposalId}/image`
]) {
  const blocked = await request(retiredPath);
  assert.equal(blocked.status, 404);
}
const wrongMethod = await request("/api/v1/auth/session", { method: "POST" });
assert.equal(wrongMethod.status, 404);
NODE

echo "Rockingest web/gateway images and exact Caddy browser boundary smoke passed."
