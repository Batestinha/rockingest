-- Provider accounts are commissioned independently from model verification and routing.
ALTER TABLE agent_connections
  ADD COLUMN lifecycle_state text NOT NULL DEFAULT 'active'
    CHECK(lifecycle_state IN('active','disconnecting','archived')),
  ADD COLUMN auth_state text NOT NULL DEFAULT 'disconnected'
    CHECK(auth_state IN('not_required','disconnected','ready','error')),
  ADD COLUMN account_fingerprint text,
  ADD COLUMN authenticated_at timestamptz,
  ADD COLUMN auth_last_error_code text,
  ADD COLUMN configuration_revision integer NOT NULL DEFAULT 1 CHECK(configuration_revision>0),
  ADD COLUMN archived_at timestamptz,
  ADD CONSTRAINT agent_connection_archive_state CHECK(
    (lifecycle_state='archived')=(archived_at IS NOT NULL));

UPDATE agent_connections SET auth_state=CASE
  WHEN credential_file IS NOT NULL THEN 'ready'
  WHEN provider='compatible' THEN 'not_required'
  ELSE 'disconnected' END;

CREATE UNIQUE INDEX active_agent_subscription_account
  ON agent_connections(provider,account_fingerprint)
  WHERE lifecycle_state<>'archived' AND access_type='subscription' AND account_fingerprint IS NOT NULL;

ALTER TABLE agent_connection_tests
  ADD COLUMN connection_revision integer NOT NULL DEFAULT 1 CHECK(connection_revision>0),
  ADD COLUMN finished_at timestamptz;
UPDATE agent_connection_tests SET finished_at=created_at WHERE state IN('succeeded','failed');

CREATE TABLE agent_login_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  connection_id uuid NOT NULL REFERENCES agent_connections(id),
  state text NOT NULL DEFAULT 'queued'
    CHECK(state IN('queued','starting','awaiting_user','checking','succeeded','failed','cancelled','expired','interrupted')),
  verification_uri text,
  user_code text,
  needs_code boolean NOT NULL DEFAULT false,
  error_code text,
  requested_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  expires_at timestamptz NOT NULL DEFAULT now()+interval '16 minutes',
  lease_expires_at timestamptz,
  completed_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(length(COALESCE(verification_uri,''))<=4096),
  CHECK(length(COALESCE(user_code,''))<=256)
);
CREATE UNIQUE INDEX active_agent_login_per_connection ON agent_login_sessions(connection_id)
  WHERE state IN('queued','starting','awaiting_user','checking');
CREATE UNIQUE INDEX one_running_agent_login ON agent_login_sessions((true))
  WHERE state IN('starting','awaiting_user','checking');
CREATE INDEX queued_agent_logins ON agent_login_sessions(requested_at,id) WHERE state='queued';
CREATE INDEX agent_login_history ON agent_login_sessions(connection_id,requested_at DESC,id DESC);

-- A terminal session cannot retain a provider URL or authorization code.
CREATE FUNCTION protect_terminal_agent_login() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND OLD.state IN('succeeded','failed','cancelled','expired','interrupted') THEN
    RAISE EXCEPTION 'Terminal agent login history is immutable';
  END IF;
  IF NEW.state IN('succeeded','failed','cancelled','expired','interrupted') THEN
    NEW.verification_uri=NULL; NEW.user_code=NULL; NEW.needs_code=false;
    NEW.lease_expires_at=NULL; NEW.completed_at=COALESCE(NEW.completed_at,now());
  END IF;
  NEW.updated_at=now();
  RETURN NEW;
END $$;
CREATE TRIGGER terminal_agent_login BEFORE INSERT OR UPDATE ON agent_login_sessions
  FOR EACH ROW EXECUTE FUNCTION protect_terminal_agent_login();

REVOKE ALL ON agent_login_sessions FROM PUBLIC;
