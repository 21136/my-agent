import assert from "node:assert/strict";
import test from "node:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";


const require = createRequire(import.meta.url);
const ts = require("typescript");
const source = readFileSync(new URL("../electron/approval-mode-remember.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const modUrl = `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`;
const { createApprovalModeRemember } = await import(modUrl);
function fixture({ available = true } = {}) {
  const dir = mkdtempSync(path.join(tmpdir(), "approval-remember-"));
  const key = Buffer.from("test-only-protected-envelope-key");
  const safeStorage = {
    isEncryptionAvailable: () => available,
    encryptString: (value) => Buffer.concat([Buffer.from("protected:"), Buffer.from(value)]),
    decryptString: (value) => { if (!value.subarray(0, 10).equals(Buffer.from("protected:"))) throw new Error("tampered"); return value.subarray(10).toString(); },
  };
  const store = createApprovalModeRemember({ safeStorage, userDataPath: dir, platform: "win32" });
  return { dir, store, close: () => rmSync(dir, { recursive: true, force: true }) };
}
const identity = { root: "C:\\work\\project", dataPath: "C:\\work\\project\\data", profile: "normal", userDataPath: "C:\\Users\\me\\AppData\\my-agent" };

test("protected auto/full grants reload only for their exact canonical identity", async () => {
  const { store, close } = fixture();
  try {
    assert.equal(store.write(identity, "auto").ok, true);
    assert.equal(store.read(identity)?.mode, "auto");
    assert.equal(store.read({ ...identity, root: "C:\\work\\other" }), null);
    assert.equal(store.read({ ...identity, profile: "candidate" }), null);
    assert.equal(store.read(identity)?.mode, "auto");
  } finally { close(); }
});

test("legacy, malformed, tampered, unavailable and mismatch grants fail closed", async () => {
  const { store, dir, close } = fixture();
  try {
    assert.equal(store.read(identity), null);
    assert.equal(store.write(identity, "manual").ok, false);
    store.write(identity, "unrestricted");
    const file = store.filePath(identity);
    const bytes = readFileSync(file); bytes[bytes.length - 1] ^= 0xff;
    writeFileSync(file, bytes);
    assert.equal(store.read(identity), null);
    assert.equal(store.clear(identity).ok, true);
  } finally { close(); }
  const { store: unavailable, close: closeUnavailable } = fixture({ available: false });
  try { assert.equal(unavailable.write(identity, "auto").ok, false); assert.equal(unavailable.read(identity), null); }
  finally { closeUnavailable(); }
});

test("revocation removes durable authority and invalid modes cannot be saved", () => {
  const { store, close } = fixture();
  try {
    assert.equal(store.write(identity, "full").ok, true);
    assert.equal(store.clear(identity).ok, true);
    assert.equal(store.read(identity), null);
    assert.equal(store.write(identity, "manual").ok, false);
  } finally { close(); }
});


test("failed durable revocation is reported and never represented as a successful clear", () => {
  const { store, dir, close } = fixture();
  try {
    const blocker = store.filePath(identity);
    mkdirSync(blocker);
    const result = store.clear(identity);
    assert.equal(result.ok, false);
    assert.equal(result.message?.length > 0, true);
  } finally { close(); }
});

test("native approval consent is opt-in and cancellation precedes revocation or mutation", () => {
  const main = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
  const handler = main.slice(main.indexOf('ipcMain.handle("approval-preferences:set"'), main.indexOf("function unavailableApprovalPreferences", main.indexOf('ipcMain.handle("approval-preferences:set"')));
  assert.match(handler, /checkboxLabel: "记住此设备（重启后自动沿用）", checkboxChecked: false/);
  assert.match(handler, /是否启用全局无需逐次审批/);
  assert.match(handler, /普通工具操作不再逐项确认/);
  assert.ok(handler.indexOf("dialog.showMessageBox(parent") < handler.indexOf("requestApprovalPreferences(control, mode)"), "explicit native confirmation must precede any elevation");
  const cancel = handler.indexOf("if (answer.response !== 0");
  const revoke = handler.indexOf("approvalModeRemember.clear(identity)");
  const mutate = handler.indexOf("requestApprovalPreferences(control, mode)");
  assert.ok(cancel >= 0 && revoke > cancel && mutate > cancel);
});



test("identity-scoped records coexist and clearing one root preserves the other", () => {
  const { store, close } = fixture();
  const other = { ...identity, root: "C:\\work\\second", dataPath: "C:\\work\\second\\data" };
  try {
    assert.equal(store.write(identity, "auto").ok, true);
    assert.equal(store.write(other, "unrestricted").ok, true);
    assert.notEqual(store.filePath(identity), store.filePath(other));
    assert.equal(store.clear(identity).ok, true);
    assert.equal(store.read(identity), null);
    assert.equal(store.read(other)?.mode, "unrestricted");
  } finally { close(); }
});

test("bounded reader rejects oversized records and symlink records", () => {
  const { store, close } = fixture();
  try {
    const target = store.filePath(identity);
    mkdirSync(path.dirname(target), { recursive: true });
    writeFileSync(target, Buffer.alloc(16 * 1024 + 1, 1));
    assert.equal(store.read(identity), null);
    rmSync(target);
    const linkTarget = path.join(path.dirname(target), "external-record.bin");
    writeFileSync(linkTarget, Buffer.from("protected:{}"));
    const fs = require("node:fs");
    try { fs.symlinkSync(linkTarget, target); assert.equal(store.read(identity), null); }
    catch (error) { if (error.code !== "EPERM") throw error; assert.match(source, /lstatSync\(target\)/); }
  } finally { close(); }
});

test("persistent unrestricted indicator and quick revoke require authoritative active state", () => {
  const shell = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
  assert.match(shell, /approvalPreferences.known && approvalPreferences.available && !approvalPreferences.pending && approvalPreferences.mode === "unrestricted"/);
  assert.match(shell, /approval-unrestricted-disable/);
  assert.match(shell, /case "client\.connection\.opened":\s*approvalPreferences = .*known: false.*pending: false.*available: false.*\s*refreshApprovalPreferences\(\)/s);
  assert.match(shell, /case "client\.connection\.closed":[\s\S]*?known: false, pending: false, available: false[\s\S]*?refreshTopbar\(\)/);
  assert.match(shell, /client\.getApprovalPreferences\(\)/);
  assert.match(shell, /void client\.connect\(\)\.then\(\(\) => \{\s*if \(!destroyed\) refreshApprovalPreferences\(\)/);
  assert.ok(shell.indexOf("const off = client.onEvent") < shell.indexOf("void client.connect().then(() => {"), "mount the lifecycle listener before initial/recovery queries");
  assert.match(shell, /refreshApprovalSettingsView\(\);\s*refreshTopbar\(\);\s*break;\s*case "llm_role_models\.state"/);
  assert.match(shell, /setApprovalPreference\("manual"\)/);
});

test("renderer retains authoritative mode while surfacing successful-operation warnings", () => {
  const main = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
  const start = main.indexOf('case "approval_preferences.state"');
  const end = main.indexOf('case "llm_role_models.state"', start);
  const handler = main.slice(start, end);
  assert.match(handler, /event.status === "rejected" && event.state_known === true/);
  assert.match(handler, /message: warning \|\|/);
  assert.match(handler, /error: event.status !== "ok" \|\| !stateKnown \|\| Boolean\(warning\)/);
});

test("unrestricted device grants use the existing OS-protected store", () => {
  const { store, close } = fixture();
  try {
    assert.equal(store.write(identity, "unrestricted").ok, true);
    assert.equal(store.read(identity)?.mode, "unrestricted");
    assert.equal(store.clear(identity).ok, true);
    assert.equal(store.read(identity), null);
    assert.match(source, /safeStorage.encryptString/);
  } finally { close(); }
});

test("startup mismatch revokes only the identity-scoped grant", () => {
  const main = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
  assert.match(main, /current.saved_approval_mode !== grant.mode \|\| current.approval_mode !== "manual"\) \{ approvalModeRemember.clear\(identity\)/);
  assert.match(main, /全局无需逐次审批/);
});



test("remember restore requires successful authoritative GET and rejects inherited-root mismatch", () => {
  const main = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
  assert.match(main, /current\.status !== "ok" \|\| current\.state_known === false/);
  assert.match(main, /inheritedRoot \|\| sameCanonicalPath\(inheritedRoot, root\)/);
  assert.match(main, /!staticAstRequested && !nativeApprovalRequested && !selectedBootstrap/);
});


test("failed old-grant cleanup blocks elevation before POST, but not manual reset", () => {
  const main = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
  const start = main.indexOf('ipcMain.handle("approval-preferences:set"');
  const handler = main.slice(start, main.indexOf("function unavailableApprovalPreferences", start));
  const clear = handler.indexOf("approvalModeRemember.clear(identity)");
  const guard = handler.indexOf('if (mode !== "manual" && clearFailed)');
  const mutate = handler.indexOf("requestApprovalPreferences(control, mode)");
  assert.ok(clear >= 0 && clear < guard && guard < mutate);
  assert.match(handler.slice(guard, mutate), /return unavailableApprovalPreferences\(message\)/);
  assert.match(handler.slice(guard, mutate), /return \{ \.\.\.current, type: "approval_preferences.done", status: "rejected", state_known: true, message \}/);
  assert.match(handler.slice(mutate), /if \(mode === "manual"\) \{\s*return clearFailed \? \{ \.\.\.applied, message:/);
});
