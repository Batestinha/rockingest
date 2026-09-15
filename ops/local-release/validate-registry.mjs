import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { requireValue } from "../../scripts/lib/local-release-contract.mjs";

export function validateRegistry(container, configuration) {
  const { registry, registryImage: image, registryStorage: storage } = configuration;
  const match = /^(127\.0\.0\.1|169\.254\.74\.1):([1-9][0-9]{0,4})\/topomare$/u.exec(registry);
  requireValue(match && Number(match[2]) <= 65535 && storage === "/srv/topomare-data/release-authority/registry",
    "invalid registry configuration");
  const host = container.HostConfig;
  requireValue(container.Config.Image === image && container.Config.Labels?.["topomare.local-release-registry"] === "true",
    "registry image or ownership changed");
  requireValue(!host.Privileged && host.ReadonlyRootfs && host.NetworkMode === "bridge" &&
    JSON.stringify(host.CapDrop) === '["ALL"]' && !(host.CapAdd?.length) &&
    host.SecurityOpt?.includes("no-new-privileges") && host.Memory === 192 * 1024 * 1024 &&
    host.NanoCpus === 500000000 && host.PidsLimit === 128 && !(host.Devices?.length) &&
    !(host.DeviceRequests?.length) && !(host.VolumesFrom?.length) && !(host.Links?.length),
  "registry isolation or resource limits changed");
  const ports = host.PortBindings;
  requireValue(Object.keys(ports).length === 1 && ports["5000/tcp"]?.length === 1 &&
    ports["5000/tcp"][0].HostIp === match[1] && ports["5000/tcp"][0].HostPort === match[2],
  "registry must publish only its configured loopback port");
  const certificates = "/etc/topomare/rockingest/secrets/local-registry";
  const qualifiedName = name => match[1] === "169.254.74.1" && name !== "ca.crt" ? name.replace(".", ".host-loopback.") : name;
  const expected = new Map([
    ["/var/lib/registry", [storage, true]],
    ["/etc/distribution/config.yml", [`${certificates}/${qualifiedName("config.yml")}`, false]],
    ...["server.crt", "server.key", "ca.crt"].map(name => [`/certs/${name}`, [`${certificates}/${qualifiedName(name)}`, false]]),
  ]);
  requireValue(container.Mounts.length === expected.size, "registry has unexpected mounts");
  for (const mount of container.Mounts) {
    const binding = expected.get(mount.Destination);
    requireValue(binding && mount.Type === "bind" && mount.Source === binding[0] && mount.RW === binding[1],
      "registry storage or TLS mount changed");
    expected.delete(mount.Destination);
  }
  requireValue(!expected.size && host.RestartPolicy.Name === "unless-stopped" &&
    container.Config.Env.includes("OTEL_TRACES_EXPORTER=none"), "registry runtime configuration changed");
  return true;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const values = JSON.parse(readFileSync(0, "utf8"));
  requireValue(values.length === 1, "expected one local registry");
  validateRegistry(values[0], JSON.parse(readFileSync(process.argv[2], "utf8")));
}
