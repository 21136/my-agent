const CHAT_APPEARANCE_STORAGE_KEY = "chat_appearance_v1";

export interface ChatAppearance {
  wallpaperVeil: number;
  bubbleOpacity: number;
  localBlur: boolean;
  starFx: "off" | "low" | "medium" | "high";
  dynamicWallpaper: boolean;
}

export const CHAT_WALLPAPER_VEIL_MAX = 0.6;
export const CHAT_BUBBLE_OPACITY_MIN = 0.8;
export const CHAT_BUBBLE_OPACITY_MAX = 1;
export const CHAT_APPEARANCE_DEFAULT: Readonly<ChatAppearance> = Object.freeze({
  wallpaperVeil: 0,
  bubbleOpacity: 0.93,
  localBlur: true,
  starFx: "medium",
  dynamicWallpaper: false,
});

function finiteNumber(value: unknown, fallback: number): number {
  if (typeof value !== "number" && typeof value !== "string") return fallback;
  if (typeof value === "string" && !value.trim()) return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

export function normalizeChatAppearance(value: unknown): ChatAppearance {
  const source = value && typeof value === "object" ? value as Partial<Record<keyof ChatAppearance, unknown>> : {};
  const wallpaperVeil = Math.min(CHAT_WALLPAPER_VEIL_MAX, Math.max(0, finiteNumber(source.wallpaperVeil, CHAT_APPEARANCE_DEFAULT.wallpaperVeil)));
  const bubbleOpacity = Math.min(CHAT_BUBBLE_OPACITY_MAX, Math.max(CHAT_BUBBLE_OPACITY_MIN, finiteNumber(source.bubbleOpacity, CHAT_APPEARANCE_DEFAULT.bubbleOpacity)));
  const starFx = source.starFx === "off" || source.starFx === "low" || source.starFx === "medium" || source.starFx === "high"
    ? source.starFx : CHAT_APPEARANCE_DEFAULT.starFx;
  return { wallpaperVeil: Math.round(wallpaperVeil * 100) / 100, bubbleOpacity: Math.round(bubbleOpacity * 100) / 100, localBlur: typeof source.localBlur === "boolean" ? source.localBlur : CHAT_APPEARANCE_DEFAULT.localBlur, starFx, dynamicWallpaper: typeof source.dynamicWallpaper === "boolean" ? source.dynamicWallpaper : CHAT_APPEARANCE_DEFAULT.dynamicWallpaper };
}

export function readChatAppearance(): ChatAppearance {
  try {
    const raw = localStorage.getItem(CHAT_APPEARANCE_STORAGE_KEY);
    const saved = raw ? JSON.parse(raw) : null;
    const appearance = normalizeChatAppearance(saved);
    // Older versions saved true by default, even without an explicit choice.
    if (saved?.wallpaperOptInVersion !== 1) appearance.dynamicWallpaper = false;
    return appearance;
  } catch {
    return { ...CHAT_APPEARANCE_DEFAULT };
  }
}

export function applyChatAppearance(shellEl: HTMLElement, value: unknown): ChatAppearance {
  const appearance = normalizeChatAppearance(value);
  shellEl.style.setProperty("--chat-wallpaper-veil", String(appearance.wallpaperVeil));
  shellEl.style.setProperty("--chat-bubble-opacity", String(appearance.bubbleOpacity));
  shellEl.style.setProperty("--chat-bubble-blur", appearance.localBlur ? "10px" : "0px");
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.dataset.starFx = appearance.starFx;
    document.documentElement.dataset.lakeVideo = appearance.dynamicWallpaper ? "on" : "off";
  }
  return appearance;
}

export function writeChatAppearance(shellEl: HTMLElement, value: unknown): ChatAppearance {
  const appearance = applyChatAppearance(shellEl, value);
  try { localStorage.setItem(CHAT_APPEARANCE_STORAGE_KEY, JSON.stringify({ ...appearance, wallpaperOptInVersion: 1 })); } catch { /* Keep this session usable when storage is blocked. */ }
  return appearance;
}

