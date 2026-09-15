import assert from "node:assert/strict";
import ts from "typescript";

// These shared browser routes predate the V3 ingestion contract projection.
// Validate them against their actual declarations in the pinned provider source.
const sharedRoutes = [
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/hub", centralPath: "/v1/auth/hub" },
  { provider: "platform", method: "POST", externalPath: "/api/v1/auth/logout/workspace", centralPath: "/v1/auth/logout/workspace" },
];

const catalogReadAliases = ["search", "tree"].map(name => ({
  provider: "rockdb", method: "GET", externalPath: `/api/v1/catalog/${name}`,
  centralPath: `/v1/catalog/${name}`, ownerPath: `/v2/catalog/${name}`,
}));

function serverDeclarations(text) {
  const source = ts.createSourceFile("server.ts", text, ts.ScriptTarget.Latest, true);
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
  return declarations;
}

export function validateProviderRoutes(localRoutes, ingestionRoutes, platformSource, rockdbSource) {
  const declarations = serverDeclarations(platformSource);
  for (const route of sharedRoutes) {
    assert.equal(declarations.filter(item => item.path === route.centralPath && item.method === route.method).length, 1,
      `pinned Platform source must declare ${route.method} ${route.centralPath}`);
  }
  let expectedIngestion = ingestionRoutes;
  if (rockdbSource !== undefined) {
    const ownerDeclarations = serverDeclarations(rockdbSource);
    // V3 still owns the public browser paths and session/permission boundary.
    // The coordinated Catalog release changes only these two owner's read paths.
    for (const alias of catalogReadAliases) {
      const { ownerPath, ...boundaryRoute } = alias;
      assert.equal(ingestionRoutes.filter(route => Object.keys(boundaryRoute)
        .every(key => route[key] === boundaryRoute[key])).length, 1,
      `pinned Platform V3 boundary must retain ${alias.method} ${alias.externalPath}`);
      assert.equal(ownerDeclarations.filter(route => route.path === ownerPath && route.method === "GET").length, 1,
        `pinned RockDB source must declare GET ${ownerPath}`);
    }
    for (const [method, path] of [["GET", "/v2/catalog/capabilities"], ["POST", "/v2/catalog/proposals"]]) {
      assert.equal(ownerDeclarations.filter(route => route.path === path && route.method === method).length, 1,
        `pinned RockDB source must declare ${method} ${path}`);
    }
    expectedIngestion = ingestionRoutes.map(route => {
      const alias = catalogReadAliases.find(item => item.provider === route.provider && item.method === route.method &&
        item.externalPath === route.externalPath && item.centralPath === route.centralPath);
      return alias ? { ...route, centralPath: alias.ownerPath } : route;
    });
  }
  // No additional browser passthrough, method change, or other path alias is accepted.
  assert.deepEqual(localRoutes, [...sharedRoutes, ...expectedIngestion]);
}
