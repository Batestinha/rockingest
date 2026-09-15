import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { requireValue, canonicalJson } from "../../scripts/lib/local-release-contract.mjs";

// Docker treats all 127/8 registries as insecure and omits their client TLS
// certificates. A single host-scope address on lo keeps mutual TLS usable.
export const REGISTRY_LOOPBACK_ADDRESS = "169.254.74.1";
export const REGISTRY_LOOPBACK_TABLE = "rockingest_registry_local";
export const REGISTRY_LOOPBACK_COMMENT = "Rockingest registry: reject ingress outside loopback";
export const REGISTRY_LOOPBACK_REPLY_COMMENT = "Rockingest registry: allow tracked replies to host requests";
export const REGISTRY_LOOPBACK_UNIT = "/etc/systemd/system/topomare-rockingest-registry-loopback.service";
export const registryLoopbackRules = `table inet ${REGISTRY_LOOPBACK_TABLE} {
  chain ingress {
    type filter hook prerouting priority -150; policy accept;
    ip daddr ${REGISTRY_LOOPBACK_ADDRESS} ct direction reply ct state established accept comment "${REGISTRY_LOOPBACK_REPLY_COMMENT}"
    iifname != "lo" ip daddr ${REGISTRY_LOOPBACK_ADDRESS} drop comment "${REGISTRY_LOOPBACK_COMMENT}"
  }
}\n`;

export function validateLoopbackAddress(interfaces, required = true) {
  requireValue(Array.isArray(interfaces), "invalid interface inventory");
  const entries = interfaces.flatMap(item => (item.addr_info ?? []).filter(address => address.local === REGISTRY_LOOPBACK_ADDRESS).map(address => ({ item, address })));
  if (!required && entries.length === 0) return false;
  requireValue(entries.length === 1, "registry address must have exactly one owner");
  const { item, address } = entries[0];
  requireValue(item.ifname === "lo" && item.flags?.includes("LOOPBACK") && item.flags.includes("UP")
    && address.family === "inet" && address.prefixlen === 32 && address.scope === "host" && address.label === "lo:rockingest",
  "registry address is not restricted to host-scope loopback");
  return true;
}
export function validateLoopbackRules(value) {
  requireValue(Array.isArray(value?.nftables), "invalid registry firewall inventory");
  const objects = value.nftables.filter(item => !item.metainfo);
  requireValue(objects.length === 4, "unexpected registry firewall objects");
  const table = objects.find(item => item.table)?.table, chain = objects.find(item => item.chain)?.chain;
  const [reply, rule] = objects.filter(item => item.rule).map(item => item.rule);
  requireValue(table?.family === "inet" && table.name === REGISTRY_LOOPBACK_TABLE && !(table.flags?.length), "registry firewall table changed");
  requireValue(chain?.family === "inet" && chain.table === table.name && chain.name === "ingress" && chain.type === "filter"
    && chain.hook === "prerouting" && chain.prio === -150 && chain.policy === "accept", "registry ingress chain changed");
  // Docker's OUTPUT DNAT can select this host address as the source. Replies
  // then enter through its bridge. Conntrack is available after priority -200;
  // admitting only the reply direction preserves local connections while new
  // ingress is rejected before Docker's destination translation at -100.
  const replyExpression = [
    { match: { op: "==", left: { payload: { protocol: "ip", field: "daddr" } }, right: REGISTRY_LOOPBACK_ADDRESS } },
    { match: { op: "==", left: { ct: { key: "direction" } }, right: "reply" } },
    { match: { op: "in", left: { ct: { key: "state" } }, right: "established" } },
    { accept: null }
  ];
  requireValue(reply?.family === "inet" && reply.table === table.name && reply.chain === "ingress" && reply.comment === REGISTRY_LOOPBACK_REPLY_COMMENT
    && canonicalJson(reply.expr) === canonicalJson(replyExpression), "registry reply exception must match only tracked established replies");
  const expression = [
    { match: { op: "!=", left: { meta: { key: "iifname" } }, right: "lo" } },
    { match: { op: "==", left: { payload: { protocol: "ip", field: "daddr" } }, right: REGISTRY_LOOPBACK_ADDRESS } },
    { drop: null }
  ];
  requireValue(rule?.family === "inet" && rule.table === table.name && rule.chain === "ingress" && rule.comment === REGISTRY_LOOPBACK_COMMENT
    && canonicalJson(rule.expr) === canonicalJson(expression), "registry ingress must reject all non-loopback traffic before DNAT");
  return true;
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const mode = process.argv[2];
  if (mode === "rules") process.stdout.write(registryLoopbackRules);
  else {
    const value = JSON.parse(readFileSync(0, "utf8"));
    if (mode === "check-rules") validateLoopbackRules(value);
    else if (mode === "check-address") validateLoopbackAddress(value);
    else if (mode === "address-present") { if (!validateLoopbackAddress(value, false)) process.exitCode = 3; }
    else throw new Error("Unknown loopback validation operation");
  }
}
