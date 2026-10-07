# Topo Maré Field — M0 Technical Proof

This app is an isolated offline-first proof for the future bouldering-development system. It does not read or modify the ingestion database.

The pilot site seed is Praia da Califórnia, Sesimbra. Its coordinates are private application seed data for the invited-group prototype.

## M0 acceptance gate

On a physical Android device:

1. Install and launch the native development build while online.
2. Confirm the status shows SQLCipher available.
3. Download the pilot map until it reports complete.
4. Enable airplane mode.
5. Force-stop and reopen the app.
6. Confirm the map and pilot site render without connectivity.
7. Capture GPS, take a photograph, write a note, and save it.
8. Force-stop and reopen again.
9. Confirm the note, coordinates, photograph reference, and pending mutation remain present.
10. Restore connectivity and verify the pending mutation count is still available for the later sync proof.

M0 does not authorize production database, domain, Piwigo, or canonical-catalog changes.
