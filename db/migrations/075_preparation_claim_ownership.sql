-- New preparation claims hold a session lock for their exact fencing token.
-- PostgreSQL releases it when the owner dies, including after SIGKILL. Older
-- claims retain their timestamp lease until they first use this protocol.
CREATE FUNCTION rockingest_preparation_claim_live(claim_token uuid, checkpoint jsonb, expires_at timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT CASE WHEN checkpoint->>'leaseProtocol'='preparation-session-v1' THEN EXISTS(
    SELECT 1 FROM pg_catalog.pg_locks l
    WHERE l.locktype='advisory' AND l.granted AND l.objsubid=2
      AND l.database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
      AND l.classid::bigint=(hashtext('rockingest-preparation-claim')::bigint & 4294967295)
      AND l.objid::bigint=(hashtext(claim_token::text)::bigint & 4294967295)
  ) ELSE COALESCE(expires_at>now(),false) END
$$;
REVOKE ALL ON FUNCTION rockingest_preparation_claim_live(uuid,jsonb,timestamptz) FROM PUBLIC;
