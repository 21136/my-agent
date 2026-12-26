import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, cpSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const sourceScript = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'sync-sandbox-worktree.ps1');
const pwsh = process.env.PWSH || 'pwsh';
function run(cwd, ...args) {
  const r = spawnSync('git', args, { cwd, encoding: 'utf8', windowsHide: true });
  assert.equal(r.status, 0, `git ${args.join(' ')} failed: ${r.stderr}`);
  return r.stdout.trim();
}
function fixture(t) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'sync-sandbox-script-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(path.join(root, 'scripts'), { recursive: true });
  mkdirSync(path.join(root, '.worktrees'), { recursive: true });
  cpSync(sourceScript, path.join(root, 'scripts', 'sync-sandbox-worktree.ps1'));
  writeFileSync(path.join(root, 'scripts/tracked.txt'), 'base\r\n');
  run(root, 'init'); run(root, 'config', 'core.autocrlf', 'false'); run(root, 'config', 'user.email', 'test@example.invalid'); run(root, 'config', 'user.name', 'Test');
  run(root, 'add', 'scripts/tracked.txt'); run(root, 'add', 'scripts/sync-sandbox-worktree.ps1'); run(root, 'commit', '-m', 'base');
  run(root, 'branch', '-M', 'stable');
  const sandbox = path.join(root, '.worktrees', 'sandbox');
  run(root, 'worktree', 'add', '-b', 'experiment/sandbox', sandbox, 'HEAD');
  return { root, sandbox };
}
function sync(root) {
  return spawnSync(pwsh, ['-NoProfile', '-File', path.join(root, 'scripts', 'sync-sandbox-worktree.ps1')], { cwd: root, encoding: 'utf8', windowsHide: true });
}

test('same HEAD validates exact worktree and explicitly excludes stable uncommitted files', t => {
  const f = fixture(t);
  writeFileSync(path.join(f.root, 'scripts/tracked.txt'), 'stable working edit\n');
  writeFileSync(path.join(f.root, 'scripts/new-product.txt'), 'uncommitted product file\n');
  mkdirSync(path.join(f.root, 'media'), { recursive: true });
  writeFileSync(path.join(f.root, 'media', 'large-video.mp4'), 'media');
  const r = sync(f.root);
  assert.equal(r.status, 2, r.stderr);
  assert.match(r.stdout, /NOT included/i);
  assert.doesNotMatch(r.stdout, /large-video/);
  assert.match(r.stdout, /tracked\.txt/);
  assert.match(r.stdout, /new-product\.txt/);
  assert.equal(readFileSync(path.join(f.sandbox, 'scripts/tracked.txt'), 'utf8'), 'base\r\n');
  assert.equal(run(f.sandbox, 'rev-parse', 'HEAD'), run(f.root, 'rev-parse', 'HEAD'));
});

test('normal stable fast-forward remains supported and sandbox-only files survive', t => {
  const f = fixture(t);
  writeFileSync(path.join(f.sandbox, 'sandbox-only.txt'), 'keep me\r\n');

  writeFileSync(path.join(f.root, 'scripts/tracked.txt'), 'stable update\r\n');
  run(f.root, 'commit', '-am', 'stable update');
  const r = sync(f.root);
  assert.equal(r.status, 0, `${r.stdout}\n${r.stderr}`);
  assert.equal(readFileSync(path.join(f.sandbox, 'scripts/tracked.txt'), 'utf8'), 'stable update\r\n');
  assert.equal(readFileSync(path.join(f.sandbox, 'sandbox-only.txt'), 'utf8'), 'keep me\r\n');
  const ancestry = spawnSync('git', ['merge-base', '--is-ancestor', 'stable', 'HEAD'], { cwd: f.sandbox, encoding: 'utf8' });
  assert.equal(ancestry.status, 0, 'stable HEAD must be an ancestor of the synced sandbox HEAD');
});

test('branch mismatch is rejected before merge', t => {
  const f = fixture(t);
  run(f.sandbox, 'branch', '-m', 'wrong-branch');
  const r = sync(f.root);
  assert.notEqual(r.status, 0);
  assert.match(r.stdout, /branch mismatch/i);
});

test('conflicting stable and sandbox edits stop without preferring stable', t => {
  const f = fixture(t);
  writeFileSync(path.join(f.sandbox, 'scripts/tracked.txt'), 'sandbox value\n');
  run(f.sandbox, 'commit', '-am', 'sandbox edit');
  writeFileSync(path.join(f.root, 'scripts/tracked.txt'), 'stable value\n');
  run(f.root, 'commit', '-am', 'stable edit');
  const r = sync(f.root);
  assert.notEqual(r.status, 0);
  assert.match(r.stdout, /cannot fast-forward/i);
  assert.equal(readFileSync(path.join(f.sandbox, 'scripts/tracked.txt'), 'utf8'), 'sandbox value\n');
  assert.notEqual(run(f.sandbox, 'rev-parse', 'HEAD'), run(f.root, 'rev-parse', 'HEAD'));
  assert.equal(run(f.sandbox, 'status', '--porcelain'), '');
});
