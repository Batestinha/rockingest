import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {z} from 'zod';
import {MAX_CODEX_OUTPUT_BYTES,prepareCodexWorkspace,reclaimCodexTree,codexChildProcessOptions} from './codexChildProcess.js';
import {remainingCandidateBudget} from './candidateReviewQuantum.js';

export interface CandidateAgentConfig {
  timeoutSeconds:number;
  deadline?:number;
  lastAttempt?:Record<string,unknown>;
}

export async function runCodexExec(
  config: CandidateAgentConfig,
  promptInput: string | ((workspace: string) => Promise<string>),
  attempt: {jobId:string;task:string}
): Promise<string> {
  const workspace = await mkdtemp(path.join(tmpdir(), "agent-candidates-"));
  try {
    delete config.lastAttempt;
    const prompt = typeof promptInput === "string" ? promptInput : await promptInput(workspace);
    await prepareCodexWorkspace(workspace, codexChildProcessOptions(), { writable: false });
    const { readdir } = await import("node:fs/promises");
    const images: string[] = [];
    for (const directory of [workspace, path.join(workspace, 'rendered-page-images')]) {
      let entries;
      try { entries = await readdir(directory, {withFileTypes:true}); }
      catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue; throw error; }
      for (const entry of entries) if (entry.isFile() && /\.(png|jpe?g|webp)$/iu.test(entry.name))
        images.push(path.join(directory, entry.name));
    }
    const timeoutSeconds=config.deadline===undefined?config.timeoutSeconds:remainingCandidateBudget(config.deadline);
    const response = await new Promise<string>((resolve, reject) => {
      const child = spawn("/app/.venv/bin/python", ["-m", "climbing_ingest_worker.agent_runtime"], {
        stdio: ["pipe", "pipe", "pipe"], detached: true,
        env: { ...process.env, PYTHONPATH: "/app/workers/ingestion/src" }
      });
      let output = "";
      let errorCode = "";
      const kill = () => { if(child.pid)try { process.kill(-child.pid, "SIGKILL"); } catch { /* Already reaped. */ } };
      const timeout = setTimeout(() => { kill(); reject(new Error("agent_timeout")); }, (timeoutSeconds+30)*1000);
      child.stdout.on("data", (chunk: Buffer) => {
        output += chunk.toString();
        if(Buffer.byteLength(output)>MAX_CODEX_OUTPUT_BYTES) { kill(); reject(new Error("agent_output_too_large")); }
      });
      child.stderr.on("data", (chunk: Buffer) => { errorCode = (errorCode+chunk.toString()).slice(-200); });
      child.once("error", error => {clearTimeout(timeout);reject(error);});
      child.once("close", code => {clearTimeout(timeout); if(code===0)resolve(output); else reject(new Error(
        /^agent_[a-z_]+$|^subscription_rate_limited$/u.test(errorCode)?errorCode:"agent_execution_failed"));});
      child.stdin.on("error", error=>{if((error as NodeJS.ErrnoException).code!=="EPIPE")reject(error);});
      child.stdin.end(JSON.stringify({task:attempt.task,jobId:attempt.jobId,cwd:workspace,prompt,
        images,timeoutSeconds}));
    });
    const result = z.object({text:z.string(),metadata:z.object({provider:z.string(),accessType:z.string(),
      model:z.string(),connectionId:z.string().uuid(),callId:z.string().uuid(),settingsRevision:z.number()})}).passthrough().parse(JSON.parse(response));
    config.lastAttempt=result.metadata;
    return result.text;
  } finally {
    // The provider reads a child-owned, non-writable tree. Production grants
    // CHOWN, not DAC_OVERRIDE/FOWNER; reclaim it before deleting its contents.
    await reclaimCodexTree(workspace);
    await rm(workspace, {recursive:true,force:true});
  }
}

