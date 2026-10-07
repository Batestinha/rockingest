-- Additive reconciliation and one human-review authority. Sealed legacy bytes stay unchanged.
CREATE TABLE source_works (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 4000),
  publisher text,
  authors_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(authors_json) = 'array'),
  created_by_topomare_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE evidence_citations (
  id text PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 4000),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE RESTRICT,
  extraction_artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  citation_json jsonb NOT NULL CHECK (jsonb_typeof(citation_json) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_citations_document_idx ON evidence_citations(source_document_id, id);

CREATE TABLE source_bibliography_observations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  extraction_artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
  citation_ids text[] NOT NULL CHECK (cardinality(citation_ids) BETWEEN 1 AND 100),
  origin text NOT NULL CHECK (origin IN ('source_native', 'deterministic', 'codex_proposed', 'human_corrected')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_edition_assertions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  revision integer NOT NULL CHECK (revision > 0),
  source_work_id uuid NOT NULL REFERENCES source_works(id) ON DELETE RESTRICT,
  edition_label text NOT NULL,
  date_value text,
  date_precision text CHECK (date_precision IN ('year', 'month', 'day')),
  relationship_json jsonb,
  reason text NOT NULL CHECK (length(btrim(reason)) > 0),
  citation_ids text[] NOT NULL CHECK (cardinality(citation_ids) BETWEEN 1 AND 100),
  confirmed_by_topomare_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_document_id, revision),
  CHECK ((date_value IS NULL) = (date_precision IS NULL)),
  CHECK (date_value IS NULL OR date_value ~ '^\d{4}(-\d{2}(-\d{2})?)?$')
);

CREATE TABLE source_priority_policy_versions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  policy_id uuid NOT NULL,
  version integer NOT NULL CHECK (version > 0),
  active boolean NOT NULL,
  location_path text[] NOT NULL DEFAULT '{}',
  entity_type text,
  field_name text,
  source_work_ids uuid[] NOT NULL CHECK (cardinality(source_work_ids) BETWEEN 1 AND 100),
  reason text NOT NULL CHECK (length(btrim(reason)) > 0),
  configured_by_topomare_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(policy_id, version)
);

CREATE TABLE candidate_identity_contexts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  revision integer NOT NULL CHECK (revision > 0),
  identity_json jsonb NOT NULL CHECK (jsonb_typeof(identity_json) = 'object'),
  origin text NOT NULL CHECK (origin IN ('inferred', 'source_native', 'deterministic', 'codex_proposed', 'human_corrected')),
  reason text NOT NULL,
  actor_topomare_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(candidate_id, revision),
  CHECK ((origin = 'human_corrected') = (actor_topomare_user_id IS NOT NULL))
);

CREATE TABLE review_subjects (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  subject_kind text NOT NULL CHECK (subject_kind IN (
    'candidate', 'reconciliation', 'topo_asset', 'topo_mapping', 'access_map', 'geographic_feature', 'legend', 'place_observation'
  )),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE review_subject_revisions (
  subject_id uuid NOT NULL REFERENCES review_subjects(id) ON DELETE RESTRICT,
  revision integer NOT NULL CHECK (revision > 0),
  payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
  dependencies_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(dependencies_json) = 'array'),
  source_document_ids uuid[] NOT NULL CHECK (cardinality(source_document_ids) BETWEEN 1 AND 500),
  citation_ids text[] NOT NULL CHECK (cardinality(citation_ids) BETWEEN 1 AND 5000),
  evidence_context_json jsonb NOT NULL CHECK (jsonb_typeof(evidence_context_json) = 'object'),
  dependency_sha256 text NOT NULL CHECK (dependency_sha256 ~ '^[a-f0-9]{64}$'),
  origin text NOT NULL CHECK (origin IN ('machine', 'human')),
  actor_topomare_user_id uuid,
  reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(subject_id, revision),
  CHECK ((origin = 'human') = (actor_topomare_user_id IS NOT NULL))
);
CREATE INDEX review_subject_revisions_sources_idx ON review_subject_revisions USING gin(source_document_ids);
CREATE TABLE review_subject_stamps (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  sequence bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  subject_id uuid NOT NULL,
  revision integer NOT NULL,
  dependencies_sha256 text NOT NULL CHECK (dependencies_sha256 ~ '^[a-f0-9]{64}$'),
  reviewer_topomare_user_id uuid NOT NULL,
  decision text NOT NULL CHECK (decision IN ('approve', 'return')),
  reason text NOT NULL DEFAULT '',
  citation_ids text[] NOT NULL DEFAULT '{}',
  safety_acknowledged boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY(subject_id, revision) REFERENCES review_subject_revisions(subject_id, revision) ON DELETE RESTRICT,
  CHECK (decision <> 'return' OR length(btrim(reason)) > 0)
);
CREATE INDEX review_subject_stamps_subject_idx ON review_subject_stamps(subject_id, sequence DESC);

