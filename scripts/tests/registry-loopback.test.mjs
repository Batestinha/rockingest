import assert from "node:assert/strict";
import test from "node:test";
import { validateLoopbackAddress, validateLoopbackRules, REGISTRY_LOOPBACK_ADDRESS as address, REGISTRY_LOOPBACK_TABLE as table,
  REGISTRY_LOOPBACK_COMMENT as comment, REGISTRY_LOOPBACK_REPLY_COMMENT as replyComment } from "../../ops/local-release/registry-loopback.mjs";

const addresses = () => [{ ifname: "lo", flags: ["LOOPBACK", "UP"], addr_info: [{ local: address, family: "inet", prefixlen: 32, scope: "host", label: "lo:rockingest" }] }];
const rules = () => ({ nftables: [{ metainfo: {} }, { table: { family: "inet", name: table, handle: 1 } },
  { chain: { family: "inet", table, name: "ingress", type: "filter", hook: "prerouting", prio: -150, policy: "accept" } },
  { rule: { family: "inet", table, chain: "ingress", comment: replyComment, expr: [
    { match: { op: "==", left: { payload: { protocol: "ip", field: "daddr" } }, right: address } },
    { match: { op: "==", left: { ct: { key: "direction" } }, right: "reply" } },
    { match: { op: "in", left: { ct: { key: "state" } }, right: "established" } }, { accept: null }
  ] } },
  { rule: { family: "inet", table, chain: "ingress", comment, expr: [
    { match: { op: "!=", left: { meta: { key: "iifname" } }, right: "lo" } },
    { match: { op: "==", left: { payload: { protocol: "ip", field: "daddr" } }, right: address } }, { drop: null }
  ] } }] });
test("registry uses only one fixed host-scope address on the active loopback interface", () => {
  assert.equal(validateLoopbackAddress(addresses()), true);
  assert.equal(validateLoopbackAddress([], false), false);
  for (const change of [value => value[0].ifname = "eth0", value => value[0].flags = ["UP"], value => value.push(value[0]),
    value => value[0].addr_info[0].scope = "global", value => value[0].addr_info[0].prefixlen = 24,
    value => value[0].addr_info[0].local = "169.254.74.2", value => value[0].addr_info[0].label = "lo"]) {
    const value = addresses(); change(value); assert.throws(() => validateLoopbackAddress(value));
  }
});
test("registry admits tracked replies and rejects non-loopback requests before Docker address translation", () => {
  assert.equal(validateLoopbackRules(rules()), true);
  for (const change of [value => value.nftables[2].chain.prio = 0, value => value.nftables[2].chain.hook = "input",
    value => value.nftables[2].chain.prio = -310,
    value => value.nftables[4].rule.expr[0].match.op = "==", value => value.nftables[4].rule.expr[0].match.right = "eth0",
    value => value.nftables[4].rule.expr[1].match.right = "0.0.0.0/0", value => value.nftables[4].rule.expr[2] = { accept: null },
    value => value.nftables.push({ rule: { accept: true } }), value => value.nftables[4].rule.expr.pop(),
    value => value.nftables[3].rule.expr[0].match.right = "0.0.0.0/0",
    value => value.nftables[3].rule.expr[1].match.right = "original",
    value => value.nftables[3].rule.expr[2].match.right = "new",
    value => value.nftables[3].rule.expr.splice(1, 1),
    value => [value.nftables[3], value.nftables[4]] = [value.nftables[4], value.nftables[3]]]) {
    const value = rules(); change(value); assert.throws(() => validateLoopbackRules(value));
  }
});
