import assert from "node:assert/strict";
import test from "node:test";
import { waitForLockRelease } from "../electron/sidecar-lock-retry.ts";

test("returns true only after the owning process is observed exited", async () => {
  const delays: number[] = [];
  let aliveChecks = 0;
  const result = await waitForLockRelease(42, () => {
    aliveChecks += 1;
    return aliveChecks < 3;
  }, async ms => { delays.push(ms); }, () => false);

  assert.equal(result, true);
  assert.equal(aliveChecks, 3);
  assert.deepEqual(delays, [500, 500]);
});

test("returns false after at most eight 500ms waits while owner remains alive", async () => {
  const delays: number[] = [];
  const result = await waitForLockRelease(42, () => true, async ms => { delays.push(ms); }, () => false);

  assert.equal(result, false);
  assert.equal(delays.length, 8);
  assert.deepEqual(delays, Array(8).fill(500));
});

test("cancellation returns false without waiting or claiming lock release", async () => {
  const delays: number[] = [];
  let aliveChecks = 0;
  const result = await waitForLockRelease(42, () => { aliveChecks += 1; return true; },
    async ms => { delays.push(ms); }, () => true);

  assert.equal(result, false);
  assert.equal(aliveChecks, 0);
  assert.deepEqual(delays, []);
});

test("cancellation observed during polling returns false", async () => {
  const delays: number[] = [];
  let cancelled = false;
  const result = await waitForLockRelease(42, () => true, async ms => {
    delays.push(ms);
    cancelled = true;
  }, () => cancelled);

  assert.equal(result, false);
  assert.deepEqual(delays, [500]);
});

test("invalid pids return false immediately without polling", async () => {
  for (const pid of [0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, Number.MAX_SAFE_INTEGER + 1]) {
    const delays: number[] = [];
    let aliveChecks = 0;
    const result = await waitForLockRelease(pid, () => { aliveChecks += 1; return false; },
      async ms => { delays.push(ms); }, () => false);
    assert.equal(result, false, `pid ${pid} must be rejected`);
    assert.equal(aliveChecks, 0, `pid ${pid} must not be checked`);
    assert.deepEqual(delays, [], `pid ${pid} must not wait`);
  }
});
