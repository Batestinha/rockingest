# Direct Rockingest releases

The old local release authority is retired. Release an exact, clean `main`
commit from a source checkout on `strongsidecar`:

```sh
sudo python3 ops/direct-release/deploy.py plan --source "$PWD" --role api
sudo python3 ops/direct-release/deploy.py deploy --source "$PWD" --role api
```

Specify only the roles changed by the work: `database`, `api`, `web`,
`gateway`, `ingestion`, `web-capture`, or `automation`. A migration or database
access change usually needs `--role api --migrate`; the API image contains the
SQL and migration runner. `--migrate` saves a verified PostgreSQL dump on the
encrypted data volume, runs pending migrations, and reconciles runtime access.
Those steps have per-commit markers
so a retry does not redo a completed step.

For additive maintenance SQL that is compatible with the running application,
`sudo python3 ops/direct-release/deploy.py migrate --source "$PWD"` stages the
exact clean `main` checkpoint and saves the same verified database backup. It
runs the installed bounded migration service with that checkpoint's migration
directory mounted read only. It does not change the active release, images or
environment, restart application services, or reconcile general runtime grants.
Maintenance migrations must therefore grant their own narrowly scoped access.
They share the release lease with running heavy jobs; the migration ledger
independently serializes SQL. Image builds and activation still take the
exclusive release lock.
Use a normal `deploy --migrate` when application behavior or runtime access must
change together with the schema.

Each role is tagged `rockingest-direct/ROLE:COMMIT`. The command checks for an
existing image before building and keeps completed images after any later
failure. It uses Docker's built-in builder, which writes directly to the local
image store without a multi-gigabyte tar export. Other roles retain their current image references. Use
`--reuse ROLE=IMAGE` to select an already built image without rebuilding it.
The source bundle and release directory are also stored by commit. A failed
activation restores the previous environment and running images. The command
never discards the completed build.

The direct release environment is
`/etc/topomare/rockingest/direct-releases/current.env`. The production service
uses `/opt/topomare/rockingest/direct-current` and that environment, so other
applications' coordinated release sets cannot move its source or image links.
The persistent database, evidence, secrets, and backup repository stay in
their existing locations. The script uses one host lock and deploys only after
the selected builds are available. The former seven-image verification,
publication, and signed release-set steps are not part of this path.

After a release, check the API and web container status and the relevant app
workflow. If a feature fails, fix the code in a new commit and invoke the
command again with only the affected roles. Existing role builds are reused.
