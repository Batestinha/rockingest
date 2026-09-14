#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 1 ]] || exit 77
input=$1
[[ $input == /root/rockingest-local-bootstrap-* && -d $input && ! -L $input \
   && $(readlink -e "$input") == "$input" && $(stat -c '%u:%g:%a' "$input") == 0:0:700 ]] || exit 65
root=/srv/topomare-data/release-authority
[[ $(lsblk -ndo TYPE "$(findmnt -T "$root" -no SOURCE)") == crypt ]] || exit 65
for spec in platform:e24b9c10a9b6050e763423670eb64fbec265984b rockdb:a4046a7028e6104ea06c51051915de794a790f2e; do
  name=${spec%%:*}; commit=${spec#*:}; destination=$root/providers/$name
  bundle=$input/platform-e24.bundle
  if [[ $name == rockdb ]]; then
    # The supplied provider provenance began at this shallow boundary. Keep
    # that explicit metadata; parser promotion uses the full Rockingest Git.
    bundle=$input/provider-rockdb-a404.git
    [[ -d $bundle && ! -L $bundle && $(readlink -e "$bundle") == "$bundle" \
       && $(stat -c '%u:%g:%a' "$bundle") == 0:0:700 \
       && $(cat "$bundle/shallow") == 446fc145777b3fcfddae47a310eafc08aec52836 ]] || exit 65
    git -C "$bundle" fsck --no-dangling
  else
    [[ -f $bundle && ! -L $bundle && $(stat -c '%u:%g:%h:%a' "$bundle") == 0:0:1:600 ]] || exit 65
  fi
  if [[ ! -e $destination ]]; then
    git -c transfer.fsckObjects=true clone --no-local --no-checkout "$bundle" "$destination"
    git -C "$destination" remote remove origin
    git -C "$destination" config core.hooksPath /dev/null
    git -C "$destination" checkout --detach "$commit"
  else
    [[ -d $destination && ! -L $destination && $(readlink -e "$destination") == "$destination" \
       && $(stat -c '%u:%g' "$destination") == 0:0 \
       && -z $(git -C "$destination" status --porcelain) && -z $(git -C "$destination" remote) ]] || exit 65
    previous=$(git -C "$destination" rev-parse HEAD)
    if [[ $previous != "$commit" ]]; then
      # Only the reviewed upgrade from the initially commissioned contracts.
      # Keep the old objects and the explicit RockDB shallow boundary intact.
      case $name:$previous in
        platform:2c4d06869124190e12c86334b8b6f6560c8ddbfa|rockdb:8a43ceda4e16f8bacf5ef5cd4e6a1df0806563f6) ;;
        *) exit 65 ;;
      esac
      git -c core.hooksPath=/dev/null -C "$destination" fetch --no-tags --update-shallow "$bundle" HEAD
      git -c core.hooksPath=/dev/null -C "$destination" checkout --detach "$commit"
    fi
  fi
  [[ -d $destination && ! -L $destination && $(readlink -e "$destination") == "$destination" \
     && $(stat -c '%u:%g' "$destination") == 0:0 \
     && $(git -C "$destination" rev-parse HEAD) == "$commit" \
     && -z $(git -C "$destination" status --porcelain) && -z $(git -C "$destination" remote) ]] || exit 65
  git -C "$destination" fsck --no-dangling
done
installed=/usr/local/libexec/topomare-rockingest-release
node --input-type=module - "$installed" "$input" "$root" <<'JS'
import { readFile, lstat, copyFile, chmod } from 'node:fs/promises';
const [installed,input,root]=process.argv.slice(2);
const {verifyBuildInputs}=await import(`${installed}/scripts/local-build-inputs.mjs`);
const lock=JSON.parse(await readFile(`${installed}/ops/local-release/build-inputs.lock.json`));
await verifyBuildInputs(`${input}/inputs`,lock);
for(const file of lock.files) {
  const destination=`${root}/inputs/${file.name}`;
  if(!await lstat(destination).catch(()=>null)) {
    await copyFile(`${input}/inputs/${file.name}`,destination,1); await chmod(destination,0o600);
  }
}
await verifyBuildInputs(`${root}/inputs`,lock);
JS
printf 'retained provider source and checked build inputs provisioned\n'
