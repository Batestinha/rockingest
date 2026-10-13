-- Native request identity is attribution, not progress or an execution lease.
ALTER TABLE workflow_attempts ADD COLUMN host_request_id text
  DEFAULT NULLIF(current_setting('rockingest.host_request_id',true),'')
  CHECK(host_request_id ~ '^[a-z0-9][a-z0-9._-]{7,127}$');

-- A durable union of measured intervals survives the host's rolling snapshot
-- and application restarts. This derived accounting never fills unknown gaps.
CREATE TABLE workflow_capacity_accounting (
  job text PRIMARY KEY CHECK(job ~ '^rockingest-[a-z0-9-]{1,53}$'),
  windows int8multirange NOT NULL
);
CREATE FUNCTION rockingest_record_capacity_waits(observations jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE item record; bounds jsonb; measured int8multirange; latest bigint;
BEGIN
  latest:=floor(extract(epoch FROM clock_timestamp())*1000);
  IF jsonb_typeof(observations)<>'object' OR (SELECT count(*) FROM jsonb_object_keys(observations))>100 THEN
    RAISE EXCEPTION 'invalid capacity observations';
  END IF;
  FOR item IN SELECT * FROM jsonb_each(observations) ORDER BY key LOOP
    IF item.key !~ '^rockingest-[a-z0-9-]{1,53}$' OR jsonb_typeof(item.value)<>'array'
      OR jsonb_array_length(item.value)>2048 THEN RAISE EXCEPTION 'invalid capacity worker'; END IF;
    FOR bounds IN SELECT value FROM jsonb_array_elements(item.value) LOOP
      IF jsonb_typeof(bounds)<>'array' OR jsonb_array_length(bounds)<>2
        OR jsonb_typeof(bounds->0)<>'number' OR jsonb_typeof(bounds->1)<>'number'
        OR (bounds->>0)::numeric<>trunc((bounds->>0)::numeric)
        OR (bounds->>1)::numeric<>trunc((bounds->>1)::numeric)
        OR (bounds->>0)::bigint<0 OR (bounds->>1)::bigint<=(bounds->>0)::bigint
        OR (bounds->>1)::bigint>latest THEN RAISE EXCEPTION 'invalid measured capacity interval'; END IF;
    END LOOP;
    SELECT range_agg(int8range((value->>0)::bigint,(value->>1)::bigint,'[)')) INTO measured
      FROM jsonb_array_elements(item.value);
    IF measured IS NOT NULL THEN
      INSERT INTO workflow_capacity_accounting(job,windows) VALUES(item.key,measured)
      ON CONFLICT(job) DO UPDATE SET windows=workflow_capacity_accounting.windows+EXCLUDED.windows;
    END IF;
  END LOOP;
END $$;
REVOKE ALL ON FUNCTION rockingest_record_capacity_waits(jsonb) FROM PUBLIC;
