-- Resolve an unfinished workflow through its durable replacement chain.
-- Historical work and accepted child links stay immutable. A superseded leaf
-- with no successor remains incomplete; completed observations do not follow
-- later monitoring runs. Cycles fail closed instead of disappearing.
CREATE INDEX workflow_predecessor ON workflow_runs(predecessor_id) WHERE predecessor_id IS NOT NULL;

-- Resolve only the requested branch. Keeping the recursion behind a bounded
-- row estimate avoids expanding the full history inside every queue predicate.
CREATE FUNCTION rockingest_workflow_replacements(original uuid) RETURNS TABLE(run_id uuid)
LANGUAGE plpgsql STABLE ROWS 1 AS $$
BEGIN
RETURN QUERY WITH RECURSIVE lineage(id,path,cycle) AS (
  SELECT id,ARRAY[id],false FROM workflow_runs WHERE id=original
  UNION ALL
  SELECT next.id,lineage.path||next.id,next.id=ANY(lineage.path)
    FROM lineage JOIN workflow_runs current ON current.id=lineage.id
    JOIN workflow_runs next ON next.predecessor_id=current.id
      AND next.subject_kind=current.subject_kind AND next.subject_id=current.subject_id
    WHERE current.state='superseded' AND NOT lineage.cycle
)
SELECT DISTINCT lineage.id FROM lineage JOIN workflow_runs current ON current.id=lineage.id
WHERE lineage.cycle OR current.state<>'superseded' OR NOT EXISTS(
  SELECT 1 FROM workflow_runs next WHERE next.predecessor_id=current.id
    AND next.subject_kind=current.subject_kind AND next.subject_id=current.subject_id);
END $$;
REVOKE ALL ON FUNCTION rockingest_workflow_replacements(uuid) FROM PUBLIC;

CREATE VIEW workflow_replacements AS
SELECT original.id AS original_id,replacement.run_id FROM workflow_runs original,
LATERAL rockingest_workflow_replacements(original.id) replacement;

CREATE VIEW workflow_current_children AS
SELECT DISTINCT edge.parent_id,replacement.run_id AS child_id
FROM workflow_children edge,LATERAL rockingest_workflow_replacements(edge.child_id) replacement;

CREATE OR REPLACE VIEW workflow_prerequisites AS
SELECT t.id FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id
WHERE r.state='active' AND t.state='ready' AND t.available_at<=statement_timestamp()
  AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
    AND NOT EXISTS(SELECT 1 FROM workflow_results result WHERE result.task_id=d.prerequisite_id AND result.result_key=d.result_key))
  AND (t.kind<>'page.finalize' OR NOT EXISTS(SELECT 1 FROM workflow_tasks page_work
    WHERE page_work.run_id=t.run_id AND page_work.id<>t.id AND page_work.state<>'completed'
      AND page_work.input->>'sourcePageId'=t.input->>'sourcePageId'))
  AND (t.kind<>'source.finalize' OR (r.discovery_closed_at IS NOT NULL
    AND NOT EXISTS(SELECT 1 FROM workflow_tasks other WHERE other.run_id=t.run_id AND other.id<>t.id AND other.state<>'completed')
    AND NOT EXISTS(SELECT 1 FROM workflow_current_children c JOIN workflow_runs child ON child.id=c.child_id
      WHERE c.parent_id=t.run_id AND child.state<>'completed')));

CREATE OR REPLACE VIEW workflow_progress AS
SELECT r.id AS run_id,r.subject_kind,r.subject_id,r.state,r.accepted_at,r.started_at,r.last_progress_at,
  r.discovery_closed_at,r.completed_at,
  count(t.id)::integer AS total_tasks,
  count(t.id) FILTER(WHERE t.state='completed')::integer AS completed_tasks,
  count(t.id) FILTER(WHERE t.state<>'completed')::integer AS remaining_tasks,
  count(t.id) FILTER(WHERE t.runnable)::integer AS ready_tasks,
  count(t.id) FILTER(WHERE t.state='running')::integer AS running_tasks,
  count(t.id) FILTER(WHERE t.state='external' OR (t.state<>'completed' AND t.blocked_reason IN('agent_assignment_unavailable','agent_auth_unavailable')))::integer AS external_blocks,
  count(t.id) FILTER(WHERE t.state='defective')::integer AS defects,
  min(CASE WHEN t.state IN('retrying','external','defective') THEN t.available_at ELSE t.provider_retry_at END) AS next_action_at,
  (SELECT count(*)::integer FROM workflow_current_children c JOIN workflow_runs child ON child.id=c.child_id
    WHERE c.parent_id=r.id AND child.state<>'completed') AS remaining_children
