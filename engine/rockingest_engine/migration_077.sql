-- Legacy editions already lost some current pointers. Search only immutable
-- inventory units in the same edition/sector and stop at the newest candidate.
CREATE INDEX IF NOT EXISTS units_inventory_optical_history
 ON units(version_id,(input->>'section'),ordinal DESC)
 WHERE kind='source_entry_inventory' AND input->>'stage' IN ('1','2','3');
CREATE INDEX IF NOT EXISTS units_inventory_settled_history
 ON units(version_id,(input->>'section'),ordinal DESC)
 WHERE kind='source_entry_inventory' AND input->>'stage'='3';
INSERT INTO engine_schema(version) VALUES(77) ON CONFLICT DO NOTHING;
