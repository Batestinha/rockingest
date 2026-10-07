-- Preserve historical deployment receipts. Only the privileged host consumer
-- may acknowledge a native parser release or its exact technical rollback.
CREATE OR REPLACE FUNCTION require_auto_patch_deployment_receipt()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE receipt_source_commit text; local_receipt jsonb; native_release boolean;
  rollback_receipt_id uuid;
BEGIN
  local_receipt:=NEW.local_release_report_json;
  native_release:=NEW.local_release_id IS NOT NULL
    AND local_receipt->>'contract'='rockingest.parser-promotion.receipt.v1'
    AND local_receipt->>'actorKind'='machine' AND local_receipt->>'state'='deployed';
  IF TG_OP='UPDATE' AND OLD.deployment_status='deployed' THEN
    IF ROW(NEW.commit_sha,NEW.deployment_status,NEW.deployment_commit_sha,NEW.deployment_receipt_id,
      NEW.local_release_id,NEW.local_release_report_json) IS DISTINCT FROM
      ROW(OLD.commit_sha,OLD.deployment_status,OLD.deployment_commit_sha,OLD.deployment_receipt_id,
      OLD.local_release_id,OLD.local_release_report_json) THEN
      RAISE EXCEPTION 'Deployed parser patch receipt binding is immutable';
    END IF;
    IF OLD.status='rolled_back' AND ROW(NEW.rollback_commit_sha,NEW.rollback_report_json)
      IS DISTINCT FROM ROW(OLD.rollback_commit_sha,OLD.rollback_report_json) THEN
      RAISE EXCEPTION 'Native parser rollback receipt binding is immutable';
    END IF;
    IF OLD.status='merged' AND NEW.status='rolled_back' THEN
      SELECT id INTO rollback_receipt_id FROM parser_release_rollbacks
        WHERE patch_run_id=NEW.id AND status='succeeded'
          AND report_json=NEW.rollback_report_json
        ORDER BY completed_at DESC,id DESC LIMIT 1;
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT COALESCE(
      OLD.status='merged' AND NEW.status='rolled_back' AND native_release AND current_user='climbing'
      AND NEW.rollback_report_json->>'contract'='rockingest.parser-rollback.receipt.v1'
      AND NEW.rollback_report_json->>'actorKind'='machine'
      AND NEW.rollback_report_json->>'state'='succeeded'
      AND NEW.rollback_report_json->>'rollbackId'=rollback_receipt_id::text
      AND NEW.rollback_report_json->>'runId'=NEW.id::text
      AND NEW.rollback_report_json->>'revertedCommit'=NEW.commit_sha
      AND NEW.rollback_report_json->>'commit'=NEW.rollback_commit_sha
      AND NEW.rollback_commit_sha~'^[a-f0-9]{40}$',false) THEN
      RAISE EXCEPTION 'Deployed parser patch status requires its exact native rollback receipt';
    END IF;
  END IF;
  IF NEW.deployment_status='deployed' THEN
    IF native_release THEN
      IF NOT COALESCE(current_user='climbing' AND NEW.status IN('merged','rolled_back')
        AND NEW.local_release_id=NEW.commit_sha AND NEW.deployment_commit_sha=NEW.commit_sha
        AND local_receipt->>'commit'=NEW.commit_sha
        AND local_receipt->>'runId'=NEW.id::text
        AND local_receipt->>'bundleSha256'=NEW.promotion_bundle_sha256
        AND local_receipt->'verification'->>'testSuite'='installed-parser-tests'
        AND local_receipt->'verification'->>'evaluationSha256'~'^[a-f0-9]{64}$',false) THEN
        RAISE EXCEPTION 'Native parser deployment requires a verified host consumer receipt';
      END IF;
    ELSE
      IF NEW.status<>'merged' OR NEW.deployment_receipt_id IS NULL THEN
        RAISE EXCEPTION 'A merged parser patch is deployed only after a digest-bound deployment receipt';
      END IF;
      SELECT source_commit INTO receipt_source_commit FROM deployment_receipts
        WHERE id=NEW.deployment_receipt_id AND status='successful';
      IF receipt_source_commit IS NULL OR NEW.commit_sha IS DISTINCT FROM receipt_source_commit
        OR NEW.deployment_commit_sha IS DISTINCT FROM receipt_source_commit THEN
        RAISE EXCEPTION 'Parser patch and deployment receipt source commits must match exactly';
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END;
$$;
REVOKE EXECUTE ON FUNCTION require_auto_patch_deployment_receipt() FROM PUBLIC;

DROP TRIGGER auto_patch_runs_require_deployment_receipt ON auto_patch_runs;
CREATE TRIGGER auto_patch_runs_require_deployment_receipt
BEFORE INSERT OR UPDATE OF
  status,commit_sha,deployment_status,deployment_commit_sha,deployment_receipt_id,
  local_release_id,local_release_report_json,rollback_commit_sha,rollback_report_json
ON auto_patch_runs
FOR EACH ROW EXECUTE FUNCTION require_auto_patch_deployment_receipt();
