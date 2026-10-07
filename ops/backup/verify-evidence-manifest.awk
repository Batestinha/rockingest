# Keep this compatible with the database image's mawk, which has no interval
# expressions. The restored database reference comparison checks path ordering;
# the digest at the beginning of each record has no ordering relationship.
{
  digest = substr($0, 1, 64)
  relative = substr($0, 67)
  if (length(digest) != 64 || digest ~ /[^a-f0-9]/ || substr($0, 65, 2) != "  ") exit 1
  if (relative !~ /^[A-Za-z0-9._\/-]+$/ || relative ~ /^\// || index(relative, "//")) exit 1
  if (relative ~ /(^|\/)\.\.?($|\/)/ || relative in seen) exit 1
  seen[relative] = 1
}
