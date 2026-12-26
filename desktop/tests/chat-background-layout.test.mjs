import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const css = readFileSync(path.join(here, "../src/shells/unified/neon-twin.css"), "utf8");
const lightAsset = path.join(here, "../src/shells/unified/assets/chat-background-breeze-day.png");
const darkAsset = path.join(here, "../src/shells/unified/assets/chat-background-breeze-night.png");

test("chat wallpaper stays clear, right-anchored, and supports an opt-in capped veil", () => {
  assert.ok(existsSync(lightAsset), "the light chat wallpaper asset is present beside unified shell styles");
  assert.ok(existsSync(darkAsset), "the dark chat wallpaper asset is present beside unified shell styles");
  assert.match(css, /html\[data-theme="light"\][\s\S]*?url\("\.\/assets\/chat-background-breeze-day\.png"\)/);
  assert.match(css, /html\[data-theme="dark"\][\s\S]*?url\("\.\/assets\/chat-background-breeze-night\.png"\)/);
  assert.match(css, /background-position:\s*right center/);
  assert.match(css, /background-size:\s*cover/);
  assert.match(css, /var\(--chat-wallpaper-veil,\s*0\)/);
  assert.match(css, /clamp\(0,\s*var\(--chat-wallpaper-veil,\s*0\),\s*0\.6\)/);
  assert.doesNotMatch(css, /background-image:[^;{}]*var\(--chat-wallpaper-veil/);
  assert.doesNotMatch(css, /linear-gradient\(90deg,\s*rgb\(246 249 255/);
});
