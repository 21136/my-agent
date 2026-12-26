import assert from "node:assert/strict";
import { test, beforeEach, afterEach } from "node:test";
import * as appearance from "../src/shells/unified/chat-appearance.ts";

const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
let stored: Map<string, string>;
function shell(): HTMLElement & { style: { values: Map<string, string> } } {
  return { style: { values: new Map<string, string>(), setProperty(name: string, value: string) { this.values.set(name, value); } } } as unknown as HTMLElement & { style: { values: Map<string, string> } };
}

beforeEach(() => {
  stored = new Map();
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
  }});
});
afterEach(() => {
  if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage);
  else Reflect.deleteProperty(globalThis, "localStorage");
});

test("chat appearance defaults to original wallpaper, 93% bubbles, and local blur", () => {
  assert.deepEqual(appearance.readChatAppearance(), appearance.CHAT_APPEARANCE_DEFAULT);
  const html = appearance.renderChatAppearanceControls();
  assert.match(html, /data-chat-wallpaper-clarity[^>]*value="0\.6"/);
  assert.match(html, /data-chat-wallpaper-value>100%/);
  assert.match(html, /data-chat-local-blur checked/);
  assert.match(html, /data-chat-bubble-opacity[^>]*value="0\.93"/);
});

test("chat appearance clamps persisted values and writes the three CSS variables", () => {
  stored.set("chat_appearance_v1", JSON.stringify({ wallpaperVeil: 9, bubbleOpacity: 0.2, localBlur: false }));
  assert.deepEqual(appearance.readChatAppearance(), { wallpaperVeil: 0.6, bubbleOpacity: 0.8, localBlur: false });
  const target = shell();
  const result = appearance.writeChatAppearance(target, { wallpaperVeil: -1, bubbleOpacity: 2, localBlur: true });
  assert.deepEqual(result, { wallpaperVeil: 0, bubbleOpacity: 1, localBlur: true });
  assert.deepEqual([...target.style.values], [["--chat-wallpaper-veil", "0"], ["--chat-bubble-opacity", "1"], ["--chat-bubble-blur", "10px"]]);
  assert.deepEqual(JSON.parse(stored.get("chat_appearance_v1")!), result);
});
