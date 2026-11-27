import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const splashModule = readFileSync(new URL("../electron/opening-splash.ts", import.meta.url), "utf8");
const mainSource = readFileSync(new URL("../electron/main.ts", import.meta.url), "utf8");
const splashHtml = readFileSync(new URL("../public/splash.html", import.meta.url), "utf8");

test("opening splash asset and page reference opening-splash.mp4", () => {
  assert.ok(
    existsSync(new URL("../public/opening-splash.mp4", import.meta.url)),
    "忆梦 opening video must live under desktop/public",
  );
  assert.match(splashHtml, /opening-splash\.mp4/);
  assert.match(splashModule, /OPENING_SPLASH_VIDEO_BASENAME = "opening-splash\.mp4"/);
});

test("electron main overlaps startup, waits for playback and backend before revealing workbench", () => {
  assert.match(mainSource, /playOpeningSplash\(\)/);
  assert.match(mainSource, /prepareColdStartWorkbench/);
  assert.match(mainSource, /revealColdStartWorkbench/);
  assert.match(mainSource, /await dismissOpeningSplash\(\)/);
  assert.match(mainSource, /Promise\.all\(\[runSidecarStartup\(\), prepareColdStartWorkbench\(\)\]\)/);
  const startupAndPlayback = mainSource.indexOf("await Promise.all([runSidecarStartup(), prepareColdStartWorkbench()]);");
  const splashSettled = mainSource.indexOf("await splashWork;", startupAndPlayback);
  const workbenchRevealed = mainSource.indexOf("await revealColdStartWorkbench();", splashSettled);
  assert.ok(startupAndPlayback >= 0 && splashSettled > startupAndPlayback && workbenchRevealed > splashSettled);
  assert.doesNotMatch(mainSource, /Promise\.all\(\[runSidecarStartup\(\), revealColdStartWorkbench\(\)\]\)/);
  assert.doesNotMatch(mainSource, /await runSidecarStartup\(\);\s*\n\s*await openWorkbenchWindow\(\)/);
});

test("splash playback has a bounded fail-open wait and preserves the longer lifecycle guard", () => {
  assert.match(splashModule, /SPLASH_PLAYBACK_TIMEOUT_MS = 19_000/);
  assert.match(splashModule, /SPLASH_LIFECYCLE_MAX_MS = 120_000/);
  assert.match(splashModule, /win\.webContents\.on\("render-process-gone"/);
  assert.match(splashModule, /win\.once\("closed"/);
  assert.match(splashModule, /video\.addEventListener\("error"/);
  assert.match(splashModule, /video\.addEventListener\("ended"/);
  assert.match(splashModule, /video\.play\(\)\.then/);
  assert.match(splashModule, /video\.play\(\)\.then\(armStallTimer\)\.catch/);
  assert.match(splashModule, /setTimeout\(\(\) => finish\("stalled"\), 5_000\)/);
});

test("cold-start workbench BrowserWindow stays hidden until playback and sidecar are ready", () => {
  assert.match(mainSource, /show:\s*false/);
});

test("opening splash holds its last frame after playback until main dismisses it", () => {
  assert.match(splashModule, /video\.pause\(\)/);
  assert.match(splashModule, /then\(settlePlayback, finish\)/);
  assert.doesNotMatch(splashModule, /addEventListener\("ended",\s*finish/);
});

test("opening splash and workbench share default BrowserWindow size and video is never cropped", () => {
  assert.match(splashModule, /workbenchDefaultWindowSize\(screen\.getPrimaryDisplay\(\)\.workAreaSize\)/);
  assert.match(mainSource, /workbenchDefaultWindowSize\(screen\.getPrimaryDisplay\(\)\.workAreaSize\)/);
  assert.doesNotMatch(splashModule, /SPLASH_WIDTH\s*=\s*1280/);
  assert.doesNotMatch(mainSource, /width:\s*960,\s*\n\s*height:\s*720,/);
  assert.match(splashHtml, /object-fit:\s*contain/);
  assert.doesNotMatch(splashHtml, /object-fit:\s*cover/);
  assert.match(splashHtml, /<video id="splash-video" src="\.\/opening-splash\.mp4" muted playsinline>/);
  assert.doesNotMatch(splashHtml, /\bautoplay\b/);
});

test("splash respects evolution test and explicit user opt-outs", () => {
  assert.match(splashModule, /if \(evolutionTestHost\) return false/);
  assert.match(splashModule, /MY_AGENT_SKIP_OPENING_SPLASH/);
});
