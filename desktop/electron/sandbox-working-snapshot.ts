import { closeSync, existsSync, lstatSync, mkdirSync, openSync, readFileSync, realpathSync, renameSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";

const PRODUCT_PREFIXES = ["agent-core/", "desktop/", "docs/", "protocol/", "scripts/", "evolve/tools/", "evolve/skills/", "evolve/tool-catalog/"];
const PRODUCT_FILES = new Set(["AGENTS.md", "README.md", ".gitignore", "start-desktop.bat", "init-sandbox.bat", "check-stable-before-sandbox-merge.bat", "sync-sandbox-worktree.bat"]);
const DENIED_PART = /^(?:\.git|\.venv|venv|node_modules|data|artifacts|dist|dist-electron|__pycache__)$/i;
const DENIED_FILE = /^\.env(?:\.|$)|\.(?:pem|key|p12|pfx)$/i;
function isProductFile(file: string): boolean {
  const parts = file.split("/");
  return !!file && !file.startsWith("/") && !parts.includes("..")
    && !parts.some((part) => DENIED_PART.test(part) || DENIED_FILE.test(part))
    && (PRODUCT_FILES.has(file) || PRODUCT_PREFIXES.some((prefix) => file.startsWith(prefix)));
}
function git(cwd: string, args: string[], input?: Buffer): Buffer {
  const env: NodeJS.ProcessEnv = { ...process.env, GIT_TERMINAL_PROMPT: "0" };
  for (const key of Object.keys(env)) if (/^GIT_(?:DIR|WORK_TREE|INDEX_FILE|COMMON_DIR|OBJECT_DIRECTORY|ALTERNATE_OBJECT_DIRECTORIES|PREFIX|CONFIG|CONFIG_.*|NAMESPACE)$/i.test(key)) delete env[key];
  const result = spawnSync("git", ["--literal-pathspecs", ...args], { cwd, input, encoding: null, windowsHide: true, env, maxBuffer: 64 * 1024 * 1024 });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error((result.stderr || result.stdout || Buffer.from("Git operation failed")).toString("utf8").trim());
  return result.stdout ?? Buffer.alloc(0);
}
function gitText(cwd: string, args: string[]): string { return git(cwd, args).toString("utf8").trim(); }
function isHarnessArtifactPath(file: string): boolean {
  const normalized = file.replaceAll("\\", "/");
  return /(?:^|\/)__?artifacts[\w.-]*(?:\/|$)/i.test(normalized)
    || /(?:^|\/)desktop\/_artifacts[\w.-]*(?:\/|$)/i.test(normalized)
    || /(?:^|\/)desktop\/@AutomationLog\.txt$/i.test(normalized)
    || /(?:^|\/)desktop\/tests\/.*\.(?:png|webm|mp4)$/i.test(normalized)
    || /gui-harness|_run8[12]/i.test(normalized);
}
function dirtyProductFiles(root: string): string[] {
  const raw = git(root, ["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"]);
  const fields = raw.toString("utf8").split("\0");
  const files = new Set<string>();
  for (let i = 0; i < fields.length; i++) {
    const record = fields[i];
    if (!record) continue;
    const file = record.slice(3).replaceAll("\\", "/");
    if (isProductFile(file) && !isHarnessArtifactPath(file)) files.add(file);
  }
  return [...files].sort();
}
export function safeFile(root: string, file: string): string {
  if (!isProductFile(file)) throw new Error("发布路径不在安全白名单内：" + file);
  const full = path.resolve(root, ...file.split("/"));
  const relative = path.relative(root, full);
  if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) throw new Error("发布路径越界：" + file);
  let parent = root;
  for (const component of file.split("/").slice(0, -1)) {
    parent = path.join(parent, component);
    const info = lstatSync(parent, { throwIfNoEntry: false });
    if (info && (!info.isDirectory() || info.isSymbolicLink())) throw new Error("发布路径父级不是普通目录：" + file);
  }
  const info = lstatSync(full, { throwIfNoEntry: false });
  if (info && (!info.isFile() || info.isSymbolicLink() || info.nlink > 1)) throw new Error("发布路径不是独立普通文件：" + file);
  return full;
}
function fileBytes(root: string, file: string): Buffer | undefined {
  const full = safeFile(root, file);
  return existsSync(full) ? readFileSync(full) : undefined;
}
export function hash(value: Buffer | undefined): string { return value === undefined ? "<missing>" : createHash("sha256").update(value).digest("hex"); }
function mergeFile(gitCommon: string, file: string, base: Buffer | undefined, ours: Buffer | undefined, theirs: Buffer | undefined): Buffer | undefined {
  if (base?.equals(theirs ?? Buffer.alloc(0)) && base !== undefined && theirs !== undefined) return ours;
  if (base === undefined && theirs === undefined) return ours;
  if (ours === undefined) {
    if (base === undefined) return theirs;
    if (theirs === undefined) return undefined;
    throw new Error("实验区文件已删除，与稳定区修改冲突：" + file);
  }
  if (theirs === undefined) {
    if (base === undefined) {
      if (ours.length === 0) return undefined;
      throw new Error("实验区未提交文件与稳定区删除/路径冲突：" + file);
    }
    if (ours.equals(base)) return undefined;
    throw new Error("稳定区删除与实验区修改冲突：" + file);
  }
  if (base === undefined) {
    if (ours.equals(theirs)) return ours;
    throw new Error("双方分别新增了同一路径：" + file);
  }
  if (ours.equals(base)) return theirs;
  if (theirs.equals(base) || ours.equals(theirs)) return ours;
  if ([base, ours, theirs].some((bytes) => bytes.includes(0))) throw new Error("二进制文件存在三方冲突：" + file);
  const tempDir = path.join(gitCommon, "my-agent-sandbox-snapshot-" + randomUUID());
  mkdirSync(tempDir, { recursive: true });
  const basePath = path.join(tempDir, "base"), oursPath = path.join(tempDir, "sandbox"), theirsPath = path.join(tempDir, "stable");
  try {
    writeFileSync(basePath, base, { flag: "wx" }); writeFileSync(oursPath, ours, { flag: "wx" }); writeFileSync(theirsPath, theirs, { flag: "wx" });
    const result = spawnSync("git", ["merge-file", "-p", oursPath, basePath, theirsPath], { encoding: null, windowsHide: true, maxBuffer: 64 * 1024 * 1024 });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error("同一文件存在三方冲突：" + file);
    return result.stdout ?? Buffer.alloc(0);
  } finally {
    for (const item of [basePath, oursPath, theirsPath]) if (existsSync(item)) unlinkSync(item);
    // Exact, unique directory created below the verified Git common directory.
    try { rmdirSync(tempDir); } catch { /* harmless empty private temp directory cleanup */ }
  }
}
function headFile(root: string, file: string): Buffer | undefined {
  const tree = git(root, ["ls-tree", "-z", "HEAD", "--", file]).toString("utf8");
  const record = tree.split("\0").find(Boolean);
  if (!record) return undefined;
  const tab = record.indexOf("\t");
  const header = record.slice(0, tab).split(" ");
  if (header.length !== 3 || header[1] !== "blob" || !/^(?:100644|100755)$/.test(header[0])) throw new Error("稳定 HEAD 中发布路径不是普通文件：" + file);
  return git(root, ["cat-file", "blob", header[2]]);
}

