#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

release_root=${1:-}
role=${2:-}
readonly known_roles=(database api web gateway ingestion web-capture automation)

[[ $# == 2 && "$release_root" == /* && -d "$release_root" && ! -L "$release_root" ]] || {
  printf 'usage: %s /absolute/release-root role\n' "$0" >&2
  exit 64
}
case "$role" in
  database|api|web|gateway|ingestion|web-capture|automation) ;;
  *) printf 'unsupported OCI scan role: %s\n' "$role" >&2; exit 64 ;;
esac

inventory="$release_root/inventory.json"
[[ -f "$inventory" && ! -L "$inventory" ]] || {
  printf 'release inventory is unavailable\n' >&2
  exit 65
}
archive=$(jq -er --arg role "$role" '
  [.artifacts[] | select(.role == $role) | .archive] as $archives
  | if ($archives | length) == 1 then $archives[0]
    else error("release role must identify exactly one archive") end
  | select(type == "string" and test("^[a-z0-9-]+\\.oci\\.tar$"))
' "$inventory")
[[ "$archive" == "$role.oci.tar" ]] || {
  printf 'release archive does not match its scan role\n' >&2
  exit 65
}
archive_path="$release_root/$archive"
[[ -f "$archive_path" && ! -L "$archive_path" ]] || {
  printf 'release OCI archive is unavailable\n' >&2
  exit 65
}

# Keep at most one expanded layout on the hosted runner. The seven immutable
# tar archives remain untouched for later publication.
for known_role in "${known_roles[@]}"; do
  old_layout="$release_root/$known_role.oci"
  if [[ -L "$old_layout" || (-e "$old_layout" && ! -d "$old_layout") ]]; then
    printf 'refused unsafe OCI scan layout: %s\n' "$old_layout" >&2
    exit 65
  fi
  if [[ -d "$old_layout" ]]; then
    rm -rf -- "$old_layout"
  fi
done

layout="$release_root/$role.oci"
install -d -m 0700 "$layout"
tar --extract --file "$archive_path" --directory "$layout" \
  --no-same-owner --no-same-permissions
[[ -f "$layout/index.json" && ! -L "$layout/index.json" \
   && -f "$layout/oci-layout" && ! -L "$layout/oci-layout" \
   && -d "$layout/blobs/sha256" && ! -L "$layout/blobs/sha256" \
   && -z $(find "$layout" -type l -print -quit) \
   && -z $(find "$layout" ! -type d ! -type f -print -quit) ]] || {
  printf 'expanded OCI scan layout is invalid\n' >&2
  exit 65
}
