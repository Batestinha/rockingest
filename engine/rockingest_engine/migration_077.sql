-- Legacy editions already lost some current pointers. Search only immutable
-- inventory units in the same edition/sector and stop at the newest candidate.
CREATE INDEX IF NOT EXISTS units_inventory_optical_history
 ON units(version_id,(input->>'section'),ordinal DESC)
 WHERE kind='source_entry_inventory' AND input->>'stage' IN ('1','2','3');
CREATE INDEX IF NOT EXISTS units_inventory_settled_history
 ON units(version_id,(input->>'section'),ordinal DESC)
 WHERE kind='source_entry_inventory' AND input->>'stage'='3';
-- Receipt history is through the same-edition immutable seal's assembly,
-- not a guessed name/number relation with a catalog-only new preview.
CREATE INDEX IF NOT EXISTS climb_assemblies_history_subject
 ON climb_assemblies(version_id,subject_id,id);
CREATE INDEX IF NOT EXISTS climb_outbox_history_assembly
 ON climb_outbox(assembly_id,source_id,version_id,revision DESC) WHERE state='delivered';
INSERT INTO engine_schema(version) VALUES(77) ON CONFLICT DO NOTHING;
