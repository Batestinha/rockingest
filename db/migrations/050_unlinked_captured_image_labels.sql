-- A reviewed captured image can contain visible route marks without a safe
-- citation to the printed route rows on the page that embeds that image.
-- Preserve its exact original asset identity and labels without creating routes.
ALTER TABLE topo_image_corrections
  ADD COLUMN source_asset_sha256 text CHECK (source_asset_sha256 ~ '^[a-f0-9]{64}$');

ALTER TABLE topo_image_corrections
  DROP CONSTRAINT topo_image_corrections_decision_check;

ALTER TABLE topo_image_corrections
  ADD CONSTRAINT topo_image_corrections_decision_check
    CHECK (decision IN ('cited_labels','no_route_labels','unlinked_labels'));

ALTER TABLE topo_image_corrections
  ADD CONSTRAINT topo_image_corrections_unlinked_asset_check
    CHECK ((decision='unlinked_labels')=(source_asset_sha256 IS NOT NULL));

ALTER TABLE topo_image_corrections
  ADD CONSTRAINT topo_image_corrections_unlinked_labels_check
    CHECK (decision<>'unlinked_labels' OR jsonb_array_length(labels)>0);
