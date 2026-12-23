# Private review service

This service reads an isolated reader staging snapshot. The application cannot import raw evidence over HTTP. The only transport in this image is a local Unix socket. It requires a random service credential from a protected file and accepts the authenticated Platform user ID on every call. Platform checks the catalog, Development and independent Rockingest grants before forwarding the operation. Only the reader can open the database.

Run the service under UID 62005 and GID 10001, without an IP network, capabilities or a writable image. Mount the private state directory at /state and the credential and socket directory at /channel. Platform receives only the channel directory, read-only. Keep the two directories private. Never include a snapshot or credentials in image build inputs. Preserve the state and reviewer history across upgrades. Stop the service and retain state on rollback. The original source experiment remains independent.

Use python3 -B -m unittest test_unified_review for isolated protocol, authorization, edit, comparison and receipt tests. The image has no publisher. The simulated publisher appears only in tests. No checked draft is delivered automatically.
