CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TYPE source_document_status AS ENUM ('uploaded', 'queued', 'processing', 'processed', 'failed');
CREATE TYPE ingestion_run_status AS ENUM ('queued', 'processing', 'completed', 'failed');
CREATE TYPE candidate_entity_type AS ENUM (
  'area',
  'crag',
  'sector',
  'wall',
  'sport_route',
  'boulder_problem',
  'multipitch_route',
  'pitch',
  'approach',
  'parking',
  'access_note',
  'hazard_note',
  'topo_image'
);
CREATE TYPE review_decision_status AS ENUM ('approved', 'edited', 'rejected', 'needs_more_context', 'merged');

CREATE TABLE reviewers (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  display_name text NOT NULL,
  email text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_documents (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  original_filename text NOT NULL,
  media_type text NOT NULL,
  sha256 text NOT NULL UNIQUE,
  storage_path text NOT NULL,
  source_rights text NOT NULL DEFAULT 'personal_use',
  status source_document_status NOT NULL DEFAULT 'uploaded',
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_pages (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  page_number integer NOT NULL,
  width integer,
  height integer,
  image_storage_path text,
  text_content text,
  artifact jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_document_id, page_number)
);

CREATE TABLE source_assets (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  asset_type text NOT NULL,
  media_type text NOT NULL,
  storage_path text NOT NULL,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ingestion_runs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  status ingestion_run_status NOT NULL DEFAULT 'queued',
  parser_plan jsonb NOT NULL DEFAULT '{}'::jsonb,
  error_message text,
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE extraction_artifacts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE CASCADE,
  artifact_type text NOT NULL,
  extractor_name text NOT NULL,
  extractor_version text,
  storage_path text,
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  confidence numeric,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE candidate_entities (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE CASCADE,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  entity_type candidate_entity_type NOT NULL,
  display_name text,
  raw_payload jsonb NOT NULL,
  normalized_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  source_citations jsonb NOT NULL DEFAULT '[]'::jsonb,
  confidence numeric,
  review_state text NOT NULL DEFAULT 'pending',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE areas (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  name text NOT NULL,
  parent_area_id uuid REFERENCES areas(id) ON DELETE SET NULL,
  location geography(Point, 4326),
  notes text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE crags (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE SET NULL,
  name text NOT NULL,
  location geography(Point, 4326),
  orientation_degrees integer,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sectors (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  crag_id uuid NOT NULL REFERENCES crags(id) ON DELETE CASCADE,
  name text NOT NULL,
  location geography(Point, 4326),
  notes text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE walls (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  sector_id uuid NOT NULL REFERENCES sectors(id) ON DELETE CASCADE,
  name text NOT NULL,
  orientation_degrees integer,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE routes (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE SET NULL,
  crag_id uuid REFERENCES crags(id) ON DELETE SET NULL,
  sector_id uuid REFERENCES sectors(id) ON DELETE SET NULL,
  wall_id uuid REFERENCES walls(id) ON DELETE SET NULL,
  route_type text NOT NULL CHECK (route_type IN ('sport', 'boulder', 'multipitch', 'trad', 'mixed', 'unknown')),
  name text NOT NULL,
  raw_grade text,
  grade_system text,
  normalized_grade text,
  length_meters numeric,
  pitch_count integer,
  protection_summary text,
  description text,
  first_ascent text,
  source_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE pitches (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  route_id uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
  pitch_number integer NOT NULL,
  name text,
  raw_grade text,
  grade_system text,
  normalized_grade text,
  length_meters numeric,
  protection_summary text,
  description text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (route_id, pitch_number)
);

CREATE TABLE route_aliases (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  route_id uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
  alias text NOT NULL,
  source_document_id uuid REFERENCES source_documents(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (route_id, alias)
);

CREATE TABLE topo_images (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_asset_id uuid REFERENCES source_assets(id) ON DELETE SET NULL,
  crag_id uuid REFERENCES crags(id) ON DELETE SET NULL,
  sector_id uuid REFERENCES sectors(id) ON DELETE SET NULL,
  wall_id uuid REFERENCES walls(id) ON DELETE SET NULL,
  title text,
  storage_path text NOT NULL,
  width integer,
  height integer,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE route_topo_links (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  route_id uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
  topo_image_id uuid NOT NULL REFERENCES topo_images(id) ON DELETE CASCADE,
  source_label text,
  confidence numeric,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (route_id, topo_image_id, source_label)
);

CREATE TABLE approaches (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE CASCADE,
  crag_id uuid REFERENCES crags(id) ON DELETE CASCADE,
  sector_id uuid REFERENCES sectors(id) ON DELETE CASCADE,
  description text NOT NULL,
  estimated_minutes integer,
  path geography(LineString, 4326),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE parking_locations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE CASCADE,
  crag_id uuid REFERENCES crags(id) ON DELETE CASCADE,
  name text,
  description text,
  location geography(Point, 4326),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE access_notes (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE CASCADE,
  crag_id uuid REFERENCES crags(id) ON DELETE CASCADE,
  sector_id uuid REFERENCES sectors(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'unknown',
  note text NOT NULL,
  effective_from date,
  effective_to date,
  explicitly_reviewed boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hazard_notes (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  area_id uuid REFERENCES areas(id) ON DELETE CASCADE,
  crag_id uuid REFERENCES crags(id) ON DELETE CASCADE,
  sector_id uuid REFERENCES sectors(id) ON DELETE CASCADE,
  route_id uuid REFERENCES routes(id) ON DELETE CASCADE,
  severity text NOT NULL DEFAULT 'unknown',
  note text NOT NULL,
  explicitly_reviewed boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_citations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  canonical_table text NOT NULL,
  canonical_id uuid NOT NULL,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  candidate_entity_id uuid REFERENCES candidate_entities(id) ON DELETE SET NULL,
  field_name text,
  source_text text,
  bounding_box jsonb,
  confidence numeric,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE review_decisions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  candidate_entity_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE CASCADE,
  reviewer_id uuid REFERENCES reviewers(id) ON DELETE SET NULL,
  decision review_decision_status NOT NULL,
  edited_payload jsonb,
  canonical_table text,
  canonical_id uuid,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX candidate_entities_review_state_idx ON candidate_entities (review_state);
CREATE INDEX candidate_entities_entity_type_idx ON candidate_entities (entity_type);
CREATE INDEX routes_name_trgm_idx ON routes USING gin (name gin_trgm_ops);
CREATE INDEX crags_name_trgm_idx ON crags USING gin (name gin_trgm_ops);
CREATE INDEX sectors_name_trgm_idx ON sectors USING gin (name gin_trgm_ops);
