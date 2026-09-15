"""Run the real provisioner in private fixture paths with real OpenSSL.

Only Docker, curl and the separately qualified host network guard are simulated.
The real container-policy validator is used. Run in the bounded root fixture
container; no host registry, network interface, credential or daemon is touched.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "docker.io/library/registry@sha256:" + "a" * 64

DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["REGISTRY_FIXTURE"])
args = sys.argv[1:]
with (root / "docker-calls.jsonl").open("a") as out: out.write(json.dumps(args) + "\n")
state_path = root / "docker-state.json"
state = json.loads(state_path.read_text())
configuration = json.loads((root / "etc/topomare/rockingest/local-release.json").read_text())
certificates = root / "etc/topomare/rockingest/secrets/local-registry"
def inspection():
    qualified = lambda name: name.replace(".", ".host-loopback.", 1) if state["host"] == "169.254.74.1" and name != "ca.crt" else name
    return {"Config": {"Image": configuration["registryImage"], "Labels": {"topomare.local-release-registry": "true"},
                       "Env": ["OTEL_TRACES_EXPORTER=none"]}, "State": {"Status": state["status"]},
        "HostConfig": {"Privileged": False, "ReadonlyRootfs": True, "NetworkMode": "bridge", "CapDrop": ["ALL"], "CapAdd": None,
            "SecurityOpt": ["no-new-privileges"], "Memory": 192 * 1024 * 1024, "NanoCpus": 500000000, "PidsLimit": 128,
            "RestartPolicy": {"Name": "unless-stopped"}, "PortBindings": {"5000/tcp": [{"HostIp": state["host"], "HostPort": "5055"}]}},
        "Mounts": [{"Type": "bind", "Source": configuration["registryStorage"], "Destination": "/var/lib/registry", "RW": True},
            {"Type": "bind", "Source": str(certificates / qualified("config.yml")), "Destination": "/etc/distribution/config.yml", "RW": False},
            *[{"Type": "bind", "Source": str(certificates / qualified(name)), "Destination": "/certs/" + name, "RW": False}
              for name in ["server.crt", "server.key", "ca.crt"]]]}
if args[:2] == ["container", "inspect"] or args[:1] == ["inspect"]:
    if not state["exists"]: sys.exit(1)
    if "--format" in args:
        field = args[args.index("--format") + 1]
        print(configuration["registryImage"] if field == "{{.Config.Image}}" else state["status"] if field == "{{.State.Status}}" else state["host"])
    else: print(json.dumps([inspection()]))
    sys.exit(0)
if args[0] == "stop": state["status"] = "exited"
elif args[0] == "rm": state["exists"] = False
elif args[0] == "start": state["status"] = "running"
elif args[0] == "run":
    state.update(exists=True, host=args[args.index("--publish") + 1].split(":")[0], status="running")
    if os.environ.get("REGISTRY_FAIL_RUN_ONCE") and not (root / "run-interrupted").exists():
        (root / "run-interrupted").touch()
        state["status"] = "created"
        state_path.write_text(json.dumps(state))
        sys.exit(73)
else: sys.exit(64)
state_path.write_text(json.dumps(state))
print("fixture-container")
'''

OPENSSL = r'''#!/usr/bin/env python3
import os, sys
from pathlib import Path
root = Path(os.environ["REGISTRY_FIXTURE"])
if os.environ.get("REGISTRY_FAIL_SIGN_ONCE") and "-req" in sys.argv and "-CA" in sys.argv and not (root / "sign-interrupted").exists():
    (root / "sign-interrupted").touch()
    sys.exit(73)
os.execv(os.environ["REGISTRY_REAL_OPENSSL"], [os.environ["REGISTRY_REAL_OPENSSL"], *sys.argv[1:]])
'''


class RegistryProvisioningTest(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0:
            self.skipTest("requires the bounded root fixture container")
        self.temporary = tempfile.TemporaryDirectory(prefix="registry-provisioning-", dir="/tmp")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.certificates = self.root / "etc/topomare/rockingest/secrets/local-registry"
        self.old_client = self.root / "etc/docker/certs.d/127.0.0.1:5055"
        self.client = self.root / "etc/docker/certs.d/169.254.74.1:5055"
        self.storage = self.root / "storage"
        for directory in [self.certificates, self.old_client, self.client, self.storage]:
            directory.mkdir(parents=True, mode=0o700)
        self.configuration = self.root / "etc/topomare/rockingest/local-release.json"
        self.write(self.configuration, json.dumps({"registry": "169.254.74.1:5055/topomare", "registryImage": IMAGE,
                                                  "registryStorage": str(self.storage)}), 0o600)
        self.write(self.root / "docker-state.json", json.dumps({"host": "127.0.0.1", "exists": True, "status": "running"}), 0o600)
        operations = self.root / "ops/local-release"
        operations.mkdir(parents=True)
        prefixes = {"/etc/topomare/rockingest": str(self.root / "etc/topomare/rockingest"),
                    "/etc/docker/certs.d": str(self.root / "etc/docker/certs.d"),
                    "/srv/topomare-data/release-authority/registry": str(self.storage),
                    "/run/rockingest-registry-provision.lock": str(self.root / "provision.lock")}
        for name in ["provision-registry.sh", "validate-registry.mjs"]:
            content = (ROOT / "ops/local-release" / name).read_text()
            for old, new in prefixes.items():
                content = content.replace(old, new)
            if name == "provision-registry.sh":
                # Fixture tmpfs is deliberately noexec. Explicit interpreters
                # dispatch the three simulated commands without relaxing it.
                content = content.replace('umask 077\n', 'umask 077\n'
                    'docker() { python3 "$REGISTRY_FIXTURE/bin/docker" "$@"; }\n'
                    'openssl() { python3 "$REGISTRY_FIXTURE/bin/openssl" "$@"; }\n'
                    'curl() { bash "$REGISTRY_FIXTURE/bin/curl" "$@"; }\n', 1)
                content = content.replace(
                    'scratch=$(mktemp -d /run/rockingest-registry-pki.XXXXXXXX)',
                    'scratch=$(mktemp -d /tmp/rockingest-registry-pki.XXXXXXXX)',
                )
                content = content.replace('"$directory/registry-loopback.sh" check', 'bash "$directory/registry-loopback.sh" check')
            self.write(operations / name, content, 0o700)
        self.write(operations / "registry-loopback.sh", '#!/bin/bash\n[[ $# == 1 && $1 == check ]]\n', 0o700)
        for name in ["scripts/lib/local-release-contract.mjs", "scripts/release-build-contract.mjs"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        binary = self.root / "bin"
        binary.mkdir()
        self.write(binary / "docker", DOCKER, 0o700)
        self.write(binary / "openssl", OPENSSL, 0o700)
        self.write(binary / "curl", '#!/bin/bash\nfor arg; do if [[ $arg == --key ]]; then exit 0; fi; done\nexit 22\n', 0o700)
        self.environment = os.environ | {"PATH": str(binary) + ":" + os.environ["PATH"], "REGISTRY_FIXTURE": str(self.root),
                                       "REGISTRY_REAL_OPENSSL": shutil.which("openssl")}
        self.script = operations / "provision-registry.sh"
        # Fast real fixture keys, separate from any deployed identity.
        self.openssl("req", "-x509", "-newkey", "ed25519", "-nodes", "-days", "30", "-subj", "/CN=Fixture-Registry-CA",
                     "-keyout", self.certificates / "ca.key", "-out", self.certificates / "ca.crt")
        (self.certificates / "ca.key").chmod(0o400)
        (self.certificates / "ca.crt").chmod(0o600)
        self.openssl("genpkey", "-algorithm", "ed25519", "-out", self.old_client / "client.key")
        (self.old_client / "client.key").chmod(0o400)
        self.leaf(self.old_client / "client.key", self.old_client / "client.cert", "extendedKeyUsage=clientAuth")
        self.copy(self.certificates / "ca.crt", self.old_client / "ca.crt", 0o444)
        self.copy(self.old_client / "client.cert", self.certificates / "client.crt", 0o444)
        # Preserve the old endpoint's files too, although Docker is simulated.
        self.openssl("genpkey", "-algorithm", "ed25519", "-out", self.certificates / "server.key")
        (self.certificates / "server.key").chmod(0o400)
        self.leaf(self.certificates / "server.key", self.certificates / "server.crt",
                  "subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth")
        self.write(self.certificates / "config.yml", "historical exact config bytes\n", 0o600)
        self.historical = {path: self.digest(path) for path in [*self.old_client.iterdir(),
            *(self.certificates / name for name in ["ca.key", "ca.crt", "client.crt", "server.key", "server.crt", "config.yml"])]}

    @staticmethod
    def write(path, value, mode):
        path.write_text(value)
        path.chmod(mode)

    @staticmethod
    def copy(source, target, mode):
        shutil.copyfile(source, target)
        target.chmod(mode)

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def openssl(self, *arguments):
        result = subprocess.run([self.environment["REGISTRY_REAL_OPENSSL"], *map(str, arguments)], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, "real fixture OpenSSL operation failed: " + result.stderr.decode())

    def leaf(self, key, certificate, extensions):
        self.openssl("req", "-new", "-key", key, "-subj", "/CN=Fixture-Registry", "-out", self.root / "request.csr")
        self.write(self.root / "extensions", extensions + "\n", 0o600)
        self.openssl("x509", "-req", "-in", self.root / "request.csr", "-CA", self.certificates / "ca.crt",
                     "-CAkey", self.certificates / "ca.key", "-set_serial", "42", "-days", "30", "-extfile", self.root / "extensions",
                     "-out", certificate)
        certificate.chmod(0o600)

    def run_provisioner(self, *, succeeds=True, extra=None):
        result = subprocess.run(["bash", str(self.script)], env=self.environment | (extra or {}),
                                capture_output=True, timeout=60)
        if succeeds:
            self.assertEqual(result.returncode, 0, result.stderr.decode() + result.stdout.decode())
        else:
            self.assertNotEqual(result.returncode, 0, "invalid or interrupted provisioning unexpectedly succeeded")
        return result

    def calls(self):
        path = self.root / "docker-calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_preserved(self):
        for path, digest in self.historical.items():
            self.assertEqual(self.digest(path), digest, "historical bytes changed: " + path.name)

    def assert_no_stop(self):
        self.assertFalse(any(call[0] in {"stop", "rm", "run", "start"} for call in self.calls()))

    def test_endpoint_migration_preserves_keys_and_exact_retry(self):
        self.run_provisioner()
        self.assert_preserved()
        self.assertEqual(self.digest(self.old_client / "client.key"), self.digest(self.client / "client.key"))
        self.assertEqual(self.digest(self.old_client / "client.cert"), self.digest(self.client / "client.cert"))
        baseline = {path: self.digest(path) for path in [*self.client.iterdir(), *self.certificates.iterdir()]}
        self.run_provisioner()
        self.assert_preserved()
        for path, digest in baseline.items():
            self.assertEqual(self.digest(path), digest, "retry replaced a published file: " + path.name)
        self.assertEqual(sum(call[0] == "run" for call in self.calls()), 1)
        self.assertEqual(sum(call[0] == "stop" for call in self.calls()), 1)

    def test_retry_completes_partially_copied_client_without_replacing_private_key(self):
        self.copy(self.old_client / "client.key", self.client / "client.key", 0o400)
        digest = self.digest(self.client / "client.key")
        self.run_provisioner()
        self.assertEqual(self.digest(self.client / "client.key"), digest)
        self.assertEqual(self.digest(self.client / "client.cert"), self.digest(self.old_client / "client.cert"))
        self.assertEqual(self.digest(self.client / "ca.crt"), self.digest(self.certificates / "ca.crt"))
        self.assert_preserved()

    def test_retry_resumes_failed_signing_with_the_original_server_key(self):
        self.run_provisioner(succeeds=False, extra={"REGISTRY_FAIL_SIGN_ONCE": "1"})
        key = self.certificates / "server.host-loopback.key"
        self.assertTrue(key.is_file())
        self.assertFalse((self.certificates / "server.host-loopback.crt").exists())
        digest = self.digest(key)
        self.assert_no_stop()
        self.run_provisioner(extra={"REGISTRY_FAIL_SIGN_ONCE": "1"})
        self.assertEqual(self.digest(key), digest)
        self.assert_preserved()

    def test_retry_starts_only_the_validated_container_left_by_interrupted_run(self):
        self.run_provisioner(succeeds=False, extra={"REGISTRY_FAIL_RUN_ONCE": "1"})
        self.assertEqual(json.loads((self.root / "docker-state.json").read_text())["status"], "created")
        self.run_provisioner(extra={"REGISTRY_FAIL_RUN_ONCE": "1"})
        self.assertEqual(sum(call[0] == "run" for call in self.calls()), 1)
        self.assertEqual(sum(call[0] == "start" for call in self.calls()), 1)
        self.assert_preserved()

    def test_weak_or_indirect_private_key_is_rejected_before_registry_stop(self):
        self.copy(self.old_client / "client.key", self.client / "client.key", 0o600)
        self.run_provisioner(succeeds=False)
        self.assert_no_stop()
        (self.client / "client.key").unlink()
        (self.client / "client.key").symlink_to(self.old_client / "client.key")
        self.run_provisioner(succeeds=False)
        self.assert_no_stop()
        self.assert_preserved()

    def test_wrong_certificate_key_or_server_name_is_rejected_before_registry_stop(self):
        key = self.certificates / "server.host-loopback.key"
        certificate = self.certificates / "server.host-loopback.crt"
        self.copy(self.certificates / "server.key", key, 0o400)
        self.copy(self.certificates / "server.crt", certificate, 0o600)
        self.run_provisioner(succeeds=False)
        self.assert_no_stop()
        certificate.unlink()
        self.leaf(self.old_client / "client.key", certificate, "subjectAltName=IP:169.254.74.1\nextendedKeyUsage=serverAuth")
        self.run_provisioner(succeeds=False)
        self.assert_no_stop()
        self.assert_preserved()

    def test_only_bounded_unpublished_atomic_files_are_removed_on_retry(self):
        stale = self.client / ".registry-pki.ABCDEFGH"
        self.write(stale, "incomplete unpublished fixture\n", 0o400)
        self.run_provisioner()
        self.assertFalse(stale.exists())
        self.assert_preserved()
        stale.symlink_to(self.client / "client.key")
        prior_calls = len(self.calls())
        self.run_provisioner(succeeds=False)
        self.assertTrue(stale.is_symlink())
        self.assertEqual(len(self.calls()), prior_calls)


if __name__ == "__main__":
    unittest.main()
