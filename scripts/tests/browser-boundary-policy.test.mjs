import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

async function readText(url, encoding = "utf8") {
  return (await readFile(url, encoding)).replace(/\r\n?/gu, "\n");
}

const caddyfile = await readText(new URL("../../ops/caddy/Caddyfile", import.meta.url), "utf8");
const compose = await readText(new URL("../../compose.development.yaml", import.meta.url), "utf8");
const productionCompose = await readText(new URL('../../ops/production/compose.yaml',import.meta.url));
function serviceBlock(text,name){
  const start=text.search(new RegExp(`\\n  ${name}:(?:[ \\t]+&[\\w-]+)?[ \\t]*\\n`,'u'));
  assert.ok(start>=0,`missing service ${name}`);
  const rest=text.slice(start+1),next=/\n(?:  [a-z][a-z0-9_-]*:|[^\s#])/u.exec(rest);
  return next?rest.slice(0,next.index):rest;
}
const browserSmoke = await readText(new URL("./browser-boundary-smoke.sh", import.meta.url), "utf8");
const dockerfiles = await Promise.all([
  "../../apps/api/Dockerfile",
  "../../apps/web/Dockerfile",
  "../../workers/ingestion/Dockerfile",
  "../../workers/web_capture/Dockerfile",
  "../../workers/auto_patch/Dockerfile"
].map((path) => readText(new URL(path, import.meta.url), "utf8")));

const exactRoutes = [
  "/api/v1/auth/login",
  "/api/v1/auth/callback",
  "/api/v1/auth/session",
  "/api/v1/auth/logout",
  "/api/v1/auth/hub",
  "/api/v1/auth/logout/workspace",
  "/api/v1/integrations/climbing-ingest/view-authorization",
  "/api/v1/integrations/climbing-ingest/review-authorization",
  "/api/v1/integrations/climbing-ingest/operation-authorization",
  "/api/v1/integrations/climbing-ingest/submission-authorization",
  "/api/v1/integrations/climbing-ingest/configuration-authorization",
  "/api/workspace/v1/"
];

test("Caddy exposes only the reviewed browser API boundary", () => {
  for (const route of exactRoutes) assert.match(caddyfile, new RegExp(route.replaceAll("/", "\\/"), "u"));
  assert.match(caddyfile, /@nonCanonicalHost not host rockingest\.topomare\.de/u);
  assert.match(caddyfile, /handle @nonCanonicalHost \{\s+respond [^\n]+ 421/u);
  assert.ok(caddyfile.indexOf("handle @nonCanonicalHost") <
    caddyfile.indexOf("handle @browserAuthorization"));
  assert.match(caddyfile, /@browserAuthorization header Authorization \*/u);
  assert.match(caddyfile, /handle @browserAuthorization \{\s+respond [^\n]+ 400/u);
  assert.match(caddyfile, /handle \/api\/\* \{\s+respond [^\n]+ 404/u);
  assert.doesNotMatch(caddyfile, /handle \/api\/\* \{\s+reverse_proxy/u);
  assert.match(caddyfile, /header_up -Authorization/u);
  assert.match(caddyfile, /@centralGet \{\s+method GET\s+path [^\n]*\/api\/v1\/auth\/hub(?: |\n)/u);
  assert.match(caddyfile, /@centralPost \{\s+method POST\s+path [^\n]*\/api\/v1\/auth\/logout\/workspace(?: |\n)/u);
  assert.doesNotMatch(caddyfile, /backchannel-logout/u);
  assert.match(caddyfile, /reverse_proxy web:8080/u);
  for (const retiredPublicRoute of [
    "/api/review/catalog-proposals",
    "/api/admin/model-credentials/openai",
    "/api/admin/model-budget",
    "/api/v1/catalog/search",
    "/api/v1/catalog/proposals"
  ]) {
    assert.doesNotMatch(caddyfile, new RegExp(retiredPublicRoute.replaceAll("/", "\\/"), "u"));
  }
  assert.match(caddyfile, /@workspace \{\s+method GET POST PUT PATCH\s+path \/api\/workspace\/v1\/\*/u);
  assert.doesNotMatch(caddyfile, /@workspace \{[^}]*method[^\n]*DELETE/su);
});

test("web and gateway checks exercise bearer rejection and exact cookie forwarding", () => {
  assert.match(browserSmoke, /ROCKINGEST_WEB_IMAGE/u);
  assert.match(browserSmoke, /ROCKINGEST_GATEWAY_IMAGE/u);
  assert.match(browserSmoke, /assert\.equal\(bearer\.status, 400\)/u);
  assert.match(browserSmoke, /climbing-ingest\.topomare\.de/u);
  assert.match(browserSmoke, /rockingest\.tailnet-name\.ts\.net/u);
  assert.match(browserSmoke, /assert\.equal\(deniedHost\.status, 421\)/u);
  assert.match(browserSmoke, /cookie: exactCookie/u);
  assert.match(browserSmoke, /assert\.equal\(mutationEvidence\.cookie, exactCookie\)/u);
  assert.match(browserSmoke, /\/api\/workspace\/v1\/review\/proposals\/\$\{proposalId\}\/final-stamp/u);
  assert.match(browserSmoke, /\/api\/workspace\/v1\/source-pages\/\$\{proposalId\}\/image/u);
  assert.match(browserSmoke, /\/api\/review\/catalog-proposals\/\$\{proposalId\}\/finalize/u);
  assert.match(browserSmoke, /\/api\/review\/source-pages\/\$\{proposalId\}\/image/u);
  assert.match(browserSmoke, /assert\.equal\(blocked\.status, 404\)/u);
});

test("public runtime does not publish Postgres or run its browser-facing services as root", () => {
  const dbBlock = compose.slice(compose.indexOf("  db:"), compose.indexOf("\n  migrate:"));
  const migrateBlock = compose.slice(compose.indexOf("  migrate:"), compose.indexOf("\n  api:"));
  const apiBlock = serviceBlock(compose,'api');
  const consoleBlock = compose.slice(compose.indexOf("  console:"), compose.indexOf("\n  web:"));
  const workerBlock = compose.slice(compose.indexOf("  worker:"), compose.indexOf("\n  web_capture:"));
  assert.doesNotMatch(dbBlock, /\n\s+ports:/u);
  assert.doesNotMatch(compose, /climbing:climbing/u);
  assert.match(dbBlock, /POSTGRES_USER: climbing/u);
  assert.match(migrateBlock, /postgres:\/\/climbing_migrator:/u);
  assert.match(migrateBlock, /service_healthy/u);
  assert.match(apiBlock, /postgres:\/\/climbing_api:/u);
  assert.match(apiBlock, /service_completed_successfully/u);
  assert.match(apiBlock, /PLATFORM_API_ORIGIN: http:\/\/platform-api:3200/u);
  assert.match(apiBlock, /ROCKDB_API_ORIGIN: http:\/\/rockdb-api:3200/u);
  assert.match(apiBlock, /networks:\s+default: \{\}\s+topomare-browser-control: \{\}/u);
  assert.equal(
    (compose.match(/topomare-browser-control/gu) ?? []).length,
    3,
    "only the ingest API and exact external-network declaration may name browser control"
  );
  assert.match(
    compose,
    /topomare-browser-control:\s+name: topomare-browser-control\s+external: true/u
  );
  assert.doesNotMatch(apiBlock, /climbing_bootstrap|climbing_migrator|climbing_runtime|climbing_model_proxy/u);
  assert.doesNotMatch(workerBlock, /climbing_bootstrap|climbing_migrator/u);
  assert.match(consoleBlock, /build:\s+context: \.\s+dockerfile: apps\/web\/Dockerfile/u);
  for (const block of [migrateBlock, apiBlock, consoleBlock, workerBlock]) {
    assert.match(block, /user: "62005:62005"/u);
    assert.match(block, /read_only: true/u);
    assert.match(block, /cap_drop:\s+- ALL/u);
    assert.match(block, /no-new-privileges:true/u);
  }
});

test("every external release image and build base is digest-pinned", () => {
  assert.match(compose, /image: postgis\/postgis@sha256:[0-9a-f]{64}/u);
  assert.doesNotMatch(compose, /^\s*image:\s*[^\n]*:latest\s*$/mu);

  for (const dockerfile of dockerfiles) {
    const fromLines = dockerfile.match(/^FROM\s+\S+/gmu) ?? [];
    assert.ok(fromLines.length > 0);
    for (const fromLine of fromLines) {
      assert.match(fromLine, /^FROM\s+[^\s]+@sha256:[0-9a-f]{64}$/u);
    }
  }
});

test("Codex automation uses image-contained code and a distinct reaped child identity", () => {
  const workerBlock = compose.slice(compose.indexOf("  worker:"), compose.indexOf("\n  web_capture:"));
  const autoPatchBlock = compose.slice(compose.indexOf("  auto_patch:"), compose.indexOf("\n  codex_runtime_review:"));
  const runtimeReviewBlock = compose.slice(compose.indexOf("  codex_runtime_review:"), compose.indexOf("\n  codex_candidate_review:"));
  const candidateReviewBlock = compose.slice(
    compose.indexOf("  codex_candidate_review:"),
    compose.indexOf("\nvolumes:")
  );

  assert.doesNotMatch(serviceBlock(productionCompose,'ingestion-worker'), /workers\/ingestion\/src:/u);
  assert.doesNotMatch(autoPatchBlock, /workers\/ingestion\/src:/u);
  assert.doesNotMatch(runtimeReviewBlock, /workers\/ingestion\/src:/u);
  assert.doesNotMatch(candidateReviewBlock, /apps\/api\/dist:/u);

  for (const block of [autoPatchBlock, runtimeReviewBlock, candidateReviewBlock]) {
    assert.match(block, /profiles: \["auto-patch"\]/u);
    assert.match(block, /user: "0:0"/u);
    assert.match(block, /init: true/u);
    assert.match(block, /cap_drop:\s+- ALL/u);
    for (const capability of ["CHOWN", "KILL", "SETGID", "SETUID"]) {
      assert.match(block, new RegExp(`\\n\\s+- ${capability}(?:\\n|$)`, "u"));
    }
    assert.match(block, /no-new-privileges:true/u);
    assert.match(block, /CODEX_CHILD_UID: "62010"/u);
    assert.match(block, /CODEX_CHILD_GID: "62010"/u);
    assert.match(block, /tmpfs:\s+- \/tmp:size=/u);
    assert.match(block,
      /CODEX_SUBSCRIPTION_AUTH_FILE: \/etc\/topomare\/rockingest\/secrets\/codex-subscription\/auth\.json/u);
    assert.match(block, /ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR/u);
    assert.doesNotMatch(block, /ROCKINGEST_MODEL_PROXY|OPENAI_API_KEY|API_BASE_URL/u);
  }
  for (const block of [autoPatchBlock, runtimeReviewBlock, candidateReviewBlock]) {
    assert.match(block, /\n\s+HOME: \/tmp\/controller(?:\n|$)/u);
    assert.doesNotMatch(block, /CODEX_HOME|CODEX_CONTROLLER_HOST_HOME/u);
  }
  for (const block of [runtimeReviewBlock, candidateReviewBlock]) {
    assert.match(block, /read_only: true/u);
    assert.match(block, /\n\s+- DAC_READ_SEARCH(?:\n|$)/u);
    assert.match(block, /storage:\/app\/storage:ro/u);
    assert.doesNotMatch(block, /\n\s+- DAC_OVERRIDE(?:\n|$)/u);
    assert.match(block, /STORAGE_DIR: \/app\/storage/u);
  }
});
