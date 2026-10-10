-- One transactional scheduling contract for Python workers, the API and the
-- host admission probe. Domain tables remain immutable evidence/output stores.
-- This migration is additive: historical runs are not silently reclassified.
CREATE TABLE workflow_runs (
  id uuid PRIMARY KEY,
  subject_kind text NOT NULL CHECK (subject_kind IN ('capture','web_source','document','provider','repair')),
  subject_id uuid NOT NULL,
  input_key text NOT NULL CHECK (length(input_key) BETWEEN 1 AND 512),
  predecessor_id uuid REFERENCES workflow_runs(id),
  state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','suspended','completed','superseded')),
  claim_epoch bigint NOT NULL DEFAULT 0,
  accepted_at timestamptz NOT NULL,
  started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  discovery_closed_at timestamptz,
  last_progress_at timestamptz,
  last_dispatched_at timestamptz,
  completed_at timestamptz,
  CHECK ((state='completed')=(completed_at IS NOT NULL))
);
CREATE UNIQUE INDEX workflow_one_active_subject ON workflow_runs(subject_kind,subject_id) WHERE state IN ('active','suspended');

CREATE TABLE workflow_tasks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES workflow_runs(id),
  task_key text NOT NULL CHECK (length(task_key) BETWEEN 1 AND 512),
  kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_.]{1,63}$'),
  executor text NOT NULL CHECK (executor ~ '^[a-z][a-z0-9_-]{1,95}$'),
  service_class text NOT NULL CHECK (service_class IN ('foreground','background')),
  input jsonb NOT NULL CHECK (jsonb_typeof(input)='object'),
  state text NOT NULL CHECK (state IN ('waiting','ready','running','retrying','external','defective','completed')),
  available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  attempt integer NOT NULL DEFAULT 0 CHECK (attempt>=0),
  claim_token uuid,
  claim_epoch bigint,
  lease_expires_at timestamptz,
  heartbeat_at timestamptz,
  last_progress_at timestamptz,
  progress_units integer NOT NULL DEFAULT 0 CHECK (progress_units>=0),
  last_dispatched_at timestamptz,
  reason text,
  interruption_class text CHECK (interruption_class IN ('working','defective','external')),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  completed_at timestamptz,
  UNIQUE(run_id,task_key),
  CHECK ((state='running')=(lease_expires_at IS NOT NULL)),
  CHECK (state<>'running' OR claim_token IS NOT NULL),
  CHECK ((state='completed')=(completed_at IS NOT NULL)),
  CHECK (state NOT IN ('retrying','external','defective') OR (reason IS NOT NULL AND interruption_class IS NOT NULL))
);
CREATE INDEX workflow_ready ON workflow_tasks(executor,service_class,available_at,created_at,id) WHERE state='ready';
CREATE INDEX workflow_recovery ON workflow_tasks(state,available_at,lease_expires_at) WHERE state IN ('running','retrying','external','defective');
CREATE INDEX workflow_remaining_run ON workflow_tasks(run_id) WHERE state<>'completed';
CREATE INDEX workflow_remaining_page ON workflow_tasks(run_id,(input->>'sourcePageId')) WHERE state<>'completed';
CREATE INDEX workflow_run_remaining ON workflow_tasks(run_id,state);

CREATE TABLE workflow_dependencies (
  task_id uuid NOT NULL REFERENCES workflow_tasks(id),
  prerequisite_id uuid NOT NULL REFERENCES workflow_tasks(id),
  result_key text NOT NULL DEFAULT '$complete',
  PRIMARY KEY(task_id,prerequisite_id,result_key),
  CHECK (task_id<>prerequisite_id)
);
CREATE INDEX workflow_dependents ON workflow_dependencies(prerequisite_id,task_id);

-- Accepted child workflows are explicit obligations. Rejected discoveries stay
-- in the crawler's immutable discovery decisions, not in the execution queue.
CREATE TABLE workflow_children (
  parent_id uuid NOT NULL REFERENCES workflow_runs(id),
  child_id uuid NOT NULL REFERENCES workflow_runs(id),
  PRIMARY KEY(parent_id,child_id),
  CHECK (parent_id<>child_id)
);
CREATE INDEX workflow_child_parents ON workflow_children(child_id,parent_id);

