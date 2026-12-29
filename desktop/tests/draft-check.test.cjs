const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const repo = path.resolve(__dirname, '../..');
const script = path.join(repo, 'desktop/scripts/draft-check.cjs');
const draft = repo;
function run(draftDir, output, files) {
  const result = spawnSync(process.execPath, [script, draftDir, output, JSON.stringify(files)], { cwd: repo, encoding: 'utf8', timeout: 180_000, maxBuffer: 4 * 1024 * 1024 });
  const line = result.stdout.trim().split(/\r?\n/).at(-1);
  assert.ok(line, `missing JSON result; stderr=${result.stderr}`);
  return { result, payload: JSON.parse(line) };
}

test('draft-check validates the complete renderer and captures clicked day/night UI', { timeout: 200_000 }, t => {

  const output = fs.mkdtempSync(path.join(os.tmpdir(), 'draft-check-test-'));
  try {
    fs.rmdirSync(output); // CLI contract requires a nonexistent or empty output directory.
    const { result, payload } = run(draft, output, ['desktop/src/shells/unified/index.ts']);
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(payload.ok, true, payload.summary);
    assert.match(payload.summary, /TypeScript全src通过/);
    for (const name of ['day.png', 'night.png']) assert.ok(fs.statSync(path.join(output, name)).size > 10_000, `${name} should be a real preview image`);
  } finally { fs.rmSync(output, { recursive: true, force: true }); }
});

test('draft-check rejects traversal without running a draft script', () => {
  const output = path.join(os.tmpdir(), `draft-check-reject-${process.pid}-${Date.now()}`);
  const { result, payload } = run(draft, output, ['desktop/src/../../desktop/electron/main.ts']);
  assert.notEqual(result.status, 0);
  assert.equal(payload.ok, false);
  assert.match(payload.summary, /不安全的相对路径/);
  assert.equal(fs.existsSync(output), true); // Output directory creation is the only permitted setup side effect.
  fs.rmdirSync(output);
});

test('draft-check overlays newly added TypeScript files in compiler and esbuild resolution', { timeout: 200_000 }, t => {

  const draftCopy = fs.mkdtempSync(path.join(os.tmpdir(), 'draft-source-'));
  const sourceDir = path.join(draftCopy, 'desktop/src/shells/unified');
  fs.mkdirSync(sourceDir, { recursive: true });
  const index = fs.readFileSync(path.join(draft, 'desktop/src/shells/unified/index.ts'), 'utf8');
  fs.writeFileSync(path.join(sourceDir, 'index.ts'), `${index}\nimport './draft-check-added-module';\n`);
  fs.writeFileSync(path.join(sourceDir, 'draft-check-added-module.ts'), 'export const draftCheckAddedModule: string = "resolved";\n');
  const output = path.join(os.tmpdir(), `draft-check-added-${process.pid}-${Date.now()}`);
  try {
    const { result, payload } = run(draftCopy, output, ['desktop/src/shells/unified/index.ts', 'desktop/src/shells/unified/draft-check-added-module.ts']);
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(payload.ok, true, payload.summary);
    assert.ok(fs.statSync(path.join(output, 'day.png')).size > 10_000);
  } finally {
    fs.rmSync(draftCopy, { recursive: true, force: true });
    fs.rmSync(output, { recursive: true, force: true });
  }
});
