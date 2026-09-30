/** Exercise the isolated QA browser boundary at its exact canonical origin. */
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { chromium } from "@playwright/test";

const sourceId = process.env.QA_TOPO_SOURCE_ID;
const documentId = process.env.QA_TOPO_DOCUMENT_ID;
const approved = process.env.QA_TOPO_EXPECT_APPROVED === "1";
const directBrowser = process.env.QA_TOPO_DIRECT_BROWSER === "1";
const oldRevisionId = process.env.QA_TOPO_V1_REVISION_ID;
const downloadPath = process.env.QA_TOPO_DOWNLOAD_PATH;
const browserPort = Number(process.env.QA_BROWSER_PORT ?? "4443");
if (!/^[a-f0-9-]{36}$/u.test(sourceId ?? "") || !/^[a-f0-9-]{36}$/u.test(documentId ?? "") ||
    !Number.isInteger(browserPort) || browserPort < 1 || browserPort > 65535) {
  throw new Error("Set QA_TOPO_SOURCE_ID, QA_TOPO_DOCUMENT_ID and a valid QA_BROWSER_PORT");
}

const browser = await chromium.launch({headless:true,
  executablePath:process.env.QA_CHROMIUM_PATH ?? "/usr/bin/chromium-browser"});
try {
  const context = await browser.newContext({ignoreHTTPSErrors:true,acceptDownloads:true});
  await context.addCookies([
    {name:"__Host-topomare-session",value:"rockingest-e2e-session",domain:"rockingest.topomare.de",
      path:"/",secure:true,httpOnly:true},
    {name:"__Host-topomare-csrf",value:"rockingest-e2e-csrf",domain:"rockingest.topomare.de",
      path:"/",secure:true}
  ]);
  if (!directBrowser) await context.route("**/*",async route=>{
    const request=route.request(),address=new URL(request.url());
    if(address.protocol!=="https:"||address.hostname!=="rockingest.topomare.de"||address.port) {
      await route.abort();return;
    }
    const response=await route.fetch({
      url:`https://127.0.0.1:${browserPort}${address.pathname}${address.search}`,
      headers:{...request.headers(),host:"rockingest.topomare.de"},maxRedirects:0,timeout:180000
    });
    await route.fulfill({response});
  });
  const page=await context.newPage(),errors=[];
  page.setDefaultTimeout(180000);
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(`https://rockingest.topomare.de/?view=source&source=${sourceId}`,
    {waitUntil:"domcontentloaded",timeout:30000});
  const open=page.getByRole("button",{name:"Review topo records"});
  await open.waitFor({timeout:180000});
  await open.click();
  await page.getByText("Structured topo records").waitFor({timeout:180000});
  assert.equal(new URL(page.url()).searchParams.get("document"),documentId);
  assert.deepEqual(errors,[]);
  const sourceImage=page.locator('img[alt^="Immutable source page"]');
  await sourceImage.waitFor({timeout:180000});
  await sourceImage.evaluate(async image=>{
    if(!image.complete)await new Promise((resolve,reject)=>{
      image.addEventListener("load",resolve,{once:true});image.addEventListener("error",reject,{once:true});
    });
    assertImage(image.naturalWidth>0);
    function assertImage(value){if(!value)throw new Error("Source image did not decode in the browser");}
  });
  const exportPath=`/api/workspace/v1/documents/${documentId}/topo-export`;
  const response=await page.evaluate(path=>fetch(path,{credentials:"same-origin"})
    .then(async result=>({status:result.status,body:await result.json()})),exportPath);
  if (!approved) {
    assert.equal(response.status,409);
    assert.equal(response.body.code,"topo_export_blocked");
    assert.equal(await page.getByRole("link",{name:"Download approved records"}).count(),0);
    console.log(JSON.stringify({browser:"passed",exportStatus:409,documentId,directBrowser}));
  } else {
    assert.equal(response.status,200);
    assert.equal(response.body.schemaVersion,"rockingest.topo-export.v2");
    assert.equal(response.body.review.status,"approved");
    const link=page.getByRole("link",{name:"Download approved records"});
    await link.waitFor({timeout:180000});
    const [download]=await Promise.all([page.waitForEvent("download"),link.click()]);
    const downloadedBytes=await readFile(await download.path());
    const artifact=JSON.parse(downloadedBytes.toString("utf8"));
    assert.deepEqual(artifact,response.body);
    if(downloadPath)await writeFile(downloadPath,downloadedBytes);
    if(oldRevisionId) {
      const retained=await page.evaluate(path=>fetch(path,{credentials:"same-origin"})
        .then(async result=>({status:result.status,body:await result.json()})),
      `${exportPath}/${oldRevisionId}`);
      assert.equal(retained.status,200);
      assert.equal(retained.body.schemaVersion,"rockingest.topo-export.v1");
      const retainedLink=page.locator(`a[href="${exportPath}/${oldRevisionId}"]`);
      await retainedLink.waitFor({timeout:180000});
      const [retainedDownload]=await Promise.all([page.waitForEvent("download"),retainedLink.click()]);
      const retainedBytes=await readFile(await retainedDownload.path());
      assert.deepEqual(JSON.parse(retainedBytes.toString("utf8")),retained.body);
    }
    console.log(JSON.stringify({browser:"passed",exportStatus:200,documentId,
      schemaVersion:artifact.schemaVersion,retainedV1Checked:Boolean(oldRevisionId),directBrowser}));
  }
} finally {
  await browser.close();
}
