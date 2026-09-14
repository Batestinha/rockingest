import assert from "node:assert/strict";
import ts from "typescript";

// These shared browser routes predate the V3 ingestion contract projection.
// Validate them against their actual declarations in the pinned provider source
// and still require the complete, exact V3 mapping for every ingestion route.
const sharedRoutes = [
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/hub", centralPath: "/v1/auth/hub" },
  { provider: "platform", method: "POST", externalPath: "/api/v1/auth/logout/workspace", centralPath: "/v1/auth/logout/workspace" },
];

export function validateProviderRoutes(localRoutes, ingestionRoutes, platformSource) {
  const source = ts.createSourceFile("server.ts", platformSource, ts.ScriptTarget.Latest, true);
  const declarations = [];
  function visit(node) {
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) &&
        ts.isIdentifier(node.expression.expression) && node.expression.expression.text === "server" &&
        node.arguments.length >= 2 && ts.isStringLiteral(node.arguments[0])) {
      declarations.push({ method: node.expression.name.text.toUpperCase(), path: node.arguments[0].text });
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  for (const route of sharedRoutes) {
    assert.equal(declarations.filter(item => item.path === route.centralPath && item.method === route.method).length, 1,
      `pinned Platform source must declare ${route.method} ${route.centralPath}`);
  }
  assert.deepEqual(localRoutes, [...sharedRoutes, ...ingestionRoutes]);
}
