-- Preserve every retained model receipt while allowing the commissioned
-- provider/model assignment pinned to a new agent call to reach the same table.
ALTER TABLE topo_model_passes DROP CONSTRAINT topo_model_passes_model_check;
ALTER TABLE topo_model_passes ADD CONSTRAINT topo_model_passes_model_check
  CHECK (length(btrim(model)) BETWEEN 1 AND 200);
