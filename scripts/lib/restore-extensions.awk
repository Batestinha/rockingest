BEGIN {
  count = split(extensions, names, " ")
  for (i = 1; i <= count; i++) expected[names[i]] = 1
}
/^;/ { print; next }
/ EXTENSION / {
  kind = ""
  if ($4 == "EXTENSION" && $5 == "-") { kind = "create"; name = $6 }
  if ($4 == "COMMENT" && $5 == "-" && $6 == "EXTENSION") { kind = "comment"; name = $7 }
  gsub(/"/, "", name)
  if (kind == "" || !(name in expected) || seen[kind, name]++) {
    print "unexpected or duplicate extension archive entry: " $0 > "/dev/stderr"
    failed = 1
    exit 42
  }
  print ";" $0
  next
}
{ print }
END {
  if (failed) exit 42
  for (name in expected) {
    if (seen["create", name] != 1 || seen["comment", name] != 1) {
      print "missing extension create/comment pair: " name > "/dev/stderr"
      exit 43
    }
  }
}
