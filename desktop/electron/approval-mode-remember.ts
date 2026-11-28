import { closeSync, fstatSync, lstatSync, mkdirSync, openSync, realpathSync, renameSync, rmSync, writeFileSync, readSync } from "node:fs";
import path from "node:path";
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";

export type ApprovalRememberMode = "auto" | "full" | "unrestricted";
export type ApprovalRememberIdentity = { root: string; dataPath: string; profile: string; userDataPath: string };
type Grant = { version: 1; identity: string; mode: ApprovalRememberMode };
type SafeStorage = { isEncryptionAvailable(): boolean; encryptString(value: string): Buffer; decryptString(value: Buffer): string };
const FILE_PREFIX = "approval-mode-remember-";
const MAX_BYTES = 16 * 1024;

function canonical(value: string): string {
  let resolved = path.resolve(value);
  try { resolved = realpathSync.native(resolved); } catch { /* newly provisioned roots bind by normalized absolute path */ }
  resolved = resolved.replace(/[\\/]+$/, "");
  return process.platform === "win32" || /^[a-zA-Z]:[\\/]/.test(resolved) ? resolved.toLowerCase() : resolved;
}
function identityDigest(identity: ApprovalRememberIdentity): string {
  const material = JSON.stringify({ root: canonical(identity.root), dataPath: canonical(identity.dataPath), profile: identity.profile, userDataPath: canonical(identity.userDataPath) });
  return createHash("sha256").update(material).digest("hex");
}
function validMode(value: unknown): value is ApprovalRememberMode { return value === "auto" || value === "full" || value === "unrestricted"; }

export function createApprovalModeRemember(options: { safeStorage: SafeStorage; userDataPath: string; platform: string }) {
  const protectedStorageAvailable = () => options.platform === "win32" && options.safeStorage.isEncryptionAvailable();
  const filePath = (identity: ApprovalRememberIdentity) => path.join(options.userDataPath, `${FILE_PREFIX}${identityDigest(identity)}.bin`);
  function read(identity: ApprovalRememberIdentity): Grant | null {
    const target = filePath(identity);
    let fd: number | null = null;
    try {
      if (!protectedStorageAvailable()) return null;
      const before = lstatSync(target);
      if (!before.isFile() || before.isSymbolicLink() || before.size < 1 || before.size > MAX_BYTES) return null;
      fd = openSync(target, "r");
      const opened = fstatSync(fd);
      if (!opened.isFile() || opened.dev !== before.dev || opened.ino !== before.ino) return null;
      const bytes = Buffer.alloc(MAX_BYTES + 1);
      const count = readSync(fd, bytes, 0, bytes.length, 0);
      if (count < 1 || count > MAX_BYTES || opened.size !== before.size) return null;
      const clear = options.safeStorage.decryptString(bytes.subarray(0, count));
      const item: unknown = JSON.parse(clear);
      if (!item || typeof item !== "object" || Array.isArray(item)) return null;
      const grant = item as Record<string, unknown>;
      const expected = identityDigest(identity);
      const got = typeof grant.identity === "string" ? Buffer.from(grant.identity, "hex") : Buffer.alloc(0);
      const want = Buffer.from(expected, "hex");
      if (grant.version !== 1 || !validMode(grant.mode) || got.length !== want.length || !timingSafeEqual(got, want)) return null;
      return { version: 1, identity: expected, mode: grant.mode };
    } catch { return null; }
    finally { if (fd !== null) { try { closeSync(fd); } catch { /* best effort */ } } }
  }
  function write(identity: ApprovalRememberIdentity, mode: ApprovalRememberMode): { ok: boolean; message?: string } {
    if (!validMode(mode)) return { ok: false, message: "仅支持持久化 auto/full 授权" };
    if (!protectedStorageAvailable()) return { ok: false, message: "Windows OS 安全存储不可用，未保存设备授权" };
    const target = filePath(identity);
    const tempPath = `${target}.${process.pid}.${randomBytes(6).toString("hex")}.tmp`;
    try {
      mkdirSync(options.userDataPath, { recursive: true });
      const bytes = options.safeStorage.encryptString(JSON.stringify({ version: 1, identity: identityDigest(identity), mode } satisfies Grant));
      if (!Buffer.isBuffer(bytes) || bytes.length < 1 || bytes.length > MAX_BYTES) throw new Error("encrypted record invalid");
      writeFileSync(tempPath, bytes, { flag: "wx", mode: 0o600 });
      renameSync(tempPath, target);
      return { ok: true };
    } catch {
      try { rmSync(tempPath, { force: true }); } catch { /* best effort */ }
      return { ok: false, message: "设备授权安全存储写入失败" };
    }
  }
  function clear(identity: ApprovalRememberIdentity): { ok: boolean; message?: string } {
    try { rmSync(filePath(identity), { force: true }); return { ok: true }; }
    catch { return { ok: false, message: "设备授权安全存储撤销失败" }; }
  }
  return { read, write, clear, protectedStorageAvailable, filePath };
}
