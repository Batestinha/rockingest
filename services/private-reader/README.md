# Private review service

This service reads an isolated reader staging snapshot. The application cannot import raw evidence over HTTP. The only transport in this image is a local Unix socket. It requires a random service credential from a protected file and accepts the authenticated Platform user ID on every call. Platform checks the catalog, Development and independent Rockingest grants before forwarding the operation. Only the reader can open the database.

Run the service under UID 62005 and GID 10001, without an IP network, capabilities or a writable image. Mount the private state directory at /state and the credential and socket directory at /channel. Platform receives only the channel directory, read-only. Keep the two directories private. Never include a snapshot or credentials in image build inputs. Preserve the state and reviewer history across upgrades. Stop the service and retain state on rollback. The original source experiment remains independent.

Use python3 -B -m unittest test_unified_review for isolated protocol, authorization, edit, comparison and receipt tests. The image has no publisher. The simulated publisher appears only in tests. No checked draft is delivered automatically.

## Supplemental intakes

The operator may install a separate `/state/intake.sqlite` and set `READER_INTAKE_SHA256` to its logical seal. The offline producer uses the staging schema for new rows and an `annotations(key TEXT PRIMARY KEY, binding TEXT, summary TEXT, facts TEXT)` table for review findings. Each binding covers the exact summary and original evidence in the owning database. The review summary and array of label/value pairs are JSON. Keys for new evidence must be disjoint from the original snapshot. The seal is the digest of the new key-to-binding map and the annotation map (binding, summary, facts per key), using the canonical serialization in intake.py. Keep these files private and outside the build context.

Startup verifies the full set before serving. Search, history, comparison and paging cover both databases. Corrections and their actors stay in the database owning the original entry. Corrections do not change the evidence seal. No publisher is permitted in this mode. Preserve both databases for rollback and never replace a commissioned file with a fresh export. Removing the setting and reverting the reader image restores the original inventory without discarding the new history. Run both test modules in an isolated reader container.
