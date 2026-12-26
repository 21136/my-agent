import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';

type Change = { file: string; before?: Buffer; after?: Buffer; beforeMode?: number };
type Locator = (root: string, file: string) => string;

/** Main-process only. Never accept paths or backup bytes from a renderer. */
export function rememberSnapshot(root: string, head: string, changes: readonly Change[], locate: Locator) {
  function verify(item: Change, expected: Buffer | undefined) {
    const target = locate(root, item.file);
    if (expected === undefined ? existsSync(target) : !existsSync(target) || !readFileSync(target).equals(expected)) {
      throw new Error(`文件已变化，拒绝覆盖：${item.file}`);
    }
    return target;
  }
  function replace(item: Change, from: Buffer | undefined, to: Buffer | undefined) {
    const target = verify(item, from);
    if (to === undefined) { unlinkSync(target); return; }
    const temp = target + '.restore-' + randomUUID();
    writeFileSync(temp, to, { flag: 'wx', mode: item.beforeMode });
    try {
      verify(item, from);
      renameSync(temp, target);
    } finally { if (existsSync(temp)) unlinkSync(temp); }
  }
  return {
    root, head, files: changes.map(item => item.file),
    restore() {
      for (const item of changes) verify(item, item.after);
      const restored: Change[] = [];
      try {
        for (const item of changes) {
          replace(item, item.after, item.before);
          restored.push(item);
        }
      } catch (error) {
        const failed: string[] = [];
        for (const item of restored.reverse()) {
          try { replace(item, item.before, item.after); } catch { failed.push(item.file); }
        }
        if (failed.length) throw new Error('撤销未完成，需手动核对：' + failed.join('、'));
        throw error;
      }
    },
  };
}
