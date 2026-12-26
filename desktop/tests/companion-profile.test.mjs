import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const exports = {};
const source = readFileSync(new URL("../src/shells/unified/companion.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
new Function("exports", js)(exports);
const { applyPartnerNameFromServer, buildCompanionSyncPayload, currentPartnerName } = exports;
const values = new Map();
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem: key => values.get(key) ?? null,
  setItem: (key, value) => values.set(key, value),
} });

test("backend banner/profile name is authoritative and updates the displayed nickname source", () => {
  values.set("partner_name", "旧昵称");
  assert.equal(applyPartnerNameFromServer("忆梦"), "忆梦");
  assert.equal(currentPartnerName(), "忆梦");
});

test("invalid backend nickname cannot replace the current value", () => {
  values.set("partner_name", "忆梦");
  assert.equal(applyPartnerNameFromServer("   "), null);
  assert.equal(applyPartnerNameFromServer("x".repeat(25)), null);
  assert.equal(applyPartnerNameFromServer(42), null);
  assert.equal(currentPartnerName(), "忆梦");
});

test("automatic sync keeps companion fields but never requests a name save", () => {
  values.set("partner_name", "忆梦");
  const payload = buildCompanionSyncPayload(1_800_000_000_000);
  assert.equal(payload.type, "companion.sync");
  assert.equal(payload.partner_name, "忆梦");
  assert.equal(Object.hasOwn(payload, "save_name"), false);
  assert.ok(Array.isArray(payload.stickers));
});

test("only explicit nickname save opts into backend persistence", () => {
  const payload = buildCompanionSyncPayload(1_800_000_000_000, { partnerName: "新昵称", saveName: true });
  assert.equal(payload.partner_name, "新昵称");
  assert.equal(payload.save_name, true);
});