FROM workflow_runs r LEFT JOIN workflow_task_progress t ON t.run_id=r.id GROUP BY r.id;

-- Reuse the same replacement projection at the final atomic completion check.
CREATE OR REPLACE FUNCTION rockingest_workflow(action text, args jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
  run workflow_runs;
  task workflow_tasks;
  prior workflow_results;
  item jsonb;
  owner_token uuid;
  dependency uuid;
  dependency_key text;
  at_time timestamptz := clock_timestamp();
  affected integer := 0;
  seconds integer;
  next_state text;
  recovery_reason text;
  recovery_class text;
  previous_dispatch timestamptz;
BEGIN
  IF jsonb_typeof(args) IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION 'workflow arguments must be an object';
  END IF;
  IF action='start' THEN
    -- Serializes retries and fresh runs of the same source, without locking
    -- unrelated sources or changing the original acceptance timestamp.
    PERFORM pg_advisory_xact_lock(hashtext('rockingest-workflow-source'),hashtext(args->>'subjectId'));
    SELECT * INTO run FROM workflow_runs WHERE id=(args->>'id')::uuid;
    IF FOUND THEN
      IF (run.subject_kind,run.subject_id,run.input_key,run.accepted_at,run.predecessor_id) IS DISTINCT FROM
         (args->>'subjectKind',(args->>'subjectId')::uuid,args->>'inputKey',(args->>'acceptedAt')::timestamptz,(args->>'predecessorId')::uuid) THEN
        RAISE EXCEPTION 'workflow identity conflict';
      END IF;
      RETURN to_jsonb(run);
    END IF;
    IF args->>'predecessorId' IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM workflow_runs WHERE id=(args->>'predecessorId')::uuid
        AND subject_kind=args->>'subjectKind' AND subject_id=(args->>'subjectId')::uuid AND state IN ('completed','superseded')
    ) THEN RAISE EXCEPTION 'workflow predecessor must be an ended run of this source'; END IF;
    INSERT INTO workflow_runs(id,subject_kind,subject_id,input_key,accepted_at,predecessor_id)
      VALUES((args->>'id')::uuid,args->>'subjectKind',(args->>'subjectId')::uuid,args->>'inputKey',
        (args->>'acceptedAt')::timestamptz,(args->>'predecessorId')::uuid) RETURNING * INTO run;
    INSERT INTO workflow_events(run_id,event) VALUES(run.id,'started');
    RETURN to_jsonb(run);
  ELSIF action IN ('enqueue','child','seal','supersede','suspend','resume') THEN
    IF action='child' THEN PERFORM pg_advisory_xact_lock(hashtext('rockingest-workflow-children'),0); END IF;
    SELECT * INTO STRICT run FROM workflow_runs WHERE id=(args->>'runId')::uuid FOR NO KEY UPDATE;
    IF (action='resume' AND run.state='active') OR (action='suspend' AND run.state='suspended') THEN RETURN to_jsonb(run); END IF;
    IF action='resume' AND run.state='suspended' THEN
      UPDATE workflow_runs SET state='active' WHERE id=run.id RETURNING * INTO run;
      INSERT INTO workflow_events(run_id,event,reason,interruption_class) VALUES(run.id,'resumed',args->>'reason','working');
      PERFORM pg_notify('rockingest_workflow_ready','resumed');
      RETURN to_jsonb(run);
    END IF;
    IF run.state<>'active' AND NOT (action IN ('enqueue','supersede') AND run.state='suspended') THEN
      RAISE EXCEPTION 'workflow is not active';
    END IF;
    IF action='enqueue' THEN
      SELECT * INTO task FROM workflow_tasks WHERE run_id=run.id AND task_key=args->>'key';
      IF FOUND THEN
        IF (task.kind,task.executor,task.service_class,task.input) IS DISTINCT FROM
           (args->>'kind',args->>'executor',args->>'serviceClass',args->'input') OR
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',prerequisite_id,'resultKey',result_key) ORDER BY prerequisite_id,result_key),'[]')
              FROM workflow_dependencies WHERE workflow_dependencies.task_id=task.id) IS DISTINCT FROM
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',id,'resultKey',key) ORDER BY id,key),'[]') FROM (
              SELECT DISTINCT (CASE WHEN jsonb_typeof(value)='string' THEN value#>>'{}' ELSE value->>'taskId' END)::uuid AS id,
                CASE WHEN jsonb_typeof(value)='string' THEN '$complete' ELSE COALESCE(value->>'resultKey','$complete') END AS key
                FROM jsonb_array_elements(COALESCE(args->'dependencies','[]'))) dependencies) THEN
          RAISE EXCEPTION 'workflow task identity conflict';
        END IF;
        RETURN to_jsonb(task);
      END IF;
      INSERT INTO workflow_tasks(run_id,task_key,kind,executor,service_class,input,state)
        VALUES(run.id,args->>'key',args->>'kind',args->>'executor',args->>'serviceClass',args->'input','waiting')
        RETURNING * INTO task;
      -- Only an unclaimed NEW task can acquire prerequisites. This construction
      -- makes dependency cycles impossible, including cross-run dependencies.
      FOR item IN SELECT value FROM jsonb_array_elements(COALESCE(args->'dependencies','[]')) LOOP
        dependency := (CASE WHEN jsonb_typeof(item)='string' THEN item#>>'{}' ELSE item->>'taskId' END)::uuid;
        dependency_key := CASE WHEN jsonb_typeof(item)='string' THEN '$complete' ELSE COALESCE(item->>'resultKey','$complete') END;
        INSERT INTO workflow_dependencies(task_id,prerequisite_id,result_key) VALUES(task.id,dependency,dependency_key) ON CONFLICT DO NOTHING;
      END LOOP;
      IF NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=task.id
          AND NOT EXISTS(SELECT 1 FROM workflow_results o WHERE o.task_id=d.prerequisite_id AND o.result_key=d.result_key)) THEN
        UPDATE workflow_tasks SET state='ready' WHERE id=task.id RETURNING * INTO task;
        PERFORM pg_notify('rockingest_workflow_ready',task.executor);
      END IF;
      IF args ? 'retryAt' THEN
        IF args->>'reason' IS NULL OR args->>'interruptionClass' IS NULL OR
          args->>'interruptionClass' NOT IN('working','defective','external') OR args->>'retryAt' IS NULL THEN
          RAISE EXCEPTION 'scheduled workflow recovery requires a classified reason';
        END IF;
        UPDATE workflow_tasks SET state=CASE args->>'interruptionClass' WHEN 'defective' THEN 'defective'
          WHEN 'external' THEN 'external' ELSE 'retrying' END,
          available_at=(args->>'retryAt')::timestamptz,reason=args->>'reason',interruption_class=args->>'interruptionClass'
          WHERE id=task.id RETURNING * INTO task;
        INSERT INTO workflow_events(run_id,task_id,event,reason,interruption_class,evidence)
          VALUES(run.id,task.id,'recovery_registered',task.reason,task.interruption_class,
            jsonb_build_object('retryAt',task.available_at));
      END IF;
      INSERT INTO workflow_events(run_id,task_id,event) VALUES(run.id,task.id,'enqueued');
      RETURN to_jsonb(task);
    ELSIF action='child' THEN
      IF run.discovery_closed_at IS NOT NULL THEN RAISE EXCEPTION 'workflow discovery is closed'; END IF;
      IF EXISTS(WITH RECURSIVE descendants(id) AS (
        SELECT (args->>'childId')::uuid UNION SELECT c.child_id FROM workflow_current_children c JOIN descendants d ON c.parent_id=d.id
      ) SELECT 1 FROM descendants WHERE id=run.id) THEN RAISE EXCEPTION 'workflow child cycle'; END IF;
      INSERT INTO workflow_children(parent_id,child_id) VALUES(run.id,(args->>'childId')::uuid) ON CONFLICT DO NOTHING;
      RETURN to_jsonb(run);
    ELSIF action='seal' THEN
      IF run.discovery_closed_at IS NULL THEN
        UPDATE workflow_runs SET discovery_closed_at=at_time,last_progress_at=at_time WHERE id=run.id RETURNING * INTO run;
        INSERT INTO workflow_events(run_id,event,evidence) VALUES(run.id,'discovery_closed',COALESCE(args->'evidence','{}'));
      END IF;
      RETURN to_jsonb(run);
    ELSIF action='suspend' THEN
      -- Fence active claims even if the run is resumed before their old lease
      -- expires. A paused worker must never regain publication authority.
      UPDATE workflow_runs SET state='suspended',claim_epoch=claim_epoch+1 WHERE id=run.id RETURNING * INTO run;
      INSERT INTO workflow_events(run_id,event,reason,interruption_class) VALUES(run.id,'suspended',args->>'reason','working');
      RETURN to_jsonb(run);
    ELSE
      UPDATE workflow_runs SET state='superseded' WHERE id=run.id RETURNING * INTO run;
      INSERT INTO workflow_events(run_id,event,reason) VALUES(run.id,'superseded',args->>'reason');
      RETURN to_jsonb(run);
    END IF;
  ELSIF action='retry' THEN
    SELECT * INTO STRICT task FROM workflow_tasks WHERE id=(args->>'taskId')::uuid FOR NO KEY UPDATE;
    SELECT * INTO STRICT run FROM workflow_runs WHERE id=task.run_id FOR NO KEY UPDATE;
    IF run.state NOT IN ('active','suspended') THEN RAISE EXCEPTION 'workflow is not active'; END IF;
    IF task.state IN ('ready','waiting') THEN RETURN to_jsonb(task); END IF;
    IF task.state NOT IN ('retrying','external','defective') THEN
      RAISE EXCEPTION 'only deferred work can be retried';
    END IF;
    UPDATE workflow_tasks SET state='waiting',available_at=at_time,reason=NULL,interruption_class=NULL
      WHERE id=task.id RETURNING * INTO task;
    INSERT INTO workflow_events(run_id,task_id,event,reason,interruption_class)
      VALUES(run.id,task.id,'retry_requested','operator_requested_retry','working');
    PERFORM pg_notify('rockingest_workflow_ready',task.executor);
    RETURN to_jsonb(task);
  ELSIF action IN ('claim','peek') THEN
    owner_token := (args->>'token')::uuid;
    seconds := (args->>'leaseSeconds')::integer;
    IF action='claim' AND (owner_token IS NULL OR seconds IS NULL OR seconds NOT BETWEEN 1 AND 900) THEN
      RAISE EXCEPTION 'invalid workflow lease';
    END IF;
    -- The caller must acquire the session guard before invoking claim. It is
    -- also the caller's responsibility to close/unlock it in every exit path.
    IF action='claim' AND NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted AND pid=pg_backend_pid()
        AND classid=hashtext('rockingest-workflow-claim')::oid AND objid=hashtext(owner_token::text)::oid AND objsubid=2
        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())) THEN
      RAISE EXCEPTION 'workflow claim requires its session owner';
    END IF;
    IF EXISTS(SELECT 1 FROM workflow_attempts WHERE workflow_attempts.token=owner_token) THEN
      RAISE EXCEPTION 'workflow claim token already used';
    END IF;
    SELECT t.* INTO task FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id
      JOIN workflow_runnable runnable ON runnable.id=t.id
      -- Keep the state predicate on the locked row itself. PostgreSQL's
      -- EvalPlanQual must reject a row claimed since this statement's snapshot;
      -- the joined runnable view alone can still see its old ready version.
      WHERE t.state='ready' AND t.available_at<=at_time AND r.state='active'
        AND t.executor=args->>'executor' AND t.service_class=args->>'serviceClass'
        AND (args->>'kind' IS NULL OR t.kind=args->>'kind')
        AND (args->>'taskId' IS NULL OR t.id=(args->>'taskId')::uuid)
        AND (args->>'sourceDocumentId' IS NULL OR t.input->>'sourceDocumentId'=args->>'sourceDocumentId')
      -- A turn belongs to this executor and service class. Preparation,
      -- evidence and review cannot consume another stage's source turn.
      -- Include completed tasks so fresh page fan-out retains its source's
      -- previous service. The index bounds each latest-dispatch lookup.
      ORDER BY (SELECT served.last_dispatched_at FROM workflow_tasks served
        WHERE served.run_id=t.run_id AND served.executor=t.executor
          AND served.service_class=t.service_class AND served.last_dispatched_at IS NOT NULL
        ORDER BY served.last_dispatched_at DESC LIMIT 1) ASC NULLS FIRST,
        t.last_dispatched_at ASC NULLS FIRST,t.created_at,t.id
      FOR NO KEY UPDATE OF t SKIP LOCKED LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF action='peek' THEN RETURN to_jsonb(task); END IF;
    SELECT * INTO run FROM workflow_runs WHERE id=task.run_id AND state='active' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    previous_dispatch := task.last_dispatched_at;
    UPDATE workflow_tasks SET state='running',attempt=attempt+1,claim_token=owner_token,claim_epoch=run.claim_epoch,
      lease_expires_at=at_time+make_interval(secs=>seconds),heartbeat_at=at_time,last_dispatched_at=at_time,
      reason=NULL,interruption_class=NULL WHERE id=task.id RETURNING * INTO task;
    INSERT INTO workflow_attempts(token,task_id,ordinal) VALUES(owner_token,task.id,task.attempt);
    UPDATE workflow_runs SET last_dispatched_at=at_time WHERE id=task.run_id;
    INSERT INTO workflow_events(run_id,task_id,attempt_token,event,evidence)
      VALUES(task.run_id,task.id,owner_token,'claimed',jsonb_build_object('previousDispatchedAt',previous_dispatch));
    RETURN to_jsonb(task);
  ELSIF action='reconcile' THEN
    -- Bounded and index-supported. No scan of model passes or evidence history.
    FOR task IN SELECT t.* FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id WHERE r.state='active'
      AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
        AND NOT EXISTS(SELECT 1 FROM workflow_results result WHERE result.task_id=d.prerequisite_id AND result.result_key=d.result_key)) AND (
        (t.state='running' AND (t.claim_epoch IS DISTINCT FROM r.claim_epoch OR NOT rockingest_workflow_claim_live(t.claim_token,t.lease_expires_at))) OR
        (t.state IN ('retrying','external','defective') AND t.available_at<=at_time) OR
        (t.state='waiting' AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
          AND NOT EXISTS(SELECT 1 FROM workflow_results o WHERE o.task_id=d.prerequisite_id AND o.result_key=d.result_key))))
      ORDER BY t.available_at,t.id FOR NO KEY UPDATE OF t SKIP LOCKED LIMIT 256 LOOP
      recovery_reason := 'prerequisite_or_retry_due';
      recovery_class := NULL;
      IF task.state='running' THEN
        IF EXISTS(SELECT 1 FROM workflow_runs r WHERE r.id=task.run_id AND r.claim_epoch IS DISTINCT FROM task.claim_epoch) THEN
          recovery_reason := 'run_resumed'; -- suspension already recorded the interruption
        ELSE
          recovery_reason := 'executor_lost';
          recovery_class := 'defective';
        END IF;
      END IF;
      UPDATE workflow_tasks SET state='ready',lease_expires_at=NULL,available_at=at_time,
        reason=recovery_reason,interruption_class=recovery_class WHERE id=task.id;
      INSERT INTO workflow_events(run_id,task_id,attempt_token,event,reason,interruption_class)
        VALUES(task.run_id,task.id,task.claim_token,'ready',recovery_reason,recovery_class);
      PERFORM pg_notify('rockingest_workflow_ready',task.executor);
      affected := affected+1;
    END LOOP;
    RETURN jsonb_build_object('released',affected);
  ELSIF action IN ('assert','heartbeat','checkpoint','finish','defer') THEN
    owner_token := (args->>'token')::uuid;
    SELECT * INTO STRICT task FROM workflow_tasks WHERE id=(args->>'taskId')::uuid FOR NO KEY UPDATE;
    -- Taking the run lock also serializes finalization and new obligations.
    SELECT * INTO STRICT run FROM workflow_runs WHERE id=task.run_id FOR NO KEY UPDATE;
    IF action='finish' AND task.state='completed' AND task.claim_token=owner_token THEN
      SELECT * INTO STRICT prior FROM workflow_results WHERE workflow_results.task_id=task.id AND result_key='$complete';
      IF prior.sha256 IS DISTINCT FROM args->>'sha256' OR prior.evidence IS DISTINCT FROM args->'evidence'
         OR prior.successors IS DISTINCT FROM COALESCE(args->'successors','[]') THEN
        RAISE EXCEPTION 'workflow completion conflict';
      END IF;
      RETURN to_jsonb(task);
    END IF;
    IF run.state<>'active' OR task.state<>'running' OR task.claim_token IS DISTINCT FROM owner_token OR task.claim_epoch IS DISTINCT FROM run.claim_epoch OR
       NOT rockingest_workflow_claim_live(owner_token,task.lease_expires_at) THEN
      RAISE EXCEPTION 'workflow claim lost' USING ERRCODE='55000';
    END IF;
    IF action='assert' THEN RETURN to_jsonb(task);
    ELSIF action='heartbeat' THEN
      seconds := (args->>'leaseSeconds')::integer;
      IF seconds IS NULL OR seconds NOT BETWEEN 1 AND 900 THEN RAISE EXCEPTION 'invalid workflow lease'; END IF;
      UPDATE workflow_tasks SET heartbeat_at=at_time,lease_expires_at=at_time+make_interval(secs=>seconds)
        WHERE id=task.id RETURNING * INTO task;
      RETURN to_jsonb(task);
    ELSIF action IN ('checkpoint','finish') THEN
      IF action='checkpoint' AND (args->>'key' IS NULL OR args->>'key'='$complete') THEN
        RAISE EXCEPTION 'invalid workflow checkpoint key';
      END IF;
      SELECT * INTO prior FROM workflow_results WHERE workflow_results.task_id=task.id
        AND result_key=CASE WHEN action='finish' THEN '$complete' ELSE args->>'key' END;
      IF FOUND THEN
        IF prior.sha256 IS DISTINCT FROM args->>'sha256' OR prior.evidence IS DISTINCT FROM args->'evidence' THEN
          RAISE EXCEPTION 'workflow result conflict';
        END IF;
      ELSE
        INSERT INTO workflow_results(task_id,result_key,attempt_token,sha256,evidence,successors)
          VALUES(task.id,CASE WHEN action='finish' THEN '$complete' ELSE args->>'key' END,owner_token,args->>'sha256',args->'evidence',
            CASE WHEN action='finish' THEN COALESCE(args->'successors','[]') ELSE '[]' END);
        UPDATE workflow_tasks SET last_progress_at=at_time,progress_units=progress_units+1 WHERE id=task.id;
        UPDATE workflow_runs SET last_progress_at=at_time WHERE id=run.id;
        INSERT INTO workflow_events(run_id,task_id,attempt_token,event,evidence)
          VALUES(run.id,task.id,owner_token,'progress',jsonb_build_object('key',COALESCE(args->>'key','$complete'),'sha256',args->>'sha256'));
      END IF;
      IF action='finish' THEN
        FOR item IN SELECT value FROM jsonb_array_elements(COALESCE(args->'successors','[]')) LOOP
          PERFORM rockingest_workflow('enqueue',item||jsonb_build_object('runId',run.id,
            'dependencies',COALESCE(item->'dependencies','[]')||jsonb_build_array(task.id)));
        END LOOP;
        IF task.kind='source.finalize' THEN
          IF run.discovery_closed_at IS NULL OR EXISTS(SELECT 1 FROM workflow_tasks WHERE run_id=run.id AND id<>task.id AND state<>'completed')
             OR EXISTS(SELECT 1 FROM workflow_current_children c JOIN workflow_runs r ON r.id=c.child_id WHERE c.parent_id=run.id AND r.state<>'completed') THEN
            RAISE EXCEPTION 'workflow has remaining automated obligations';
          END IF;
          UPDATE workflow_runs SET state='completed',completed_at=at_time WHERE id=run.id;
        END IF;
        UPDATE workflow_tasks SET state='completed',completed_at=at_time,lease_expires_at=NULL WHERE id=task.id RETURNING * INTO task;
        INSERT INTO workflow_events(run_id,task_id,attempt_token,event) VALUES(run.id,task.id,owner_token,'completed');
      ELSE SELECT * INTO task FROM workflow_tasks WHERE id=task.id;
      END IF;
      -- A checked page can release its own presentation/review while extraction
      -- continues on the rest of the source. Both paths use the same receipt
      -- dependency rule; there is no document-wide gate hidden in a worker.
      UPDATE workflow_tasks t SET state='ready',available_at=at_time
        WHERE t.state='waiting' AND EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id AND d.prerequisite_id=task.id)
          AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
            AND NOT EXISTS(SELECT 1 FROM workflow_results o WHERE o.task_id=d.prerequisite_id AND o.result_key=d.result_key));
      PERFORM pg_notify('rockingest_workflow_ready',task.executor);
      RETURN to_jsonb(task);
    ELSE
      next_state := args->>'state';
      IF next_state IS NULL OR next_state NOT IN ('ready','retrying','external','defective') OR args->>'reason' IS NULL
         OR args->>'interruptionClass' IS NULL OR (next_state<>'ready' AND (args->>'retryAt')::timestamptz IS NULL) THEN
        RAISE EXCEPTION 'workflow deferral needs a classified reason and next action time';
      END IF;
      -- An allocation may expire between selecting a source and its first
      -- useful unit. Preserve that source's previous turn on an orderly empty
      -- yield. Crashes and other deferrals retain their dispatch ordering, so
      -- a failing source cannot repeatedly jump ahead of healthy peers.
      IF next_state='ready' AND args->>'reason'='quantum_complete' AND NOT EXISTS(
          SELECT 1 FROM workflow_results WHERE task_id=task.id AND attempt_token=owner_token) THEN
        SELECT evidence INTO item FROM workflow_events WHERE attempt_token=owner_token AND event='claimed';
        -- Older claims lack this field; their original order remains intact.
        IF item ? 'previousDispatchedAt' THEN
          UPDATE workflow_tasks SET last_dispatched_at=(item->>'previousDispatchedAt')::timestamptz WHERE id=task.id;
        END IF;
      END IF;
      UPDATE workflow_tasks SET state=next_state,lease_expires_at=NULL,reason=args->>'reason',
        interruption_class=args->>'interruptionClass',available_at=COALESCE((args->>'retryAt')::timestamptz,at_time)
        WHERE id=task.id RETURNING * INTO task;
      INSERT INTO workflow_events(run_id,task_id,attempt_token,event,reason,interruption_class,evidence)
        VALUES(run.id,task.id,owner_token,'deferred',task.reason,task.interruption_class,jsonb_build_object('retryAt',task.available_at,'state',task.state));
      IF next_state='ready' THEN PERFORM pg_notify('rockingest_workflow_ready',task.executor); END IF;
      RETURN to_jsonb(task);
    END IF;
  ELSE RAISE EXCEPTION 'unknown workflow action: %',action;
  END IF;
