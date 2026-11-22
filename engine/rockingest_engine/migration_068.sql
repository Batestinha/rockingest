-- A safety net for transactions held across slow work (sidecar-e7, 2026-11-22): a session of the ENGINE role that sits
-- idle INSIDE a transaction for 10 minutes is ended by the server, never a running query. It is a role default for the
-- role that runs engine migrations when that role is not a superuser (in production rockingest_engine_v1, which the
-- engine and its DBOS sessions use), so a person's or operator's superuser psql session is never cut off. Checked
-- before: 12 samples 04:22-05:22Z, 0 client transactions open > 60 s, DBOS (dbos_transact) sessions 0 idle in
-- transaction, advisory-lock holders none long. Postgres logs each termination ("terminating connection due to
-- idle-in-transaction timeout"); one means a code path holds a transaction, and the host monitor alerts on it.
-- New sessions take the default; the engine's restart at deploy applies it.
DO $$
BEGIN
  IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
    EXECUTE format('ALTER ROLE %I SET idle_in_transaction_session_timeout = %L', current_user, '10min');
  END IF;
END $$;

INSERT INTO engine_schema(version) SELECT 68 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=68);
