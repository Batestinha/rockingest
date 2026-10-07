import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { chmod, mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";

test("resumes a prepared source copy and stores only RockDB's bound hash and size receipt", async () => {
  const root=await mkdtemp(join(tmpdir(),"rockingest-source-copy-"));
  const priorEnvironment={...process.env};
  const priorFetch=globalThis.fetch;
  try{
    const directory=join(root,"sources"),path=join(directory,"prepared.pdf"),tokenPath=join(root,"token");
    await mkdir(directory);
    const bytes=Buffer.from("prepared parser input");
    const token="machine-transfer-token-0123456789abcdef";
    await writeFile(path,bytes);await writeFile(tokenPath,`${token}\n`);await chmod(tokenPath,0o400);
    const id=randomUUID(),sha256=createHash("sha256").update(bytes).digest("hex");
    Object.assign(process.env,{DATABASE_URL:"postgres://test:test@127.0.0.1:1/test",
      PLATFORM_API_ORIGIN:"https://platform.topomare.test",ROCKDB_API_ORIGIN:"https://rockdb.topomare.test",
      STORAGE_DIR:root,ROCKDB_SOURCE_COPY_ORIGIN:"https://rockdb-copy.test",
      ROCKDB_SOURCE_COPY_TOKEN_FILE:tokenPath});
    const [{pool},{transferPreparedSourcesOnce}]=await Promise.all([
      import("./db.js"),import("./sourceCopyTransfer.js")]);
    const database=pool as unknown as {query:(statement:string,values?:unknown[])=>Promise<{rows:Record<string,unknown>[]}>};
    const originalQuery=database.query;
    const inserts:unknown[][]=[];
    database.query=async(statement,values=[])=>{
      if(statement.includes("FROM source_documents d"))return {rows:[{id,sha256,storage_path:path}]};
      if(statement.includes("INSERT INTO source_copy_receipts")){inserts.push(values);return {rows:[]};}
      throw new Error(`Unexpected source-copy SQL: ${statement}`);
    };
    const unsigned={contract:"topomare.rockdb.source-copy.v1",sourceDocumentId:id,sha256,sizeBytes:bytes.length,
      objectKey:`source-copies/objects/${sha256}`,verifiedAt:"2026-09-23T00:00:00.000Z"};
    const receipt={...unsigned,receiptSha256:createHash("sha256").update(canonicalJson(unsigned)).digest("hex")};
    const transferred:Buffer[]=[];
    globalThis.fetch=async(input,options)=>{
      const url=String(input),method=options?.method;
      assert.equal((options?.headers as Record<string,string>).authorization,`Bearer ${token}`);
      if(method==="POST"&&url.endsWith(`/${id}`))return Response.json({offset:3,complete:false,receipt:null});
      if(method==="PUT"&&url.endsWith(`/chunks/3`)){
        const chunk=Buffer.from(options?.body as Buffer);transferred.push(chunk);
        assert.equal((options?.headers as Record<string,string>)["x-chunk-sha256"],
          createHash("sha256").update(chunk).digest("hex"));
        return Response.json({offset:bytes.length,complete:false,receipt:null});
      }
      if(method==="POST"&&url.endsWith("/complete"))return Response.json(receipt);
      throw new Error(`Unexpected transfer request: ${method} ${url}`);
    };
    try{
      await transferPreparedSourcesOnce();
      assert.deepEqual(Buffer.concat(transferred),bytes.subarray(3));
      assert.equal(inserts.length,1);
      assert.equal(inserts[0]?.[0],id);
      assert.equal(inserts[0]?.[1],sha256);
      assert.equal(inserts[0]?.[2],bytes.length);
      assert.deepEqual(JSON.parse(String(inserts[0]?.[3])),receipt);
    }finally{database.query=originalQuery;await pool.end();}
  }finally{
    globalThis.fetch=priorFetch;
    for(const key of ["DATABASE_URL","PLATFORM_API_ORIGIN","ROCKDB_API_ORIGIN","STORAGE_DIR",
      "ROCKDB_SOURCE_COPY_ORIGIN","ROCKDB_SOURCE_COPY_TOKEN_FILE"]){
      if(priorEnvironment[key]===undefined)delete process.env[key];else process.env[key]=priorEnvironment[key];
    }
    await rm(root,{recursive:true,force:true});
  }
});