CREATE TABLE workflow_attempts (
  token uuid PRIMARY KEY,
  task_id uuid NOT NULL REFERENCES workflow_tasks(id),
  ordinal integer NOT NULL,
  started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(task_id,ordinal)
);
CREATE TABLE workflow_results (
  task_id uuid NOT NULL REFERENCES workflow_tasks(id),
  result_key text NOT NULL CHECK (length(result_key) BETWEEN 1 AND 512),
  attempt_token uuid NOT NULL REFERENCES workflow_attempts(token),
  sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
  evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence)='object' AND evidence<>'{}'::jsonb),
  successors jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(successors)='array'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(task_id,result_key)
);
CREATE TABLE workflow_events (
  sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES workflow_runs(id),
  task_id uuid REFERENCES workflow_tasks(id),
  attempt_token uuid REFERENCES workflow_attempts(token),
  event text NOT NULL,
  reason text,
  interruption_class text CHECK (interruption_class IN ('working','defective','external')),
  evidence jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX workflow_events_run ON workflow_events(run_id,sequence);

CREATE FUNCTION protect_workflow_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'workflow evidence is append-only';
END $$;
CREATE TRIGGER workflow_attempts_immutable BEFORE UPDATE OR DELETE ON workflow_attempts FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();
CREATE TRIGGER workflow_results_immutable BEFORE UPDATE OR DELETE ON workflow_results FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();
CREATE TRIGGER workflow_events_immutable BEFORE UPDATE OR DELETE ON workflow_events FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();
CREATE TRIGGER workflow_dependencies_immutable BEFORE UPDATE OR DELETE ON workflow_dependencies FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();
CREATE TRIGGER workflow_children_immutable BEFORE UPDATE OR DELETE ON workflow_children FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();

-- The owner holds this advisory lock on a dedicated connection throughout its
-- bounded allocation. Expiry still fences a wedged owner with a live session.
CREATE FUNCTION rockingest_workflow_claim_live(token uuid, expires_at timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT token IS NOT NULL AND expires_at>statement_timestamp() AND EXISTS (
    SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted
      AND classid=hashtext('rockingest-workflow-claim')::oid
      AND objid=hashtext(token::text)::oid AND objsubid=2
      AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
  )
$$;

-- Claim, dispatch and progress consume the same runnable projection. Closing
-- a page waits for the last follow-up spawned by its current work; closing a
-- source also waits for discovery and every accepted child.
CREATE VIEW workflow_runnable AS
SELECT t.id FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id
WHERE r.state='active' AND t.state='ready' AND t.available_at<=statement_timestamp()
  AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
    AND NOT EXISTS(SELECT 1 FROM workflow_results result WHERE result.task_id=d.prerequisite_id AND result.result_key=d.result_key))
  AND (t.kind<>'page.finalize' OR NOT EXISTS(SELECT 1 FROM workflow_tasks page_work
    WHERE page_work.run_id=t.run_id AND page_work.id<>t.id AND page_work.state<>'completed'
      AND page_work.input->>'sourcePageId'=t.input->>'sourcePageId'))
  AND (t.kind<>'source.finalize' OR (r.discovery_closed_at IS NOT NULL
    AND NOT EXISTS(SELECT 1 FROM workflow_tasks other WHERE other.run_id=t.run_id AND other.id<>t.id AND other.state<>'completed')
    AND NOT EXISTS(SELECT 1 FROM workflow_children c JOIN workflow_runs child ON child.id=c.child_id
      WHERE c.parent_id=t.run_id AND child.state<>'completed')));

-- Call inside the SAME transaction that publishes domain evidence. In
-- particular, finish inserts successors, their dependencies and the immutable
-- result before completing its task. A process death cannot split that commit.
-- Invoker rights preserve the existing runtime/API privilege boundary; this
-- contract conveys neither human approval nor provider credential authority.
CREATE FUNCTION rockingest_workflow(action text, args jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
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
        SELECT (args->>'childId')::uuid UNION SELECT c.child_id FROM workflow_children c JOIN descendants d ON c.parent_id=d.id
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
      ORDER BY r.last_dispatched_at ASC NULLS FIRST,
        t.last_dispatched_at ASC NULLS FIRST,t.created_at,t.id
      FOR NO KEY UPDATE OF t SKIP LOCKED LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF action='peek' THEN RETURN to_jsonb(task); END IF;
    SELECT * INTO run FROM workflow_runs WHERE id=task.run_id AND state='active' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    UPDATE workflow_tasks SET state='running',attempt=attempt+1,claim_token=owner_token,claim_epoch=run.claim_epoch,
      lease_expires_at=at_time+make_interval(secs=>seconds),heartbeat_at=at_time,last_dispatched_at=at_time,
      reason=NULL,interruption_class=NULL WHERE id=task.id RETURNING * INTO task;
    INSERT INTO workflow_attempts(token,task_id,ordinal) VALUES(owner_token,task.id,task.attempt);
    UPDATE workflow_runs SET last_dispatched_at=at_time WHERE id=task.run_id;
    INSERT INTO workflow_events(run_id,task_id,attempt_token,event) VALUES(task.run_id,task.id,owner_token,'claimed');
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
             OR EXISTS(SELECT 1 FROM workflow_children c JOIN workflow_runs r ON r.id=c.child_id WHERE c.parent_id=run.id AND r.state<>'completed') THEN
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

-- Both readers use the same state. There is no independent eligibility SQL in
-- the scheduler or progress UI for a converted workflow.
CREATE VIEW workflow_pending AS
SELECT t.executor,t.service_class,
  count(*) FILTER(WHERE runnable.id IS NOT NULL)::integer AS queued,
  count(*) FILTER(WHERE t.state='running')::integer AS active,
  count(*) FILTER(WHERE t.state NOT IN ('running','completed') AND runnable.id IS NULL)::integer AS blocked,
  min(t.created_at) FILTER(WHERE runnable.id IS NOT NULL) AS oldest_queued_at,
  min(t.available_at) FILTER(WHERE t.state IN ('retrying','external','defective')) AS retry_at,
  min(t.reason) FILTER(WHERE t.state IN ('external','defective','retrying')) AS blocked_reason
FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id LEFT JOIN workflow_runnable runnable ON runnable.id=t.id WHERE r.state='active'
GROUP BY t.executor,t.service_class;

CREATE VIEW workflow_progress AS
SELECT r.id AS run_id,r.subject_kind,r.subject_id,r.state,r.accepted_at,r.started_at,r.last_progress_at,
  r.discovery_closed_at,r.completed_at,
  count(t.id)::integer AS total_tasks,
  count(t.id) FILTER(WHERE t.state='completed')::integer AS completed_tasks,
  count(t.id) FILTER(WHERE t.state<>'completed')::integer AS remaining_tasks,
  count(t.id) FILTER(WHERE runnable.id IS NOT NULL)::integer AS ready_tasks,
  count(t.id) FILTER(WHERE t.state='running')::integer AS running_tasks,
  count(t.id) FILTER(WHERE t.state='external')::integer AS external_blocks,
  count(t.id) FILTER(WHERE t.state='defective')::integer AS defects,
  min(t.available_at) FILTER(WHERE t.state IN ('retrying','external','defective')) AS next_action_at,
  (SELECT count(*)::integer FROM workflow_children c JOIN workflow_runs child ON child.id=c.child_id
    WHERE c.parent_id=r.id AND child.state<>'completed') AS remaining_children
FROM workflow_runs r LEFT JOIN workflow_tasks t ON t.run_id=r.id LEFT JOIN workflow_runnable runnable ON runnable.id=t.id GROUP BY r.id;

REVOKE ALL ON FUNCTION rockingest_workflow(text,jsonb),rockingest_workflow_claim_live(uuid,timestamptz),protect_workflow_evidence() FROM PUBLIC;
