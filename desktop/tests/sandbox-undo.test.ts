import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { safeFile } from '../electron/sandbox-working-snapshot.ts';
import { rememberSnapshot } from '../electron/sandbox-undo.ts';

test('undo checks every path before restoring new, deleted and modified files', t => {
  const root = mkdtempSync(path.join(tmpdir(), 'space-undo-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(path.join(root, 'docs'));
  const a = path.join(root, 'docs/a'), b = path.join(root, 'docs/b'), c = path.join(root, 'docs/c');
  writeFileSync(a, 'new'); writeFileSync(c, 'later');
  const undo = rememberSnapshot(root, 'head', [
    {file: 'docs/a', after: Buffer.from('new')}, {file:'docs/b', before: Buffer.from('deleted')},
    {file:'docs/c', before: Buffer.from('original'), after: Buffer.from('edited')},
  ], safeFile);
  assert.throws(() => undo.restore(), /已变化/);
  assert.equal(readFileSync(a,'utf8'), 'new'); assert.equal(existsSync(b), false);
  writeFileSync(c, 'edited'); undo.restore();
  assert.equal(existsSync(a), false); assert.equal(readFileSync(b,'utf8'), 'deleted');
  assert.equal(readFileSync(c,'utf8'), 'original');
});
