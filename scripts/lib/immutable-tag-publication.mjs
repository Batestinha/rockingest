const absentManifestPattern = /manifest unknown|not found|name unknown/iu;

function failure(message) {
  return new Error(`production release publication failed: ${message}`);
}

function observedDigest(inspection) {
  return typeof inspection.stdout === "string" ? inspection.stdout.trim() : "";
}

export function reconcileImmutableTag({
  immutableTag,
  expectedDigest,
  role,
  inspectTag,
  publishTag,
}) {
  const preflight = inspectTag();
  if (!preflight.error && preflight.status === 0) {
    const digest = observedDigest(preflight);
    if (digest !== expectedDigest) {
      throw failure(`${immutableTag} already exists with a different digest; refusing overwrite`);
    }
    return digest;
  }

  if (preflight.error || typeof preflight.status !== "number" ||
      !absentManifestPattern.test(preflight.stderr ?? "")) {
    throw failure(`could not prove ${immutableTag} is absent`);
  }

  publishTag();
  const verification = inspectTag();
  if (verification.error || verification.status !== 0 ||
      observedDigest(verification) !== expectedDigest) {
    throw failure(`${role} registry digest changed`);
  }
  return observedDigest(verification);
}
