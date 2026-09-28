import http from "node:http";

const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Test Crag routes</title></head>
<body><main><h1>Test Boulder</h1><p>Climbing problems at Test Boulder.</p>
<h2>Boulder problems</h2><p>1. Sunlit Slab V3</p></main></body></html>`;

http.createServer((request, response) => {
  if (request.method !== "GET" || new URL(request.url??'/', 'http://fixture.rockingest.test').pathname !== "/guide") {
    response.writeHead(404).end();
    return;
  }
  response.writeHead(200, {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "public, max-age=0",
    "content-length": Buffer.byteLength(html)
  });
  response.end(html);
}).listen(80, "0.0.0.0");
