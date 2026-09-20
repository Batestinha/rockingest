#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset BASH_ENV ENV CDPATH GIT_CONFIG GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM
[[ $(id -u) == 0 && $# == 4 && $1 == --source-bundle && $3 == --commit ]] || exit 64
bundle=$2
commit=$4
[[ $bundle == /root/* && $commit =~ ^[a-f0-9]{40}$ && -f $bundle && ! -L $bundle \
   && $(stat -c '%u:%g:%h:%a' "$bundle") == 0:0:1:600 ]] || exit 65
for command in git docker node jq findmnt lsblk install openssl skopeo curl; do command -v "$command" >/dev/null; done
root=/srv/topomare-data/release-authority
[[ $(findmnt -T /srv/topomare-data -no TARGET) == /srv/topomare-data \
   && $(lsblk -ndo TYPE "$(findmnt -T /srv/topomare-data -no SOURCE)") == crypt ]] || {
  printf 'local authority requires the mounted encrypted bulk filesystem\n' >&2; exit 65;
}
for directory in "$root" "$root/git" "$root/sources" "$root/providers" "$root/artifacts" \
  "$root/inputs" "$root/registry" "$root/scanner-cache" "$root/buildkit" "$root/tools"; do
  if [[ -e $directory || -L $directory ]]; then
    [[ -d $directory && ! -L $directory && $(readlink -e "$directory") == "$directory" \
       && $(stat -c '%u:%g:%a' "$directory") == 0:0:700 ]] || exit 65
  else install -d -o 0 -g 0 -m 0700 "$directory"; fi
done
repository=$root/git/rockingest.git
if [[ ! -e $repository ]]; then
  git clone --bare "$bundle" "$repository"
  git -C "$repository" remote remove origin
  git -C "$repository" symbolic-ref HEAD refs/heads/main
  git -C "$repository" config receive.denyNonFastForwards true
  git -C "$repository" config core.hooksPath /dev/null
fi
git -C "$repository" fetch --no-tags "$bundle" refs/heads/main
[[ $(git -C "$repository" rev-parse FETCH_HEAD) == "$commit" ]] || exit 65
[[ $(git -C "$repository" rev-parse "$commit^{commit}") == "$commit" ]] || exit 65
previous=$(git -C "$repository" rev-parse main)
git -C "$repository" merge-base --is-ancestor "$previous" "$commit" || {
  printf 'reviewed authority upgrade must preserve canonical history\n' >&2; exit 65;
}
git -C "$repository" update-ref refs/heads/main "$commit" "$previous"
configuration=/etc/topomare/rockingest/local-release.json
staging=$(mktemp "$root/.configuration.XXXXXXXX")
cat > "$staging" <<'JSON'
{
  "schemaVersion":"rockingest.local-release-authority.v1",
  "repository":"/srv/topomare-data/release-authority/git/rockingest.git",
  "sourcesRoot":"/srv/topomare-data/release-authority/sources",
  "providersRoot":"/srv/topomare-data/release-authority/providers",
  "artifactsRoot":"/srv/topomare-data/release-authority/artifacts",
  "buildInputs":"/srv/topomare-data/release-authority/inputs",
  "registryStorage":"/srv/topomare-data/release-authority/registry",
  "scannerCache":"/srv/topomare-data/release-authority/scanner-cache",
  "registry":"169.254.74.1:5055/topomare",
  "builder":"rockingest-local",
  "buildMemoryMiB":1536,
  "verificationMemoryMiB":1536,
  "registryImage":"docker.io/library/registry@sha256:1be55279f18a2fe1a74edf2664cac61c1bea305b7b4642dab412e7affdcb3e33",
  "builderImage":"moby/buildkit@sha256:28a898719c18a33f4e8000685287fa36fd0dd9560c6440227d3a732d79bb41d8",
  "scannerImage":"aquasec/trivy@sha256:62b1e65e8869bc4b4c6aa4fa2b21595256c7c2f6018a9d9ad61caf87187c1969",
  "mirrorEnabled":false,
  "retention":{"verifiedReleases":10,"minimumDays":30,"minimumFreeGiB":30,"maximumGiB":192}
}
JSON
if [[ -e $configuration || -L $configuration ]]; then
  [[ -f $configuration && ! -L $configuration && $(stat -c '%u:%g:%h:%a' "$configuration") == 0:0:1:600 ]]
  # Preserve commissioned resource limits, retained inputs and optional fixture
  # controller settings. The only automatic configuration migration is the
  # exact host-only registry endpoint, with the original bytes retained.
  jq -e '.schemaVersion == "rockingest.local-release-authority.v1" and
    (.registry == "127.0.0.1:5055/topomare" or .registry == "169.254.74.1:5055/topomare")' "$configuration" >/dev/null
  if [[ $(jq -r .registry "$configuration") == 127.0.0.1:5055/topomare ]]; then
    previous_configuration=/etc/topomare/rockingest/local-release.before-host-loopback.json
    if [[ -e $previous_configuration || -L $previous_configuration ]]; then
      [[ -f $previous_configuration && ! -L $previous_configuration && $(stat -c '%u:%g:%h:%a' "$previous_configuration") == 0:0:1:600 ]]
      cmp "$previous_configuration" "$configuration"
    else install -o 0 -g 0 -m 0600 "$configuration" "$previous_configuration"; fi
    jq '.registry="169.254.74.1:5055/topomare"' "$configuration" > "$staging"
    install -o 0 -g 0 -m 0600 "$staging" "$configuration"
  fi
else install -o 0 -g 0 -m 0600 "$staging" "$configuration"; fi
rm "$staging"

installed=/usr/local/libexec/topomare-rockingest-release
version=$root/tools/authority-$commit
if [[ ! -e $version ]]; then
  install -d -m 0700 "$version"
  git -C "$repository" archive "$commit" | tar -x -C "$version"
  find "$version" -type d -exec chmod 0755 '{}' +
  find "$version" -type f -exec chmod 0555 '{}' +
fi
# Only this reviewed authority path may be a version pointer. Candidate and
# artifact inputs remain direct files/directories with independent checks.
if [[ -e $installed || -L $installed ]]; then
  [[ -L $installed && $(stat -c '%u:%g' "$installed") == 0:0 && $(readlink -e "$installed") == "$root/tools/authority-"* ]] || exit 65
  if [[ $(readlink -e "$installed") != "$version" ]]; then
    ln -s "$version" "$installed.pending"
    mv -T "$installed.pending" "$installed"
  fi
else ln -s "$version" "$installed"; fi
install -o 0 -g 0 -m 0644 "$version/ops/local-release/topomare-rockingest-local-release.service" /etc/systemd/system/
install -o 0 -g 0 -m 0644 "$version/ops/local-release/topomare-rockingest-local-release.timer" /etc/systemd/system/
install -o 0 -g 0 -m 0644 "$version/ops/local-release/topomare-rockingest-registry-loopback.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now topomare-rockingest-registry-loopback.service
# Enable the consumer only after signed recovery, all release gates and the
# initial deployment have been commissioned successfully.
printf 'local authority source and configuration provisioned; timer remains disabled\n'
