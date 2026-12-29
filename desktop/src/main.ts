import "./styles/theme.css";
import "./styles/managed-session.css";
import type { AgentWsClient } from "./api/ws";
import { mountAppChrome } from "./app-chrome";
import { createWsClient } from "./api/ws";
import { bindEvolutionHostRelay } from "./api/evolution-bridge";
import { mountHostSettings } from "./host-settings";
import { mountModelSettings } from "./model-settings";
import { mountShell } from "./shell-router";
import { mountContextSwitchOverlay } from "./context-switch-overlay";
import { applyChatFontSize, applyTheme } from "./settings";
import { mountManagedSessionView } from "./managed-session-view";
import { installBrowserDesktopBridge } from "./browser-desktop-bridge";

// Browser support is inert unless the Vite dev server and URL both opt in.
installBrowserDesktopBridge();

async function boot(): Promise<void> {
  const app = document.querySelector<HTMLElement>("#app");
  if (!app) {
    throw new Error("#app missing");
  }

  // Reserve the actual Windows caption rectangle, including changes on maximize or DPI switch.
  const overlay = (navigator as Navigator & { windowControlsOverlay?: EventTarget & {
    visible: boolean; getTitlebarAreaRect(): DOMRect;
  } }).windowControlsOverlay;
  if (overlay) {
    const syncCaption = () => {
      const root = document.documentElement;
      const rect = overlay.getTitlebarAreaRect();
      root.toggleAttribute('data-dream-caption', overlay.visible);
      root.style.setProperty('--caption-w', Math.max(138, innerWidth - rect.right) + 'px');
      root.style.setProperty('--caption-h', Math.max(40, rect.height) + 'px');
    };
    syncCaption();
    overlay.addEventListener('geometrychange', syncCaption);
    window.addEventListener('resize', syncCaption);
  }

  const managedBridge = window.myAgentManaged;
  if (managedBridge) {
    applyTheme();
    await mountManagedSessionView(app, managedBridge);
    return;
  }

  // Belt-and-suspenders with Electron will-navigate: keep workbench from loading http(s).
  document.addEventListener(
    "click",
    (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      const anchor = target.closest("a[href]");
      if (!(anchor instanceof HTMLAnchorElement)) return;
      const href = anchor.getAttribute("href") || "";
      if (!/^https?:\/\//i.test(href)) return;
      event.preventDefault();
      event.stopPropagation();
      void window.myAgentDesktop?.openExternal?.(href);
    },
    true,
  );

  let client: AgentWsClient | null = null;
  let offEvolutionRequest: (() => void) | null = null;
  let teardownUi: (() => void) | null = null;

  async function mountUi(): Promise<void> {
    applyTheme();
    applyChatFontSize();
    app!.innerHTML = `
    <div class="app-frame">
      <div id="app-chrome"></div>
      <div id="shell-root"><p class="text-muted" style="padding:1rem">正在连接 sidecar…</p></div>
    </div>
  `;

    const chromeRoot = app!.querySelector<HTMLElement>("#app-chrome")!;
    const shellRoot = app!.querySelector<HTMLElement>("#shell-root")!;

    if (!client) {
      client = await createWsClient();
    }
    if (!offEvolutionRequest && client) {
      const activeClient = client;
      offEvolutionRequest = bindEvolutionHostRelay({
        desktop: window.myAgentDesktop,
        client: activeClient,
        onError: (error) => window.dispatchEvent(new CustomEvent("evolution:transport-error", { detail: error.message })),
      });
    }

    shellRoot.innerHTML = "";
    const host = document.createElement("div");
    host.className = "shell-host";
    shellRoot.appendChild(host);

    const hostSettings = mountHostSettings(client);
    const modelSettings = mountModelSettings(client);

    mountAppChrome(chromeRoot, {
      onSwitchToCli: async () => {
        if (!window.myAgentDesktop?.switchToCli) {
          throw new Error("switchToCli unavailable");
        }
        await window.myAgentDesktop.switchToCli();
      },
      onOpenSettings: () => {
        hostSettings.openSettings();
      },
      onOpenModelKeys: () => {
        modelSettings.openSettings();
      },
    });

    const teardownContextSwitch = mountContextSwitchOverlay(app!, client, {});

    const cleanup = mountShell(host, "project", client);

    teardownUi = () => {
      teardownContextSwitch();
      cleanup();
    };
  }

  async function suspendSession(): Promise<void> {
    teardownUi?.();
    teardownUi = null;
    offEvolutionRequest?.();
    offEvolutionRequest = null;
    client?.destroy();
    client = null;
    app!.innerHTML = `<p class="text-muted" style="padding:1rem">已切到伴侶…</p>`;
  }

  window.myAgentDesktop?.onSessionControl?.((action) => {
    if (action === "suspend") {
      void suspendSession();
    } else if (action === "resume") {
      void mountUi().catch((err) => {
        const message = err instanceof Error ? err.message : String(err);
        app!.innerHTML = `<p class="text-muted" style="padding:1rem">启动失败：${message}</p>`;
      });
    }
  });

  try {
    await mountUi();
    window.myAgentDesktop?.reportSelfEvolutionRendererStatus?.("ready");
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    app.innerHTML = `<p class="text-muted" style="padding:1rem">启动失败：${message}</p>`;
    window.myAgentDesktop?.reportSelfEvolutionRendererStatus?.("failed");
  }

  window.addEventListener("beforeunload", () => {
    teardownUi?.();
    offEvolutionRequest?.();
    offEvolutionRequest = null;
    client?.destroy();
  });
}

void boot();
