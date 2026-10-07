-- Transfer state is mutable; immutable source records are created only after
-- every committed chunk and the complete file have been verified.
CREATE TABLE source_upload_sessions (
  id uuid PRIMARY KEY,
  owner_user_id uuid NOT NULL,
  request_id uuid NOT NULL,
  manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
  manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[a-f0-9]{64}$'),
  size_bytes bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 10000000000),
  chunk_size_bytes integer NOT NULL CHECK (chunk_size_bytes = 8388608),
  committed_bytes bigint NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed','cancelled','expired')),
  source_document_id uuid REFERENCES source_documents(id),
  completion_result jsonb,
  staging_cleaned_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
  UNIQUE (owner_user_id, request_id),
  CHECK (committed_bytes BETWEEN 0 AND size_bytes),
  CHECK ((manifest->>'sizeBytes')::bigint = size_bytes AND (manifest->>'chunkSizeBytes')::integer = chunk_size_bytes),
  CHECK (jsonb_array_length(manifest->'chunkSha256s') = (size_bytes+chunk_size_bytes-1)/chunk_size_bytes),
  CHECK (committed_bytes = size_bytes OR committed_bytes % chunk_size_bytes = 0),
  CHECK ((status = 'completed') = (completion_result IS NOT NULL AND source_document_id IS NOT NULL)),
  CHECK (status <> 'completed' OR committed_bytes = size_bytes)
);
CREATE INDEX source_upload_sessions_expiry ON source_upload_sessions (expires_at) WHERE status = 'active';

CREATE FUNCTION protect_source_upload_session() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'upload receipts may not be deleted';
  END IF;
  IF (OLD.id, OLD.owner_user_id, OLD.request_id, OLD.manifest, OLD.manifest_sha256,
      OLD.size_bytes, OLD.chunk_size_bytes, OLD.created_at) IS DISTINCT FROM
     (NEW.id, NEW.owner_user_id, NEW.request_id, NEW.manifest, NEW.manifest_sha256,
      NEW.size_bytes, NEW.chunk_size_bytes, NEW.created_at)
     OR NEW.committed_bytes < OLD.committed_bytes
     OR (OLD.staging_cleaned_at IS NOT NULL AND OLD.staging_cleaned_at IS DISTINCT FROM NEW.staging_cleaned_at)
     OR (OLD.status <> 'active' AND (to_jsonb(OLD)-'staging_cleaned_at') IS DISTINCT FROM (to_jsonb(NEW)-'staging_cleaned_at')) THEN
    RAISE EXCEPTION 'immutable upload manifest, identity or terminal receipt';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER source_upload_sessions_protected BEFORE UPDATE OR DELETE ON source_upload_sessions
FOR EACH ROW EXECUTE FUNCTION protect_source_upload_session();