export type StableSnapshotSyncResult = { ok: boolean; synced: boolean; files: string[]; message: string; blockers?: string[] };
export type StableSnapshotChange = { file: string; before: Buffer | undefined; after: Buffer | undefined; beforeMode?: number };
export type StableSnapshotSyncOptions = {
  expectedSnapshotId?: string;
  revalidateSnapshot?: () => Promise<string>;
  beforeWrite?: (file: string, index: number) => void;
  onApplied?: (changed: StableSnapshotChange[]) => void;
};

/**
 * Apply only the stable working-tree product snapshot to the sandbox working
 * tree. No branch, commit, stable file, or sandbox index is modified. All files
 * are three-way preflighted before the first sandbox write; a conflict leaves
 * every sandbox path unchanged. Existing sandbox work is merged, never replaced.
 */
export async function syncStableWorkingSnapshot(stableRootArg: string, sandboxRootArg: string,
    options: StableSnapshotSyncOptions = {}): Promise<StableSnapshotSyncResult> {
  const stableRoot = path.resolve(stableRootArg), sandboxRoot = path.resolve(sandboxRootArg);
  const files: string[] = [];
  let lockFd: number | undefined;
  let lockPath = "";
  const planned: Array<{ file: string; before?: Buffer; after?: Buffer; beforeMode?: number; afterMode?: number; stableBefore?: Buffer }> = [];
  const applied: typeof planned = [];
  const createdDirectories: string[] = [];
  try {
    if (realpathSync(stableRoot) === realpathSync(sandboxRoot)) throw new Error("稳定区和实验区不能是同一目录。");
    if (realpathSync(gitText(stableRoot, ["rev-parse", "--show-toplevel"])) !== realpathSync(stableRoot)
      || realpathSync(gitText(sandboxRoot, ["rev-parse", "--show-toplevel"])) !== realpathSync(sandboxRoot)) throw new Error("工作区根目录校验失败。");
    const stableCommon = realpathSync(gitText(stableRoot, ["rev-parse", "--path-format=absolute", "--git-common-dir"]));
    const sandboxCommon = realpathSync(gitText(sandboxRoot, ["rev-parse", "--path-format=absolute", "--git-common-dir"]));
    if (stableCommon !== sandboxCommon) throw new Error("稳定区与实验区不属于同一 Git worktree 仓库。");
    const stableBranch = gitText(stableRoot, ["symbolic-ref", "--short", "HEAD"]);
    if (stableBranch === "experiment/sandbox" || gitText(sandboxRoot, ["symbolic-ref", "--short", "HEAD"]) !== "experiment/sandbox") throw new Error("分支身份不符，拒绝同步工作树快照。");
    const stableHead = gitText(stableRoot, ["rev-parse", "HEAD"]);
    const sandboxHead = gitText(sandboxRoot, ["rev-parse", "HEAD"]);
    for (const root of [stableRoot, sandboxRoot]) {
      for (const name of ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG"]) {
        const marker = gitText(root, ["rev-parse", "--git-path", name]);
        if (existsSync(path.resolve(root, marker))) throw new Error("工作区有未完成 Git 操作：" + name);
      }
    }
    lockPath = path.join(stableCommon, "my-agent-stable-working-snapshot.lock");
    lockFd = openSync(lockPath, "wx");
    writeFileSync(lockFd, JSON.stringify({ pid: process.pid, at: new Date().toISOString() }));

    const productFiles = dirtyProductFiles(stableRoot);
    for (const file of productFiles) {
      const stableFull = safeFile(stableRoot, file);
      const sandboxFull = safeFile(sandboxRoot, file);
      const base = headFile(stableRoot, file);
      const ours = existsSync(sandboxFull) ? readFileSync(sandboxFull) : undefined;
      const theirs = existsSync(stableFull) ? readFileSync(stableFull) : undefined;
      if (hash(base) === hash(theirs)) continue;
      const result = mergeFile(stableCommon, file, base, ours, theirs);
      if (hash(result) === hash(ours)) continue;
      const info = lstatSync(sandboxFull, { throwIfNoEntry: false });
      const stableInfo = lstatSync(stableFull, { throwIfNoEntry: false });
      planned.push({ file, before: ours, after: result, beforeMode: info?.mode,
        afterMode: info?.mode ?? stableInfo?.mode, stableBefore: theirs });
      files.push(file);
    }

    // Bind user consent to getStatus' exact snapshot, then revalidate once more
    // after merge planning and immediately before the first worktree write.
    if (options.expectedSnapshotId !== undefined) {
      if (!options.revalidateSnapshot) throw new Error("缺少快照确认复核，拒绝写入。");
      const freshSnapshotId = await options.revalidateSnapshot();
      if (freshSnapshotId !== options.expectedSnapshotId) throw new Error("确认后文件或索引已变化，请重新检查并确认同步。");
    }
    if (gitText(stableRoot, ["rev-parse", "HEAD"]) !== stableHead || gitText(sandboxRoot, ["rev-parse", "HEAD"]) !== sandboxHead) throw new Error("预检期间分支 HEAD 变化，未写入实验区。");
    const stableNow = dirtyProductFiles(stableRoot);
    if (stableNow.join("\0") !== productFiles.join("\0")) throw new Error("预检期间稳定区文件集合变化，未写入实验区。");
    for (let i = 0; i < planned.length; i++) {
      const item = planned[i];
      const stableFull = safeFile(stableRoot, item.file);
      const sandboxFull = safeFile(sandboxRoot, item.file);
      const currentStable = existsSync(stableFull) ? readFileSync(stableFull) : undefined;
      const currentSandbox = existsSync(sandboxFull) ? readFileSync(sandboxFull) : undefined;
      if (hash(currentStable) !== hash(item.stableBefore) || hash(currentSandbox) !== hash(item.before)) throw new Error("写入前文件发生并行变化：" + item.file);
      options.beforeWrite?.(item.file, i);
      if (item.after === undefined) {
        if (existsSync(sandboxFull)) unlinkSync(sandboxFull);
        applied.push(item);
      } else {
        const missingParents: string[] = [];
        let parent = path.dirname(sandboxFull);
        while (!existsSync(parent) && path.dirname(parent) !== parent) { missingParents.push(parent); parent = path.dirname(parent); }
        mkdirSync(path.dirname(sandboxFull), { recursive: true });
        createdDirectories.push(...missingParents.reverse());
        const temp = sandboxFull + ".snapshot-" + randomUUID();
        try {
          writeFileSync(temp, item.after, { flag: "wx", mode: item.afterMode });
          renameSync(temp, sandboxFull);
          applied.push(item);
        } finally { if (existsSync(temp)) unlinkSync(temp); }
      }
    }
    const changed: StableSnapshotChange[] = applied.map((item) => ({
      file: item.file, before: item.before, after: item.after, beforeMode: item.beforeMode,
    }));
    options.onApplied?.(changed);
    return { ok: true, synced: true, files, message: files.length ? `已将 ${files.length} 个稳定区未提交产品文件三方同步到实验工作树；稳定分支、提交和实验索引未改动。` : "没有需要同步的稳定区未提交产品文件。" };
  } catch (error) {
    const rollbackErrors: string[] = [];
    for (const item of [...applied].reverse()) {
      const sandboxFull = path.resolve(sandboxRoot, ...item.file.split("/"));
      const current = existsSync(sandboxFull) ? readFileSync(sandboxFull) : undefined;
      if (hash(current) !== hash(item.after)) continue;
      try {
        if (item.before === undefined) { if (existsSync(sandboxFull)) unlinkSync(sandboxFull); }
        else {
          const temp = sandboxFull + ".rollback-" + randomUUID();
          try { writeFileSync(temp, item.before, { flag: "wx", mode: item.beforeMode }); renameSync(temp, sandboxFull); }
          finally { if (existsSync(temp)) unlinkSync(temp); }
        }
      } catch (rollbackError) { rollbackErrors.push(item.file + ": " + (rollbackError instanceof Error ? rollbackError.message : String(rollbackError))); }
    }
    for (const directory of [...createdDirectories].reverse()) {
      try { rmdirSync(directory); } catch { /* Keep a non-empty or concurrently used directory. */ }
    }
    const message = error instanceof Error ? error.message : String(error);
    return { ok: false, synced: false, files: [], message: "稳定工作树快照同步未完成，未覆盖冲突内容。", blockers: [message, ...rollbackErrors] };
  } finally {
    if (lockFd !== undefined) { closeSync(lockFd); unlinkSync(lockPath); }
  }
}
