-- Permit the reviewed host commissioner to rotate provider credentials without
-- impersonating a Platform user. Existing and future browser actions retain
-- their opaque Platform UUID; machine actions instead retain an explicit,
-- bounded principal name.

ALTER TABLE model_credential_versions
  ADD COLUMN created_by_machine_principal text,
  ALTER COLUMN created_by_user_id DROP NOT NULL,
  ADD CONSTRAINT model_credential_version_actor_v1 CHECK (
    (created_by_user_id IS NOT NULL) <> (created_by_machine_principal IS NOT NULL)
    AND (
      created_by_machine_principal IS NULL
      OR created_by_machine_principal ~ '^[a-z][a-z0-9._-]{2,79}$'
    )
  );

CREATE OR REPLACE FUNCTION preserve_model_credential_version_immutable_fields()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF ROW(
    NEW.id, NEW.provider, NEW.version, NEW.ciphertext_envelope_json,
    NEW.recipient_key_fingerprint, NEW.credential_fingerprint,
    NEW.request_generation, NEW.created_by_user_id,
    NEW.created_by_machine_principal, NEW.created_at
  ) IS DISTINCT FROM ROW(
    OLD.id, OLD.provider, OLD.version, OLD.ciphertext_envelope_json,
    OLD.recipient_key_fingerprint, OLD.credential_fingerprint,
    OLD.request_generation, OLD.created_by_user_id,
    OLD.created_by_machine_principal, OLD.created_at
  ) THEN
    RAISE EXCEPTION 'model credential version immutable fields cannot be changed';
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER model_credential_versions_preserve_immutable_fields
  ON model_credential_versions;

CREATE TRIGGER model_credential_versions_preserve_immutable_fields
BEFORE UPDATE OF
  id, provider, version, ciphertext_envelope_json, recipient_key_fingerprint,
  credential_fingerprint, request_generation, created_by_user_id,
  created_by_machine_principal, created_at
ON model_credential_versions
FOR EACH ROW EXECUTE FUNCTION preserve_model_credential_version_immutable_fields();

ALTER TABLE model_credential_audit_events
  ADD COLUMN actor_machine_principal text,
  ALTER COLUMN actor_user_id DROP NOT NULL,
  ADD CONSTRAINT model_credential_audit_actor_v1 CHECK (
    (actor_user_id IS NOT NULL) <> (actor_machine_principal IS NOT NULL)
    AND (
      actor_machine_principal IS NULL
      OR actor_machine_principal ~ '^[a-z][a-z0-9._-]{2,79}$'
    )
  );

COMMENT ON COLUMN model_credential_versions.created_by_machine_principal IS
  'Reviewed non-human commissioning principal; mutually exclusive with created_by_user_id.';
COMMENT ON COLUMN model_credential_audit_events.actor_machine_principal IS
  'Reviewed non-human commissioning principal; mutually exclusive with actor_user_id.';