CREATE TABLE evidence_review_operations (
  request_id uuid PRIMARY KEY,
  actor_topomare_user_id uuid NOT NULL,
  action text NOT NULL,
  request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[a-f0-9]{64}$'),
  result_json jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reconciliation_clusters (
  id uuid PRIMARY KEY REFERENCES review_subjects(id) ON DELETE RESTRICT,
  entity_type text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE reconciliation_membership_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  sequence bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  cluster_id uuid NOT NULL REFERENCES reconciliation_clusters(id) ON DELETE RESTRICT,
  candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  event_type text NOT NULL CHECK (event_type IN ('joined', 'left')),
  reason text NOT NULL CHECK (length(btrim(reason)) > 0),
  actor_topomare_user_id uuid,
  operation_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(operation_id, cluster_id, candidate_id, event_type)
);
CREATE INDEX reconciliation_membership_candidate_idx ON reconciliation_membership_events(candidate_id, sequence DESC);
CREATE INDEX reconciliation_membership_cluster_idx ON reconciliation_membership_events(cluster_id, sequence DESC);
CREATE VIEW current_reconciliation_memberships AS
SELECT candidate_id, cluster_id, sequence, created_at
FROM (SELECT DISTINCT ON(candidate_id) candidate_id, cluster_id, sequence, created_at, event_type
      FROM reconciliation_membership_events ORDER BY candidate_id, sequence DESC) current_event
WHERE event_type = 'joined';

CREATE TABLE reconciliation_field_observations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  field_name text NOT NULL,
  observation_sha256 text NOT NULL CHECK (observation_sha256 ~ '^[a-f0-9]{64}$'),
  observation_json jsonb NOT NULL CHECK (jsonb_typeof(observation_json) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(candidate_id, field_name, observation_sha256)
);
CREATE TABLE reconciliation_match_decisions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  operation_id uuid NOT NULL,
  left_candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  right_candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  status text NOT NULL CHECK (status IN ('unique_match', 'needs_match_review', 'no_match', 'human_match', 'human_distinct')),
  basis text NOT NULL,
  detail_json jsonb NOT NULL,
  actor_topomare_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(operation_id, left_candidate_id, right_candidate_id)
);
CREATE TABLE reconciliation_lineage_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  operation_id uuid NOT NULL,
  relation text NOT NULL CHECK (relation IN ('merged_from', 'split_from')),
  predecessor_cluster_id uuid NOT NULL REFERENCES reconciliation_clusters(id) ON DELETE RESTRICT,
  successor_cluster_id uuid NOT NULL REFERENCES reconciliation_clusters(id) ON DELETE RESTRICT,
  survivor_cluster_id uuid NOT NULL REFERENCES reconciliation_clusters(id) ON DELETE RESTRICT,
  actor_topomare_user_id uuid NOT NULL,
  reason text NOT NULL,
  citation_ids text[] NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- A discriminator for historical snapshots without modifying sealed JSON, hashes or receipts.
CREATE VIEW legacy_catalog_review_subjects AS
SELECT id AS snapshot_id, 'candidate'::text AS subject_kind,
       candidate_entity_id AS subject_id, final_stamp_proposal_id AS legacy_stamp_id
FROM catalog_proposal_snapshots;

DO $$
DECLARE table_name text;
BEGIN
  FOREACH table_name IN ARRAY ARRAY[
    'source_works', 'evidence_citations', 'source_bibliography_observations', 'source_edition_assertions',
    'source_priority_policy_versions', 'candidate_identity_contexts', 'review_subjects', 'review_subject_revisions',
    'review_subject_stamps', 'evidence_review_operations', 'reconciliation_clusters', 'reconciliation_membership_events',
    'reconciliation_field_observations', 'reconciliation_match_decisions', 'reconciliation_lineage_events'
  ] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation()', table_name || '_immutable', table_name);
  END LOOP;
END;
$$;

COMMENT ON TABLE review_subject_stamps IS 'The single append-only authority for human Final Stamps of new evidence subjects; actor always comes from the Platform session.';
COMMENT ON TABLE reconciliation_membership_events IS 'Append-only identity history; merges retain the oldest stable cluster UUID and submitted splits require reviewer survivor selection.';
