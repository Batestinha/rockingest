-- A later sealed source can retain identical HTML and linked-asset bytes while
-- supplying new, source-bound image evidence. Preserve the historical page
-- version instead of attaching that image to its immutable row.
ALTER TABLE web_page_versions
  DROP CONSTRAINT web_page_versions_web_source_id_normalized_url_content_sha2_key;

ALTER TABLE web_page_versions
  ADD CONSTRAINT web_page_versions_source_content_image_key
  UNIQUE NULLS NOT DISTINCT (
    web_source_id,
    normalized_url,
    content_sha256,
    change_fingerprint_sha256,
    screenshot_sha256
  );
