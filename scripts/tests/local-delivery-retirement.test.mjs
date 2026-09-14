import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, writeFile, chmod, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
const root=fileURLToPath(new URL("../../",import.meta.url));
test("local signature trust accepts only the two profiled root trust files",()=>{
  for(const [value,allowed] of [
    ["/etc/topomare/trust/local-release.allowed-signers",true],
    ["/etc/topomare/trust/host-local-release.allowed-signers",true],
    ["/tmp/host-local-release.allowed-signers",false],
    ["/etc/topomare/trust/../foreign.allowed-signers",false],
    ["/etc/topomare/trust/foreign.allowed-signers",false],
  ]) {
    const result=spawnSync("bash",["-c",'source "$1"; local_release_trust_path "$2"',"verify",
      path.join(root,"ops/production/local-release-signature.sh"),value]);
    assert.equal(result.status===0,allowed);
  }
});
test("retired standalone activation rejects requests before touching host state",()=>{
  for(const args of [[],["/tmp/release"],["/tmp/release","activate"],["/tmp/release","--stage-only","extra"]]) {
    const result=spawnSync("bash",[path.join(root,"ops/production/host-deploy-release.sh"),...args],{encoding:"utf8"});
    assert.equal(result.status,64);
    assert.match(result.stderr,/standalone activation is retired/);
  }
});
test("legacy GitHub delivery is refused before reading its envelope or credentials",async()=>{
  const temporary=await mkdtemp(path.join(os.tmpdir(),"rockingest-retired-delivery-"));
  try {
    await writeFile(path.join(temporary,"id"),'#!/bin/sh\nprintf "0\\n"\n');
    await chmod(path.join(temporary,"id"),0o755);
    const result=spawnSync("bash",[path.join(root,"ops/production/restricted-deploy-launcher")],{
      encoding:"utf8",input:"must not be read",env:{PATH:`${temporary}:/usr/bin:/bin`,SSH_ORIGINAL_COMMAND:"rockingest-deploy"}});
    assert.equal(result.status,64);
    assert.match(result.stderr,/GitHub delivery is retired/);
  } finally { await rm(temporary,{recursive:true,force:true}); }
});
