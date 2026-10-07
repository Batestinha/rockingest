import leaseAssert from 'node:assert/strict';

/** Verify the actual probe predicate against PostgreSQL with read-only fixtures. */
export async function verifyPendingIngestionLeases(client, pendingProbe) {
  const fixtures=[
    {name:'queued foreground work',status:'queued',serviceClass:'foreground',expiry:null,foreground:1,background:0},
    {name:'interrupted run retains a valid lease',status:'processing',serviceClass:'foreground',expiry:'future',foreground:0,background:0},
    {name:'interrupted run becomes recoverable at expiry',status:'processing',serviceClass:'foreground',expiry:'now',foreground:1,background:0},
    {name:'expired background run retains its service class',status:'processing',serviceClass:'background',expiry:'past',foreground:0,background:1},
    {name:'legacy missing lease remains recoverable',status:'processing',serviceClass:'foreground',expiry:null,foreground:1,background:0},
    {name:'completed work never wakes ingestion',status:'completed',serviceClass:'foreground',expiry:'past',foreground:0,background:0},
    {name:'failed work never wakes ingestion',status:'failed',serviceClass:'background',expiry:'past',foreground:0,background:0},
    {name:'an empty queue remains empty',status:null,serviceClass:null,expiry:null,foreground:0,background:0},
  ];
  const checks=[];
  for(const fixture of fixtures){
    let executed=0;
    const database={query:async(sql,values)=>{
      leaseAssert.match(sql,/^SELECT EXISTS /u);
      leaseAssert.doesNotMatch(sql,/\b(INSERT|UPDATE|DELETE|FOR UPDATE)\b/u);
      if(!sql.includes('FROM ingestion_runs WHERE'))return {rows:[{pending:false}]};
      executed++;
      leaseAssert.equal(values.length,1);
      return client.query(`WITH ingestion_runs(status,service_class,lease_expires_at) AS (
        SELECT $2::text,$3::text,CASE $4::text
          WHEN 'future' THEN now()+interval '1 hour' WHEN 'now' THEN now()
          WHEN 'past' THEN now()-interval '1 hour' ELSE NULL END
        WHERE $2::text IS NOT NULL) ${sql}`,
        [...values,fixture.status,fixture.serviceClass,fixture.expiry]);
    }};
    const jobs=await pendingProbe(database);
    leaseAssert.equal(executed,2);
    leaseAssert.equal(jobs['rockingest-ingestion'].foreground.queued,fixture.foreground,fixture.name);
    leaseAssert.equal(jobs['rockingest-ingestion'].background.queued,fixture.background,fixture.name);
    checks.push({name:fixture.name,passed:true});
  }
  return checks;
}