export function renderChatAppearanceControls(value: unknown = readChatAppearance()): string {
  const appearance = normalizeChatAppearance(value);
  const clarity = CHAT_WALLPAPER_VEIL_MAX - appearance.wallpaperVeil;
  const clarityPercent = Math.round(clarity / CHAT_WALLPAPER_VEIL_MAX * 100);
  return `<section class="section settings-chat-appearance" aria-labelledby="settings-chat-appearance-heading">
    <div class="section-heading"><h2 id="settings-chat-appearance-heading">聊天背景与气泡</h2><span class="muted">只影响聊天阅读区域</span></div>
    <label class="settings-appearance-range"><span><strong>壁纸清晰度</strong><small>默认原图；降低清晰度会增加柔和遮罩</small></span><output data-chat-wallpaper-value>${clarityPercent}%</output></label>
    <input type="range" data-chat-wallpaper-clarity min="0" max="0.6" step="0.05" value="${clarity}" aria-label="壁纸清晰度" aria-valuetext="${clarityPercent}%" />
    <label class="settings-appearance-range"><span><strong>消息气泡不透明度</strong><small>最低 80%，让背景适度透出</small></span><output data-chat-bubble-opacity-value>${Math.round(appearance.bubbleOpacity * 100)}%</output></label>
    <input type="range" data-chat-bubble-opacity min="0.8" max="1" step="0.01" value="${appearance.bubbleOpacity}" aria-label="消息气泡不透明度" aria-valuetext="${Math.round(appearance.bubbleOpacity * 100)}%" />
    <label class="settings-appearance-toggle"><span><strong>局部毛玻璃</strong><small>仅对聊天消息气泡应用轻度模糊</small></span><input type="checkbox" data-chat-local-blur${appearance.localBlur ? " checked" : ""} /></label>
    <label class="settings-appearance-toggle"><span><strong>动态壁纸</strong><small>昼夜 1080p 动态壁纸，关闭后显示细节更清晰的静态原画。独立于工作演出档位，系统减少动效或页面隐藏时暂停。</small></span><input type="checkbox" data-chat-dynamic-wallpaper${appearance.dynamicWallpaper ? " checked" : ""} /></label>
    <label class="settings-star-fx"><span><strong>星海幻想 · 工作演出</strong><small>工作演出档位独立控制星海特效；减少动态效果时动态壁纸暂停</small></span><select data-chat-star-fx aria-label="工作演出强度"><option value="off"${appearance.starFx === "off" ? " selected" : ""}>简约（关闭特效）</option><option value="low"${appearance.starFx === "low" ? " selected" : ""}>灵动</option><option value="medium"${appearance.starFx === "medium" ? " selected" : ""}>华丽</option><option value="high"${appearance.starFx === "high" ? " selected" : ""}>沉浸</option></select></label>
  </section>`;
}

/** Initialize persisted values and delegate input/change events for replaceable settings markup. */
export function bindChatAppearance(shellEl: HTMLElement, settingsEl: HTMLElement): () => void {
  let current = applyChatAppearance(shellEl, readChatAppearance());
  const syncControls = () => {
    const clarity = CHAT_WALLPAPER_VEIL_MAX - current.wallpaperVeil;
    const clarityPercent = Math.round(clarity / CHAT_WALLPAPER_VEIL_MAX * 100);
    settingsEl.querySelectorAll<HTMLInputElement>("[data-chat-wallpaper-clarity]").forEach(input => { input.value = String(clarity); input.setAttribute("aria-valuetext", `${clarityPercent}%`); });
    settingsEl.querySelectorAll<HTMLElement>("[data-chat-wallpaper-value]").forEach(output => { output.textContent = `${clarityPercent}%`; });
    settingsEl.querySelectorAll<HTMLInputElement>("[data-chat-bubble-opacity]").forEach(input => { input.value = String(current.bubbleOpacity); input.setAttribute("aria-valuetext", `${Math.round(current.bubbleOpacity * 100)}%`); });
    settingsEl.querySelectorAll<HTMLElement>("[data-chat-bubble-opacity-value]").forEach(output => { output.textContent = `${Math.round(current.bubbleOpacity * 100)}%`; });
    settingsEl.querySelectorAll<HTMLInputElement>("[data-chat-local-blur]").forEach(input => { input.checked = current.localBlur; });
    settingsEl.querySelectorAll<HTMLInputElement>("[data-chat-dynamic-wallpaper]").forEach(input => { input.checked = current.dynamicWallpaper; });
    settingsEl.querySelectorAll<HTMLSelectElement>("[data-chat-star-fx]").forEach(select => { select.value = current.starFx; });
  };
  const onInput = (event: Event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement)) return;
    if (input.matches("[data-chat-wallpaper-clarity]")) current = writeChatAppearance(shellEl, { ...current, wallpaperVeil: CHAT_WALLPAPER_VEIL_MAX - Number(input.value) });
    else if (input.matches("[data-chat-bubble-opacity]")) current = writeChatAppearance(shellEl, { ...current, bubbleOpacity: input.value });
    else return;
    syncControls();
  };
  const onChange = (event: Event) => {
    const input = event.target;
    if (input instanceof HTMLInputElement && input.matches("[data-chat-local-blur]")) {
      current = writeChatAppearance(shellEl, { ...current, localBlur: input.checked });
      syncControls();
      return;
    }
    if (input instanceof HTMLInputElement && input.matches("[data-chat-dynamic-wallpaper]")) {
      current = writeChatAppearance(shellEl, { ...current, dynamicWallpaper: input.checked });
      syncControls();
      return;
    }
    if (input instanceof HTMLSelectElement && input.matches("[data-chat-star-fx]")) {
      current = writeChatAppearance(shellEl, { ...current, starFx: input.value as ChatAppearance["starFx"] });
      syncControls();
    }
  };
  settingsEl.addEventListener("input", onInput);
  settingsEl.addEventListener("change", onChange);
  syncControls();
  return () => { settingsEl.removeEventListener("input", onInput); settingsEl.removeEventListener("change", onChange); };
}
