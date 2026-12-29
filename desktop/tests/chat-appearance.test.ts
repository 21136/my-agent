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
  assert.match(html, /data-chat-dynamic-wallpaper(?![^>]* checked)/);
  assert.match(html, /昼夜 1080p 动态壁纸/);
  assert.match(html, /细节更清晰的静态原画/);
});

test("chat appearance clamps persisted values and writes the three CSS variables", () => {
  stored.set("chat_appearance_v1", JSON.stringify({ wallpaperVeil: 9, bubbleOpacity: 0.2, localBlur: false }));
  assert.deepEqual(appearance.readChatAppearance(), { wallpaperVeil: 0.6, bubbleOpacity: 0.8, localBlur: false, starFx: "medium", dynamicWallpaper: false });
  const target = shell();
  const result = appearance.writeChatAppearance(target, { wallpaperVeil: -1, bubbleOpacity: 2, localBlur: true });
  assert.deepEqual(result, { wallpaperVeil: 0, bubbleOpacity: 1, localBlur: true, starFx: "medium", dynamicWallpaper: false });
  assert.deepEqual([...target.style.values], [["--chat-wallpaper-veil", "0"], ["--chat-bubble-opacity", "1"], ["--chat-bubble-blur", "10px"]]);
  assert.deepEqual(JSON.parse(stored.get("chat_appearance_v1")!), { ...result, wallpaperOptInVersion: 1 });
});


test("star-fantasy effect has four persisted levels, defaults to medium, and syncs document dataset on init and change", () => {
  const priorDocument = Object.getOwnPropertyDescriptor(globalThis, "document");
  const priorSelect = Object.getOwnPropertyDescriptor(globalThis, "HTMLSelectElement");
  const priorInput = Object.getOwnPropertyDescriptor(globalThis, "HTMLInputElement");
  const root = { dataset: {} as Record<string, string> };
  Object.defineProperty(globalThis, "document", { configurable: true, value: { documentElement: root } });
  class FakeInput {
    checked = false;
    matches(selector: string) { return selector === "[data-chat-dynamic-wallpaper]"; }
  }
  class FakeSelect {
    value = "";
    matches(selector: string) { return selector === "[data-chat-star-fx]"; }
  }
  Object.defineProperty(globalThis, "HTMLInputElement", { configurable: true, value: FakeInput });
  Object.defineProperty(globalThis, "HTMLSelectElement", { configurable: true, value: FakeSelect });
  try {
    assert.equal(appearance.readChatAppearance().starFx, "medium");
    const markup = appearance.renderChatAppearanceControls();
    for (const [value, label] of [["off", "简约（关闭特效）"], ["low", "灵动"], ["medium", "华丽"], ["high", "沉浸"]]) {
      assert.match(markup, new RegExp(`<option value="${value}"[^>]*>${label}</option>`));
    }
    const listeners = new Map<string, (event: Event) => void>();
    const select = new FakeSelect();
    const settings = {
      addEventListener: (type: string, fn: (event: Event) => void) => listeners.set(type, fn),
      removeEventListener: () => {},
      querySelectorAll: (selector: string) => selector === "[data-chat-star-fx]" ? [select] : selector === "[data-chat-dynamic-wallpaper]" ? [dynamicWallpaper] : [],
    } as unknown as HTMLElement;
    const dynamicWallpaper = new FakeInput();
    const rootEl = shell();
    const dispose = appearance.bindChatAppearance(rootEl, settings);
    assert.equal(select.value, "medium");
    assert.equal(root.dataset.starFx, "medium");
    assert.equal(root.dataset.lakeVideo, "off");
    assert.equal(dynamicWallpaper.checked, false);
    dynamicWallpaper.checked = false;
    listeners.get("change")!({ target: dynamicWallpaper } as unknown as Event);
    assert.equal(root.dataset.lakeVideo, "off");
    assert.equal(JSON.parse(stored.get("chat_appearance_v1")!).dynamicWallpaper, false);
    dynamicWallpaper.checked = true;
    listeners.get("change")!({ target: dynamicWallpaper } as unknown as Event);
    assert.equal(root.dataset.lakeVideo, "on");
    assert.equal(appearance.readChatAppearance().dynamicWallpaper, true);
    assert.equal(JSON.parse(stored.get("chat_appearance_v1")!).wallpaperOptInVersion, 1);
    select.value = "high";
    listeners.get("change")!({ target: select } as unknown as Event);
    assert.equal(root.dataset.starFx, "high");
    assert.equal(JSON.parse(stored.get("chat_appearance_v1")!).starFx, "high");
    select.value = "off";
    listeners.get("change")!({ target: select } as unknown as Event);
    assert.equal(root.dataset.starFx, "off");
    assert.equal(JSON.parse(stored.get("chat_appearance_v1")!).starFx, "off");
    dispose();
  } finally {
    if (priorDocument) Object.defineProperty(globalThis, "document", priorDocument);
    else Reflect.deleteProperty(globalThis, "document");
    if (priorSelect) Object.defineProperty(globalThis, "HTMLSelectElement", priorSelect);
    else Reflect.deleteProperty(globalThis, "HTMLSelectElement");
    if (priorInput) Object.defineProperty(globalThis, "HTMLInputElement", priorInput);
    else Reflect.deleteProperty(globalThis, "HTMLInputElement");
  }
});

test("star-fantasy effect normalizes unknown persisted values to medium", () => {
  assert.equal(appearance.normalizeChatAppearance({ starFx: "extreme" }).starFx, "medium");
  stored.set("chat_appearance_v1", JSON.stringify({ starFx: "off" }));
  assert.equal(appearance.readChatAppearance().starFx, "off");
});


test("dynamic wallpaper defaults off and requires explicit opt-in for legacy saved settings", () => {
  assert.equal(appearance.normalizeChatAppearance({ starFx: "low", dynamicWallpaper: false }).dynamicWallpaper, false);
  assert.equal(appearance.normalizeChatAppearance({ starFx: "off" }).dynamicWallpaper, false);
  stored.set("chat_appearance_v1", JSON.stringify({ starFx: "low", dynamicWallpaper: true }));
  assert.equal(appearance.readChatAppearance().dynamicWallpaper, false);
  stored.set("chat_appearance_v1", JSON.stringify({ starFx: "low", dynamicWallpaper: true, wallpaperOptInVersion: 1 }));
  assert.equal(appearance.readChatAppearance().dynamicWallpaper, true);
});
