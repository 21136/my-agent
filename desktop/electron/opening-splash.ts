import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { BrowserWindow, screen } from "electron";
import { workbenchDefaultWindowSize } from "./workbench-window-defaults";

/** 忆梦 12-second cold-start splash. Served from Vite `public/`. */
export const OPENING_SPLASH_VIDEO_BASENAME = "opening-splash.mp4";

/** Fail open if video loading/playback cannot make progress. */
const SPLASH_PLAYBACK_TIMEOUT_MS = 19_000;
/** Last-resort guard for abnormal app/window lifecycle; normal playback does not close the splash. */
const SPLASH_LIFECYCLE_MAX_MS = 120_000;

const electronDir = path.dirname(fileURLToPath(import.meta.url));
const distRoot = path.join(electronDir, "../dist");
const publicRoot = path.join(electronDir, "../public");

let splashWindow: BrowserWindow | null = null;
let activeSplashFinish: (() => void) | null = null;

// No splash means normal launch. A closed or failed splash must not reclaim focus.
let splashStarted = false;
let splashMinimized = false;

export function shouldActivateAfterSplash(): boolean {
  if (!splashStarted) return true;
  return !!splashWindow && !splashWindow.isDestroyed() && splashWindow.isFocused();
}

export function wasSplashMinimized(): boolean {
  return splashWindow && !splashWindow.isDestroyed() ? splashWindow.isMinimized() : splashMinimized;
}

export function openingSplashVideoPath(): string {
  const distVideo = path.join(distRoot, OPENING_SPLASH_VIDEO_BASENAME);
  if (existsSync(distVideo)) return distVideo;
  const publicVideo = path.join(publicRoot, OPENING_SPLASH_VIDEO_BASENAME);
  if (existsSync(publicVideo)) return publicVideo;
  return distVideo;
}

export function openingSplashPageHref(): string {
  const devBase = process.env.VITE_DEV_SERVER_URL?.replace(/\/$/, "");
  if (devBase) return `${devBase}/splash.html`;
  return pathToFileURL(path.join(distRoot, "splash.html")).href;
}

export function openingSplashEnabled(evolutionTestHost: boolean): boolean {
  if (evolutionTestHost) return false;
  if (process.env.MY_AGENT_SKIP_OPENING_SPLASH === "1") return false;
  return existsSync(openingSplashVideoPath());
}

export async function dismissOpeningSplash(): Promise<void> {
  activeSplashFinish?.();
}

async function waitForSplashPlayback(win: BrowserWindow): Promise<void> {
  if (win.webContents.isDestroyed()) throw new Error("splash renderer is unavailable");
  const outcome = await win.webContents.executeJavaScript(
    `new Promise((resolve) => {
      const video = document.getElementById("splash-video");
      if (!(video instanceof HTMLVideoElement)) {
        resolve("error");
        return;
      }
      let stallTimer;
      const finish = (result) => {
        if (stallTimer !== undefined) clearTimeout(stallTimer);
        resolve(result);
      };
      const armStallTimer = () => {
        if (stallTimer !== undefined) clearTimeout(stallTimer);
        stallTimer = setTimeout(() => finish("stalled"), 5_000);
      };
      video.addEventListener("error", () => finish("error"), { once: true });
      video.addEventListener("ended", () => {
        try {
          video.pause();
        } catch {
          /* Keep the decoded final frame visible until main dismisses the splash. */
        }
        finish("ended");
      }, { once: true });
      for (const eventName of ["playing", "timeupdate", "progress"]) {
        video.addEventListener(eventName, armStallTimer);
      }
      for (const eventName of ["waiting", "stalled"]) {
        video.addEventListener(eventName, armStallTimer);
      }
      armStallTimer();
      void video.play().then(armStallTimer).catch(() => finish("autoplay-rejected"));
    })`,
    true,
  );
  if (outcome !== "ended") throw new Error(`splash playback failed: ${String(outcome)}`);
}

export function playOpeningSplash(): Promise<void> {
  splashStarted = true;
  splashMinimized = false;
  return new Promise((resolve) => {
    let playbackSettled = false;
    let windowClosed = false;
    let playbackTimeout: ReturnType<typeof setTimeout> | undefined;
    let lifecycleTimeout: ReturnType<typeof setTimeout> | undefined;

    const clearTimers = () => {
      if (playbackTimeout !== undefined) clearTimeout(playbackTimeout);
      if (lifecycleTimeout !== undefined) clearTimeout(lifecycleTimeout);
    };

    const settlePlayback = () => {
      if (playbackSettled) return;
      playbackSettled = true;
      if (playbackTimeout !== undefined) clearTimeout(playbackTimeout);
      resolve();
    };

    const finish = () => {
      if (windowClosed) return;
      windowClosed = true;
      activeSplashFinish = null;
      clearTimers();
      settlePlayback();
      const win = splashWindow;
      splashWindow = null;
      if (win && !win.isDestroyed()) win.close();
    };

    activeSplashFinish = finish;
    playbackTimeout = setTimeout(finish, SPLASH_PLAYBACK_TIMEOUT_MS);
    lifecycleTimeout = setTimeout(finish, SPLASH_LIFECYCLE_MAX_MS);

    try {
      const { width, height } = workbenchDefaultWindowSize(screen.getPrimaryDisplay().workAreaSize);
      const win = new BrowserWindow({
        width,
        height,
        frame: false,
        resizable: false,
        movable: true,
        minimizable: true,
        maximizable: false,
        fullscreenable: false,
        center: true,
        show: false,
        alwaysOnTop: false,
        backgroundColor: "#05060a",
        autoHideMenuBar: true,
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: true,
        },
      });

      splashWindow = win;
      win.on("minimize", () => { splashMinimized = true; });
      win.on("restore", () => { splashMinimized = false; });
      win.once("closed", finish);
      win.webContents.on("render-process-gone", finish);
      win.once("ready-to-show", () => {
        if (windowClosed || win.isDestroyed()) return;
        win.showInactive();
        // Do not let the 12-second clip advance invisibly while the window is hidden.
        void waitForSplashPlayback(win).then(settlePlayback, finish);
      });

      void win.loadURL(openingSplashPageHref()).catch(finish);
    } catch {
      finish();
    }
  });
}
