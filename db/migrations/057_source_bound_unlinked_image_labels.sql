-- Two independent native passes may agree that a captured web image contains
-- visible climbing labels which cannot be linked to this page's printed route
-- rows. Retain that exact source observation without creating a route fact or
-- requiring a separate human image-classification action.
ALTER TABLE topo_image_assessments
  ADD COLUMN source_asset_sha256 text
    CHECK (source_asset_sha256 ~ '^[a-f0-9]{64}$');

ALTER TABLE topo_image_assessments
  DROP CONSTRAINT topo_image_assessments_decision_check;

ALTER TABLE topo_image_assessments
  ADD CONSTRAINT topo_image_assessments_decision_check
    CHECK (decision IN ('cited_labels','no_route_labels','unresolved','unlinked_labels'));

ALTER TABLE topo_image_assessments
  ADD CONSTRAINT topo_image_assessments_unlinked_asset_check
    CHECK ((decision='unlinked_labels')=(source_asset_sha256 IS NOT NULL));

ALTER TABLE topo_image_assessments
  ADD CONSTRAINT topo_image_assessments_unlinked_labels_check
    CHECK (decision<>'unlinked_labels' OR jsonb_array_length(labels)>0);

ALTER TABLE topo_image_assessments
  ADD CONSTRAINT topo_image_assessments_unlinked_source_pass_check
    CHECK (decision<>'unlinked_labels' OR source_pass_id IS NOT NULL);
