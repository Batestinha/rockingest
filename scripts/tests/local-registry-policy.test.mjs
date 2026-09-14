import test from "node:test";
import assert from "node:assert/strict";
import { validateRegistry } from "../../ops/local-release/validate-registry.mjs";

const configuration = { registry: "127.0.0.1:5055/topomare", registryImage: "docker.io/library/registry@sha256:" + "a".repeat(64),
  registryStorage: "/srv/topomare-data/release-authority/registry" };
function fixture() {
  const certificates = "/etc/topomare/rockingest/secrets/local-registry";
  return { Config: { Image: configuration.registryImage, Labels: { "topomare.local-release-registry": "true" },
    Env: ["OTEL_TRACES_EXPORTER=none"] },
  HostConfig: { Privileged: false, ReadonlyRootfs: true, NetworkMode: "bridge", CapDrop: ["ALL"], CapAdd: null,
    SecurityOpt: ["no-new-privileges"], Memory: 192 * 1024 * 1024, NanoCpus: 500000000, PidsLimit: 128,
    RestartPolicy: { Name: "unless-stopped" }, PortBindings: { "5000/tcp": [{ HostIp: "127.0.0.1", HostPort: "5055" }] } },
  Mounts: [ { Type: "bind", Source: configuration.registryStorage, Destination: "/var/lib/registry", RW: true },
    { Type: "bind", Source: `${certificates}/config.yml`, Destination: "/etc/distribution/config.yml", RW: false },
    ...["server.crt", "server.key", "ca.crt"].map(name => ({ Type: "bind", Source: `${certificates}/${name}`, Destination: `/certs/${name}`, RW: false })) ] };
}
test("the pinned registry has only bounded runtime and read-only TLS mounts", () => {
  assert.equal(validateRegistry(fixture(), configuration), true);
});
test("registry drift cannot expose storage, keys, public ports or host privileges", () => {
  for (const mutate of [
    value => { value.HostConfig.PortBindings["5000/tcp"][0].HostIp = "0.0.0.0"; },
    value => { value.HostConfig.PortBindings["80/tcp"] = [{ HostIp: "127.0.0.1", HostPort: "80" }]; },
    value => { value.Mounts[3].RW = true; },
    value => { value.Mounts[0].Source = "/"; },
    value => { value.Mounts.push({ Type: "bind", Source: "/var/run/docker.sock", Destination: "/var/run/docker.sock", RW: true }); },
    value => { value.HostConfig.Privileged = true; },
    value => { value.HostConfig.Memory = 0; },
    value => { value.Config.Image = "registry:latest"; },
    value => { value.HostConfig.NetworkMode = "host"; },
  ]) {
    const value = fixture(); mutate(value);
    assert.throws(() => validateRegistry(value, configuration));
  }
});