END $$;

CREATE OR REPLACE FUNCTION register_ingestion_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  workflow uuid;
  source source_documents;
  task jsonb;
  predecessor uuid;
  accepted timestamptz;
  subject_kind text;
  subject_id uuid;
  ended_cycle record;
  child record;
BEGIN
  SELECT * INTO STRICT source FROM source_documents WHERE id=NEW.source_document_id FOR UPDATE;
  workflow := NEW.workflow_run_id;
  IF workflow IS NULL THEN
    SELECT c.workflow_run_id INTO workflow FROM source_captures c JOIN workflow_runs w ON w.id=c.workflow_run_id
      WHERE c.source_document_id=NEW.source_document_id AND w.state='active'
        AND NOT EXISTS(SELECT 1 FROM ingestion_runs prior WHERE prior.workflow_run_id=w.id)
      ORDER BY c.created_at DESC,c.id DESC LIMIT 1;
  END IF;
  IF workflow IS NULL THEN
    -- The existing source-cycle trigger ends earlier cycles AFTER insertion.
    -- Fence them here before starting a fresh workflow, in the same transaction,
    -- so explicit reprocessing cannot collide with its still-active predecessor.
    FOR ended_cycle IN UPDATE source_cycles SET state='ended',
      ended_at=GREATEST(clock_timestamp(),created_at + interval '1 microsecond')
      WHERE source_document_id=NEW.source_document_id AND state<>'ended' RETURNING id,ended_at LOOP
      UPDATE ingestion_runs SET status='failed',error_message='superseded_by_new_cycle',completed_at=ended_cycle.ended_at
        WHERE id=ended_cycle.id AND status IN ('queued','processing');
      INSERT INTO source_cycle_events(cycle_id,event_kind,details,created_at)
        VALUES(ended_cycle.id,'ended',jsonb_build_object('reason','superseded_by_later_run','nextCycleId',NEW.id),ended_cycle.ended_at);
    END LOOP;
    SELECT w.id,w.accepted_at,w.subject_kind,w.subject_id INTO predecessor,accepted,subject_kind,subject_id FROM workflow_runs w
      JOIN ingestion_runs r ON r.workflow_run_id=w.id WHERE r.source_document_id=NEW.source_document_id
      ORDER BY w.started_at DESC,w.id DESC LIMIT 1;
    workflow := gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind',COALESCE(subject_kind,'document'),
      'subjectId',COALESCE(subject_id,NEW.source_document_id),'inputKey',source.sha256,
      'acceptedAt',COALESCE(accepted,source.created_at),'predecessorId',predecessor));
    -- Re-extracting the same immutable document retains its accepted files.
    -- Publish these links before sealing discovery, in this same transaction.
    IF predecessor IS NOT NULL AND EXISTS(SELECT 1 FROM workflow_runs WHERE id=predecessor AND state='superseded') THEN
      FOR child IN SELECT child_id FROM workflow_children WHERE parent_id=predecessor ORDER BY child_id LOOP
        PERFORM rockingest_workflow('child',jsonb_build_object('runId',workflow,'childId',child.child_id));
      END LOOP;
    END IF;
    PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('sourceDocumentId',NEW.source_document_id)));
  END IF;
  IF EXISTS(SELECT 1 FROM ingestion_runs prior WHERE prior.workflow_run_id=workflow) THEN
    RAISE EXCEPTION 'a fresh extraction requires a fresh processing workflow';
  END IF;
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','extract:'||NEW.id,
    'kind','source.extract','executor',CASE WHEN source.source_kind='web_snapshot' THEN 'rockingest-web-extraction' ELSE 'rockingest-ingestion' END,
    'serviceClass',NEW.service_class,'input',jsonb_build_object('ingestionRunId',NEW.id,'sourceDocumentId',NEW.source_document_id,'sourceSha256',source.sha256)));
  NEW.workflow_run_id := workflow;
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION cancel_source_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE item record;
BEGIN
  FOR item IN WITH RECURSIVE tree(id) AS(SELECT run_id FROM workflow_replacements WHERE original_id=NEW.workflow_run_id UNION
      SELECT child.child_id FROM workflow_current_children child JOIN tree ON tree.id=child.parent_id)
    SELECT run.id FROM workflow_runs run JOIN tree ON tree.id=run.id
      WHERE run.state IN ('active','suspended') ORDER BY run.id LOOP
    PERFORM rockingest_workflow('supersede',jsonb_build_object('runId',item.id,'reason','source_cancelled'));
  END LOOP;
  RETURN NEW;
END $$;
