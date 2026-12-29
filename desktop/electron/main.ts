import { holderAlive, waitForLockRelease } from "./sidecar-lock-retry";
import { rememberSnapshot } from "./sandbox-undo";
import { safeFile } from "./sandbox-working-snapshot";
import { existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { createHash, randomBytes } from "node:crypto";
import { createAutoEvolutionLauncher, ONE_CLICK_FAILURES, oneClickChildSpawnOptions } from "./self-evolution-one-click";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import os from "node:os";
import { spawn, type ChildProcess } from "node:child_process";
import { Worker } from "node:worker_threads";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  app,
  BrowserWindow,
  WebContentsView,
  clipboard,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  net as electronNet,
  protocol,
  screen,
  safeStorage,
  shell,
  Tray,
  type IpcMainInvokeEvent,
} from "electron";
import { promoteCandidateWithRestart } from "./candidate-promotion";
import { SidecarSupervisor } from "./sidecar-supervisor";
import { stopOwnedAgentProcessTree, rememberAgentChild } from "./owned-agent-process-tree";
import { parseApprovalControlBootstrap, requestApprovalPreferences, type ApprovalControlBootstrap, type ApprovalPreferenceMode, type ApprovalPreferencesPayload } from "./approval-control-client";
import { createApprovalModeRemember, type ApprovalRememberIdentity } from "./approval-mode-remember";
import { createLegacySandboxLane, createTrustedLegacyLaneHandlers, resolveRegisteredSandboxRoot } from "./legacy-sandbox-lane";
import { SidecarBootstrapRegistry, sidecarBootstrapLaunch, type EvolutionSidecarBootstrap } from "./evolution/sidecar-bootstrap";
import { createEvolutionSupervisorHost, type EvolutionSupervisorHost } from "./evolution/supervisor-host";
import { buildEvolutionTestSupervisorConfig, loadEvolutionTestHostProfile, type EvolutionTestHostContext } from "./evolution/test-host-config";
import { assertEvolutionTestProfileLoaded, detectEvolutionTestLaunchIntent } from "./evolution/test-launch-intent.mjs";
import { bindEvolutionIpc, type EvolutionIpcAdapter, type EvolutionIpcEvent } from "./evolution/main-bridge";
import { startEvolutionTestRendererServer, type EvolutionTestRendererServer } from "./evolution/sealed-renderer-server";
import { WORKBENCH_RECOVERY_ALLOWED_DATA_ROOT_ENTRIES } from "./evolution/workbench-recovery-h1-data-allowlist.mjs";
import { buildBilibiliSearchUrl, isOfficialBilibiliUrl } from "./bilibili-search";
import {
  displayRefFromAgentMediaUrl,
  isDisplayVideoPath,
  readAgentImageDataUrl,
  readAgentTextPreview,
  resolveDisplayFile,
} from "./agent-file-preview";

protocol.registerSchemesAsPrivileged([
  {
    scheme: "agent-media",
    privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, corsEnabled: true },
  },
]);
import { clampMusicViewBounds, type MusicViewBounds } from "./music-view-bounds";
import { bindMusicPageZoom, musicPageZoomFactor } from "./music-view-zoom";
import { buildMcpDiscoveryConfirmation, createMcpSettingsIpcService, runMcpSettingsProbe, type McpSettingsRuntime } from "./mcp-settings-ipc";
import {
  configuredShellDevPreviewBase,
  defaultShellDevPreviewBase,
  defaultShellMainDevBase,
  isAllowedShellDevPreviewNavigation,
  isAllowedShellRendererPromotion,
  loopbackUrlVariants,
  normalizeShellDevPreviewBase,
} from "./preview-url-policy";
import { shellDevEmbedZoom } from "./shell-dev-embed-zoom";
import {
  dismissOpeningSplash,
  openingSplashEnabled,
  playOpeningSplash,
  shouldActivateAfterSplash,
  wasSplashMinimized,
} from "./opening-splash";
import { workbenchDefaultWindowSize } from "./workbench-window-defaults";
import {
  getSandboxAdoptStatus,
  createSandboxAdoptRequestHandler,
  createSandboxAdopter,
  prepareAndMergeSandboxIntoStable,
  syncSandboxWithStable,
  isTrustedSandboxAdoptSender,
  clearSandboxPreviewPreference,
  sandboxAdoptionHostBlocker,
  type SandboxAdoptStatus,
} from "./sandbox-adopt";
import { describeAppIconResolution, loadAppIcon } from "./app-icon";
import {loadFixedHostContext} from "./fixed-host-context";
import { activateWorkbenchWindow, installWorkbenchSingleInstance } from "./workbench-single-instance.mjs";
import { createManagedReviewHandler, resolveManagedReviewRoots } from "./managed-review-bridge";
import { createManagedSelectionHandler } from "./managed-selection-bridge";
import { createManagedCheckpointHandler } from "./managed-checkpoint-bridge";
import { createManagedSelectedMergeHandler } from "./managed-selected-merge-bridge";
import { runManagedSourceAnalysis } from "./managed-source-analysis-worker-client.mjs";
import { showManagedConfirmDialog, summarizeBlockers } from "./managed-confirm-dialog";
import { validateManagedSelectionRequest, createManagedSourceSelectionProposal } from "../launcher/managed-source-selection.mjs";
import { validateManagedCheckpointRequest } from "../launcher/managed-source-checkpoint.mjs";
import { validateManagedSelectedMergeRequest } from "../launcher/managed-selected-merge.mjs";
import {createAdoptionJournal,cleanHostEnvironment} from "../launcher/index.mjs";
// @ts-expect-error The launcher store is untyped JavaScript; the exported sentinel is shared by identity.
import { SELF_EVOLUTION_AUTHORIZATION_NOT_CONSUMED } from "../launcher/self-evolution-selected-merge-store.mjs";
import { buildSelfEvolutionNativeConfirmationDetail, createSelfEvolutionConfirmationService } from "./self-evolution-confirmation";
import { registerSelfEvolutionConfirmationIpc } from "./self-evolution-confirmation-ipc";
import { buildSelfEvolutionNativeApplyDetail, createSelfEvolutionNativeApplyTransport, resolveSelfEvolutionGitCommonRoot, validateSelfEvolutionDisposableTarget } from "./self-evolution-native-apply";
import { buildSelfEvolutionSidecarEnvironment, resolveSelfEvolutionDisposableTarget, validateSelfEvolutionLaunchOptIn } from "./self-evolution-launch";
import { stopSidecarGracefully as stopAutoEvolutionSidecarGracefully, type SidecarShutdownOutcome } from "./self-evolution-sidecar-shutdown";
import { readLatestEvolutionDraftReport, renderEvolutionDraftReportPage } from "./evolution-draft-report";

if (process.platform === "win32") {
  app.setAppUserModelId("my-agent.desktop");
}

type ShellDevOpenResult = {
  ok: boolean;
  url?: string;
  configuredUrl?: string;
  fallbackToMain?: boolean;
  message?: string;
};

async function isDevServerReachable(url: string): Promise<boolean> {
  const normalized = normalizeShellDevPreviewBase(url);
  if (!normalized) return false;
  const lib = normalized.startsWith("https:") ? https : http;
  return new Promise((resolve) => {
    const req = lib.get(
      normalized,
      { timeout: 2500, headers: { Accept: "text/html" } },
      (res) => {
        res.resume();
        resolve((res.statusCode ?? 0) < 500);
      },
    );
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.on("error", () => resolve(false));
  });
}

async function resolveReachableDevServerUrl(preferred: string): Promise<string | null> {
  for (const candidate of loopbackUrlVariants(preferred)) {
    if (await isDevServerReachable(candidate)) return candidate;
  }
  return null;
}

async function pickShellPreviewLoadUrl(): Promise<{ url: string; fallback: boolean; configured: string }> {
  const configured = configuredShellDevPreviewBase();
  const main = defaultShellMainDevBase();
  const previewUrl = await resolveReachableDevServerUrl(configured);
  if (previewUrl) {
    return { url: previewUrl, fallback: false, configured };
  }
  if (!fixedHostContext && configured !== main) {
    const mainUrl = await resolveReachableDevServerUrl(main);
    if (mainUrl) {
      return { url: mainUrl, fallback: true, configured };
    }
  }
  return { url: configured, fallback: false, configured };
}

async function loadShellPreviewUrl(view: WebContentsView, url: string): Promise<boolean> {
  try {
    await view.webContents.loadURL(url);
    return !view.webContents.isDestroyed();
  } catch {
    return false;
  }
}

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP_SOURCE_ROOT = path.resolve(__dirname, "../..");
const oneClickChildRequested = process.env.MY_AGENT_ONE_CLICK_AUTO === "1";
const oneClickDevBase = normalizeShellDevPreviewBase(process.env.VITE_DEV_SERVER_URL ?? "");
const oneClickChildRoot = oneClickChildRequested ? resolveRegisteredSandboxRoot(DESKTOP_SOURCE_ROOT) : null;
if (oneClickChildRequested && (process.platform !== "win32" || app.isPackaged || !process.connected
    || !oneClickDevBase || !oneClickChildRoot || samePath(oneClickChildRoot, DESKTOP_SOURCE_ROOT)
    || !samePath(process.env.MY_AGENT_SELF_EVOLUTION_AUTO_POLICY ?? "", path.join(oneClickChildRoot, "data", "self-evolution-auto.policy.json"))
    || !/^[0-9a-f]{64}$/.test(process.env.MY_AGENT_SELF_EVOLUTION_AUTO_TOKEN ?? ""))) {
  throw new Error("invalid self-evolution desktop child launch");
}
const AGENT_ROOT = oneClickChildRoot ?? DESKTOP_SOURCE_ROOT;
// Detect test-host intent before resolving or preparing any Host state.
const evolutionTestLaunchIntent = detectEvolutionTestLaunchIntent(AGENT_ROOT, process.argv, process.env);
// Only a private Launcher bootstrap plus full manifest/target verification establishes this identity.
const fixedHostContext = loadFixedHostContext(AGENT_ROOT, process.argv);
let evolutionTestHostContext: EvolutionTestHostContext | null = null;
let evolutionTestHostContextError: Error | null = null;
let t9ShutdownToken: string | null = null;
try {
  evolutionTestHostContext = loadEvolutionTestHostProfile(AGENT_ROOT);
} catch (error) {
  evolutionTestHostContextError = error instanceof Error ? error : new Error(String(error));
}
assertEvolutionTestProfileLoaded(evolutionTestLaunchIntent, evolutionTestHostContext, evolutionTestHostContextError);
if (fixedHostContext && evolutionTestHostContext) throw Error("fixed and rehearsal Host identities cannot be combined");

function samePath(left: string, right: string): boolean { const a = path.resolve(left), b = path.resolve(right); return process.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b; }
const H1_CONVERSATION_ID_RE = /^[A-Za-z0-9._-]{1,128}$/;
function listH1ConversationDirectories(sessionsRoot: string): string[] {
  return readdirSync(sessionsRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && !entry.isSymbolicLink())
    .map((entry) => entry.name)
    .filter((name) => name !== "." && name !== ".." && H1_CONVERSATION_ID_RE.test(name))
    .sort();
}
function assertOrdinaryChatH1Isolation(context: EvolutionTestHostContext): { temp: string; userData: string; sessionData: string } {
  const { app_root: appRoot, run_root: runRoot, profile, sandbox_root: sandboxRoot } = context;
  const profileRoot = profile.profile_root, runId = path.basename(runRoot);
  if (profile.chat_run_id !== runId || !samePath(appRoot, path.join(runRoot, "host", "app")) || !samePath(profileRoot, path.join(runRoot, "host", "profile")) || !samePath(path.join(sandboxRoot, "artifacts"), path.dirname(path.dirname(runRoot)))) throw Error("ordinary-chat H1 run/profile identity does not match the marked sandbox run");
  const identityPath = path.join(runRoot, ".ordinary-chat-h1.json"), identityInfo = lstatSync(identityPath);
  if (!identityInfo.isFile() || identityInfo.isSymbolicLink() || !samePath(realpathSync.native(identityPath), identityPath)) throw Error("ordinary-chat H1 run identity marker is linked or non-regular");
  let identity: any; try { identity = JSON.parse(readFileSync(identityPath, "utf8")); } catch { throw Error("ordinary-chat H1 run identity marker is invalid"); }
  if (!identity || Object.keys(identity).length !== 4 || identity.format !== 1 || identity.fixture !== "ordinary-chat-h1-v1" || identity.run_id !== runId) throw Error("ordinary-chat H1 run identity marker changed");
  const expected = {
    MY_AGENT_ROOT: appRoot, MY_AGENT_H1_PROFILE_ROOT: profileRoot, MY_AGENT_H1_RUN_ID: runId,
    USERPROFILE: path.join(profileRoot, "userprofile"), APPDATA: path.join(profileRoot, "appdata", "Roaming"), LOCALAPPDATA: path.join(profileRoot, "appdata", "Local"),
    HOME: path.join(profileRoot, "home"), XDG_CONFIG_HOME: path.join(profileRoot, "xdg-config"), XDG_DATA_HOME: path.join(profileRoot, "xdg-data"), XDG_CACHE_HOME: path.join(profileRoot, "xdg-cache"),
    TEMP: path.join(profileRoot, "tmp"), TMP: path.join(profileRoot, "tmp"), MY_AGENT_ELECTRON_USER_DATA: path.join(profileRoot, "electron-userData"), MY_AGENT_ELECTRON_SESSION_DATA: path.join(profileRoot, "electron-sessionData"),
  };
  for (const [key, target] of Object.entries(expected)) if (process.env[key] !== target || !samePath(process.env[key] ?? "", target)) throw Error("ordinary-chat H1 environment path is not bound to the sealed profile: " + key);
  for (const target of [profileRoot, ...Object.values(expected).filter(value => value !== appRoot && value !== profileRoot && value !== runId), path.join(appRoot, "data"), path.join(appRoot, "data", "sessions"), path.join(appRoot, "workspace"), path.join(appRoot, "evolve")]) {
    const info = lstatSync(target); if (!info.isDirectory() || info.isSymbolicLink() || !samePath(realpathSync.native(target), target)) throw Error("ordinary-chat H1 runtime root is missing, linked, or escaped its sealed run");
  }
  if (JSON.stringify(readdirSync(path.join(appRoot, "data")).sort()) !== JSON.stringify(["sessions"]) || readdirSync(path.join(appRoot, "data", "sessions")).length !== 0) throw Error("ordinary-chat H1 agent data root is not empty");
  if (JSON.stringify(readdirSync(profileRoot).sort()) !== JSON.stringify(["appdata", "electron-sessionData", "electron-userData", "home", "tmp", "userprofile", "xdg-cache", "xdg-config", "xdg-data"])) throw Error("ordinary-chat H1 profile has unexpected entries");
  if (JSON.stringify(readdirSync(path.join(profileRoot, "appdata")).sort()) !== JSON.stringify(["Local", "Roaming"])) throw Error("ordinary-chat H1 appdata root has unexpected entries");
  for (const target of Object.values(expected).filter(value => value.includes(profileRoot + path.sep))) if (readdirSync(target).length !== 0) throw Error("ordinary-chat H1 isolated data directory is not empty");
  for (const marker of [path.join(appRoot, "evolve", "_index.core.toml"), path.join(appRoot, "evolve", "_index.toml")]) { const info = lstatSync(marker); if (!info.isFile() || info.isSymbolicLink() || !samePath(realpathSync.native(marker), marker)) throw Error("ordinary-chat H1 AgentPaths root marker is invalid"); }
  if (process.env.PYTHONNOUSERSITE !== "1" || process.env.PYTHONDONTWRITEBYTECODE !== "1") throw Error("ordinary-chat H1 Python isolation flags are missing");
  return { temp: expected.TEMP, userData: expected.MY_AGENT_ELECTRON_USER_DATA, sessionData: expected.MY_AGENT_ELECTRON_SESSION_DATA };
}
function assertWorkbenchCrashReopenH1Isolation(context: EvolutionTestHostContext): { temp: string; userData: string; sessionData: string } {
  const { app_root: appRoot, run_root: runRoot, profile, sandbox_root: sandboxRoot } = context;
  const profileRoot = profile.profile_root, runId = path.basename(runRoot);
  if (profile.chat_run_id !== runId || !samePath(appRoot, path.join(runRoot, "host", "app")) || !samePath(profileRoot, path.join(runRoot, "host", "profile")) || !samePath(path.join(sandboxRoot, "artifacts"), path.dirname(path.dirname(runRoot)))) throw Error("workbench crash/reopen H1 run/profile identity does not match the marked sandbox run");
  const identityPath = path.join(runRoot, ".workbench-crash-reopen-recovery.json"), identityInfo = lstatSync(identityPath);
  if (!identityInfo.isFile() || identityInfo.isSymbolicLink() || !samePath(realpathSync.native(identityPath), identityPath)) throw Error("workbench crash/reopen H1 run identity marker is linked or non-regular");
  let identity: any; try { identity = JSON.parse(readFileSync(identityPath, "utf8")); } catch { throw Error("workbench crash/reopen H1 run identity marker is invalid"); }
  const identityKeys = ["format", "run_id", "fixture", "created_at", "session_id"] as const;
  if (!identity || identity.format !== 1 || identity.fixture !== "workbench-crash-reopen-recovery-v1" || identity.run_id !== runId
      || identityKeys.some((key) => !Object.hasOwn(identity, key)) || Object.keys(identity).length !== identityKeys.length) throw Error("workbench crash/reopen H1 run identity marker changed");
  const seededSessionId = String(identity.session_id);
  if (!H1_CONVERSATION_ID_RE.test(seededSessionId)) throw Error("workbench crash/reopen H1 seeded session id is invalid");
  const expected = {
    MY_AGENT_ROOT: appRoot, MY_AGENT_H1_PROFILE_ROOT: profileRoot, MY_AGENT_H1_RUN_ID: runId,
    USERPROFILE: path.join(profileRoot, "userprofile"), APPDATA: path.join(profileRoot, "appdata", "Roaming"), LOCALAPPDATA: path.join(profileRoot, "appdata", "Local"),
    HOME: path.join(profileRoot, "home"), XDG_CONFIG_HOME: path.join(profileRoot, "xdg-config"), XDG_DATA_HOME: path.join(profileRoot, "xdg-data"), XDG_CACHE_HOME: path.join(profileRoot, "xdg-cache"),
    TEMP: path.join(profileRoot, "tmp"), TMP: path.join(profileRoot, "tmp"), MY_AGENT_ELECTRON_USER_DATA: path.join(profileRoot, "electron-userData"), MY_AGENT_ELECTRON_SESSION_DATA: path.join(profileRoot, "electron-sessionData"),
  };
  for (const [key, target] of Object.entries(expected)) if (process.env[key] !== target || !samePath(process.env[key] ?? "", target)) throw Error("workbench crash/reopen H1 environment path is not bound to the sealed profile: " + key);
  for (const target of [profileRoot, ...Object.values(expected).filter(value => value !== appRoot && value !== profileRoot && value !== runId), path.join(appRoot, "data"), path.join(appRoot, "data", "sessions"), path.join(appRoot, "workspace"), path.join(appRoot, "evolve")]) {
    const info = lstatSync(target); if (!info.isDirectory() || info.isSymbolicLink() || !samePath(realpathSync.native(target), target)) throw Error("workbench crash/reopen H1 runtime root is missing, linked, or escaped its sealed run");
  }
  const dataEntries = readdirSync(path.join(appRoot, "data")).sort();
  const unexpectedData = dataEntries.filter((name) => !WORKBENCH_RECOVERY_ALLOWED_DATA_ROOT_ENTRIES.has(name));
  const missingData = ["sessions", "state.json"].filter((name) => !dataEntries.includes(name));
  if (unexpectedData.length || missingData.length) {
    throw Error(
      `workbench crash/reopen H1 agent data root has unexpected entries `
      + `(extra=${unexpectedData.join(",") || "-"}; missing=${missingData.join(",") || "-"}; got=${dataEntries.join(",")})`,
    );
  }
  const sessionDirs = listH1ConversationDirectories(path.join(appRoot, "data", "sessions"));
  if (sessionDirs.length !== 1 || sessionDirs[0] !== seededSessionId) throw Error(`workbench crash/reopen H1 agent data root must contain exactly one seeded session (${seededSessionId})`);
  if (JSON.stringify(readdirSync(profileRoot).sort()) !== JSON.stringify(["appdata", "electron-sessionData", "electron-userData", "home", "tmp", "userprofile", "xdg-cache", "xdg-config", "xdg-data"])) throw Error("workbench crash/reopen H1 profile has unexpected entries");
  if (JSON.stringify(readdirSync(path.join(profileRoot, "appdata")).sort()) !== JSON.stringify(["Local", "Roaming"])) throw Error("workbench crash/reopen H1 appdata root has unexpected entries");
  for (const marker of [path.join(appRoot, "evolve", "_index.core.toml"), path.join(appRoot, "evolve", "_index.toml")]) { const info = lstatSync(marker); if (!info.isFile() || info.isSymbolicLink() || !samePath(realpathSync.native(marker), marker)) throw Error("workbench crash/reopen H1 AgentPaths root marker is invalid"); }
  if (process.env.PYTHONNOUSERSITE !== "1" || process.env.PYTHONDONTWRITEBYTECODE !== "1") throw Error("workbench crash/reopen H1 Python isolation flags are missing");
  return { temp: expected.TEMP, userData: expected.MY_AGENT_ELECTRON_USER_DATA, sessionData: expected.MY_AGENT_ELECTRON_SESSION_DATA };
}

const ordinaryChatH1 = evolutionTestHostContext?.profile.chat_fixture_profile === "ordinary-chat-h1-v1";
const workbenchCrashReopenH1 = evolutionTestHostContext?.profile.chat_fixture_profile === "workbench-crash-reopen-recovery-v1";
const sealedChatH1Fixture = Boolean(ordinaryChatH1 || workbenchCrashReopenH1);
const ordinaryChatH1Isolation = ordinaryChatH1 && evolutionTestHostContext ? assertOrdinaryChatH1Isolation(evolutionTestHostContext) : null;
const workbenchCrashReopenH1Isolation = workbenchCrashReopenH1 && evolutionTestHostContext ? assertWorkbenchCrashReopenH1Isolation(evolutionTestHostContext) : null;
const DATA_ROOT = fixedHostContext?.dataRoot ?? path.join(AGENT_ROOT, "data");
const fixedAdoptionJournal = fixedHostContext ? createAdoptionJournal(fixedHostContext.binding.state_root, {
  installation_id:fixedHostContext.binding.installation_id, release_id:fixedHostContext.binding.release.release_id, binding_digest:fixedHostContext.bindingDigest,
}) : null;
const sandboxAdoptionService = fixedHostContext ? createSandboxAdopter({
  stableRoot:fixedHostContext.binding.stable_source_root, sandboxRoot:fixedHostContext.binding.sandbox_source_root,
}, {observer:fixedAdoptionJournal!,revalidate:fixedHostContext.revalidate}) : {getStatus:getSandboxAdoptStatus,prepareAndMerge:prepareAndMergeSandboxIntoStable,syncSandboxWithStable};
let adoptionInProgress = false;

const controlledH1 = evolutionTestHostContext?.profile.candidate_fixture_profile === "t4-recovery-node-v1" || sealedChatH1Fixture;
const h1Control = sealedChatH1Fixture
  ? { bootstrap: "ordinary-chat-h1.control.bootstrap", shutdown: "ordinary-chat-h1.control.shutdown", ready: "ordinary-chat-h1-host-ready" }
  : { bootstrap: "t9.control.bootstrap", shutdown: "t9.control.shutdown", ready: "evolution-test-host-ready" };
const h1ShutdownStages = new Set<string>();
function h1ShutdownStage(stage: "stdin_listening" | "stdin_data_received" | "stdin_end" | "stdin_closed" | "stdin_unreadable" | "stdin_tty" | "stdin_overflow" | "stdin_invalid_json" | "stdin_invalid_frame" | "stdin_unrecognized_frame" | "bootstrap_rejected" | "bootstrap_accepted" | "shutdown_accepted" | "shutdown_rejected" | "before_quit" | "adoption_blocked" | "sidecars_stop_started" | "sidecars_stop_finished" | "cleanup_reentry" | "renderer_close_started" | "renderer_close_finished" | "renderer_close_failed" | "supervisor_close_started" | "supervisor_close_finished" | "supervisor_close_failed" | "quit_reissued" | "window_all_closed" | "will_quit"): void {
  if (!sealedChatH1Fixture || h1ShutdownStages.has(stage)) return;
  h1ShutdownStages.add(stage);
  try { process.stderr.write(JSON.stringify({ type: "ordinary-chat-h1.shutdown-stage", stage }) + "\n"); } catch { /* diagnostics must not affect shutdown */ }
}
if (controlledH1) {
  let controlBuffer = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk: string) => {
    h1ShutdownStage("stdin_data_received");
    controlBuffer += chunk;
    if (Buffer.byteLength(controlBuffer, "utf8") > 8192) { h1ShutdownStage("stdin_overflow"); controlBuffer = ""; return; }
    for (;;) {
      const newline = controlBuffer.indexOf("\n"); if (newline < 0) break;
      const line = controlBuffer.slice(0, newline).replace(/\r$/u, ""); controlBuffer = controlBuffer.slice(newline + 1);
      let frame: unknown; try { frame = JSON.parse(line); } catch { h1ShutdownStage("stdin_invalid_json"); continue; }
      if (!frame || typeof frame !== "object" || Array.isArray(frame)) { h1ShutdownStage("stdin_invalid_frame"); continue; }
      const item = frame as Record<string, unknown>;
      if (item.type === h1Control.bootstrap && Object.keys(item).length === 2 && typeof item.token === "string" && /^[0-9a-f]{64}$/.test(item.token) && t9ShutdownToken === null) { t9ShutdownToken = item.token; h1ShutdownStage("bootstrap_accepted"); continue; }
      if (item.type === h1Control.bootstrap) { h1ShutdownStage("bootstrap_rejected"); continue; }
      if (item.type === h1Control.shutdown && Object.keys(item).length === 2 && t9ShutdownToken !== null && item.token === t9ShutdownToken) { t9ShutdownToken = null; h1ShutdownStage("shutdown_accepted"); app.quit(); }
      else if (item.type === h1Control.shutdown) h1ShutdownStage("shutdown_rejected");
      else h1ShutdownStage("stdin_unrecognized_frame");
    }
  });
  if (sealedChatH1Fixture) {
    process.stdin.on("end", () => h1ShutdownStage("stdin_end"));
    process.stdin.on("close", () => h1ShutdownStage("stdin_closed"));
    if (process.stdin.readable === false || process.stdin.destroyed || process.stdin.readableEnded) h1ShutdownStage("stdin_unreadable");
    if (process.stdin.isTTY) h1ShutdownStage("stdin_tty");
  }
  h1ShutdownStage("stdin_listening");
}

/** Dev: keep Chromium/session cache on local disk (USB/removable roots cause lock storms). */
const LOCAL_DEV_ROOT = path.join(
  process.env.LOCALAPPDATA || process.env.TEMP || os.tmpdir(),
  "my-agent-desktop",
  ...(oneClickChildRoot ? ["auto-" + createHash("sha256").update(oneClickChildRoot.toLowerCase()).digest("hex").slice(0, 16)] : []),
);
if (fixedHostContext) {
  const userData=path.join(fixedHostContext.profileRoot,"electron-userData");
  const sessionData=path.join(fixedHostContext.profileRoot,"electron-sessionData");
  const tempRoot=path.join(fixedHostContext.profileRoot,"tmp");
  mkdirSync(userData,{recursive:true});mkdirSync(sessionData,{recursive:true});mkdirSync(tempRoot,{recursive:true});
  app.setPath("temp",tempRoot);
  app.setPath("userData",userData);app.setPath("sessionData",sessionData);
} else if (sealedChatH1Fixture && evolutionTestHostContext) {
  const isolated = workbenchCrashReopenH1 ? workbenchCrashReopenH1Isolation : ordinaryChatH1Isolation;
  if (!isolated) throw Error("sealed chat H1 isolation proof is incomplete");
  app.setPath("temp", isolated.temp); app.setPath("userData", isolated.userData); app.setPath("sessionData", isolated.sessionData);
  try {
    const temp = app.getPath("temp"), userData = app.getPath("userData"), sessionData = app.getPath("sessionData");
    if (!samePath(temp, isolated.temp) || !samePath(userData, isolated.userData) || !samePath(sessionData, isolated.sessionData)) throw Error("ordinary-chat H1 Electron path verification failed");
  } catch { throw Error("ordinary-chat H1 Electron path verification failed"); }
} else if (evolutionTestHostContext) {
  try {
    const userData = path.join(evolutionTestHostContext.profile.profile_root, "electron-userData");
    const sessionData = path.join(evolutionTestHostContext.profile.profile_root, "electron-sessionData");
    mkdirSync(userData, { recursive: false });
    mkdirSync(sessionData, { recursive: false });
    app.setPath("userData", userData);
    app.setPath("sessionData", sessionData);
  } catch (error) {
    evolutionTestHostContextError = error instanceof Error ? error : new Error(String(error));
  }
} else if (!app.isPackaged) {
  const userData = path.join(LOCAL_DEV_ROOT, "userData");
  mkdirSync(userData, { recursive: true });
  app.setPath("userData", userData);
  app.setPath("sessionData", path.join(LOCAL_DEV_ROOT, "session-data"));
  app.commandLine.appendSwitch(
    "disk-cache-dir",
    path.join(LOCAL_DEV_ROOT, "disk-cache"),
  );
}

const STATE_PATH = path.join(DATA_ROOT, "state.json");
const CONSTELLATION_PATH = path.join(DATA_ROOT, "constellation.json");
const SHOW_SHORTCUT = "CommandOrControl+Shift+M";
const SELF_EVOLUTION_AUTO_TOKEN_RE = /^[0-9a-f]{64}$/;
const optedInCanonicalSandboxDev = !app.isPackaged && !fixedHostContext && !evolutionTestHostContext
  && isCanonicalSandboxSidecarRoot(AGENT_ROOT)
  && Boolean(process.env.MY_AGENT_SELF_EVOLUTION_AUTO_POLICY?.trim());
const DEFAULT_WS_PORT = fixedHostContext || evolutionTestHostContext || optedInCanonicalSandboxDev
  ? 0 : Number(process.env.MY_AGENT_WS_PORT ?? "8765") || 8765;
/** Cold Python import on first launch can exceed 30s on Windows. */
const SIDECAR_READY_TIMEOUT_MS =
  Number(process.env.MY_AGENT_SIDECAR_READY_MS ?? "90000") || 90000;
const PORT_PROBE_TIMEOUT_MS = Number(process.env.MY_AGENT_PORT_PROBE_MS ?? "2500") || 2500;
const PORT_WAIT_MS = Number(process.env.MY_AGENT_PORT_WAIT_MS ?? "20000") || 20000;
const AUTO_SIDECAR_SHUTDOWN_GRACE_MS = 10_000;
/** Dev only: vite.config.ts treats this as user quit and shuts down `npm run dev`. */
const DEV_USER_QUIT_CODE = 100;

type LockHolder = { ui: string; pid: number; since: string };

type SidecarStartResult =
  | { ok: true; host: string; port: number }
  | { ok: false; lockConflict?: LockHolder; message?: string };

let workbenchWindow: BrowserWindow | null = null;
let bilibiliSearchView: WebContentsView | null = null;
let shellDevPreviewView: WebContentsView | null = null;
let legacySessionWorkbenchOrigin = "";
let shellDevPopoutWindow: BrowserWindow | null = null;
let shellDevPreviewBaseUrl = defaultShellDevPreviewBase();
let sidecar: ChildProcess | null = null;
let sidecarNativeApplyTransport: { close: () => Promise<void>; url: string; token: string } | null = null;
let sidecarNativeApplyOwner: ChildProcess | null = null;
let sidecarInfo: { host: string; port: number } | null = null;
let sidecarAutoToken: string | undefined;
let approvalControl: ApprovalControlBootstrap | null = null;
let approvalPreferencesQueue: Promise<void> = Promise.resolve();
const approvalModeRemember = createApprovalModeRemember({ safeStorage, userDataPath: app.getPath("userData"), platform: process.platform });
let tray: Tray | null = null;
let quitting = false;
const workbenchInstance = installWorkbenchSingleInstance({
  app,
  processType: process.type,
  profile: {
    kind: fixedHostContext ? "fixed-host" : evolutionTestHostContext ? "evolution-test" : "normal",
    userDataPath: app.getPath("userData"),
  },
  getWindow: () => workbenchWindow,
  activateWindow: (window) => { activateWorkbenchWindow(window, sendSessionControl); },
});
if (!workbenchInstance.ownsInstance) app.quit();
let quitInProgress = false;
let autoEvolutionQuitPending = false;
let autoEvolutionQuitAttempted = false;

let sidecarRestarting = false;
let emergencyStopLatched = false;
let emergencyStopInFlight: Promise<{ status: "exited" | "not-running" | "unknown"; message?: string }> | null = null;
let sidecarOwned = false;
 let sidecarProcessRoot: string | null = null;
let sidecarEnvironment: NodeJS.ProcessEnv | null = null;
let sidecarApprovalRememberEligible = false;
let sidecarCandidateSwitching = false;
let activeSidecarRoot = AGENT_ROOT;
const sidecarSupervisor = new SidecarSupervisor();
const evolutionSidecarBootstraps = new SidecarBootstrapRegistry();
let evolutionSupervisorHost: EvolutionSupervisorHost | null = null;
let evolutionTestRendererServer: EvolutionTestRendererServer | null = null;
let activeEvolutionConversationId: string | null = null;
let removeEvolutionIpcHandlers: (() => void) | null = null;
let evolutionHostShutdownInProgress = false;

async function closeEvolutionSupervisorHost(): Promise<void> {
  const host = evolutionSupervisorHost;
  evolutionSupervisorHost = null;
  if (!host) {
    evolutionSidecarBootstraps.clearAll();
    return;
  }
  try {
    await host.close();
  } finally {
    evolutionSidecarBootstraps.clearAll();
  }
}
async function closeEvolutionTestRendererServer(): Promise<void> {
  const server = evolutionTestRendererServer;
  evolutionTestRendererServer = null;
  if (server) await server.close();
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isPortOpen(host: string, port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = net.connect({ host, port });
    const finish = (open: boolean) => {
      socket.destroy();
      resolve(open);
    };
    socket.setTimeout(PORT_PROBE_TIMEOUT_MS);
    socket.once("connect", () => finish(true));
    socket.once("timeout", () => finish(false));
    socket.once("error", () => finish(false));
  });
}

async function waitForPortOpen(
  host: string,
  port: number,
  deadlineMs = PORT_WAIT_MS,
): Promise<boolean> {
  const start = Date.now();
  while (Date.now() - start < deadlineMs) {
    if (await isPortOpen(host, port)) {
      return true;
    }
    await sleep(500);
  }
  return false;
}

async function waitForPortClosed(
  host: string,
  port: number,
  deadlineMs = PORT_WAIT_MS,
): Promise<boolean> {
  const start = Date.now();
  while (Date.now() - start < deadlineMs) {
    if (!(await isPortOpen(host, port))) {
      return true;
    }
    await sleep(100);
  }
  return !(await isPortOpen(host, port));
}

// Windows dev: reduce native GPU crashes (exit code 0xC0000005) when tray + Chromium init.
if (process.platform === "win32" && process.env.VITE_DEV_SERVER_URL) {
  app.disableHardwareAcceleration();
}

function pythonCommand(root: string = AGENT_ROOT, trustedHost = false): string {
  if (sealedChatH1Fixture) {
    const context = evolutionTestHostContext;
    if (!context || path.resolve(root) !== context.app_root) throw Error("ordinary-chat H1 cannot load another sidecar root");
    return context.profile.trusted_python_executable;
  }
  if(fixedHostContext){fixedHostContext.revalidate();if(path.resolve(root)!==AGENT_ROOT)throw Error("fixed Host cannot load another sidecar root");const runtime=fixedHostContext.manifest.runtimes.python;return path.join(runtime.root,runtime.entry);}
  if (trustedHost && evolutionTestHostContext && path.resolve(root) === AGENT_ROOT) {
    return evolutionTestHostContext.profile.trusted_python_executable;
  }
  if (process.platform === "win32") {
    const localPython = path.join(root, ".venv", "Scripts", "python.exe");
    if (existsSync(localPython)) return localPython;
    if (oneClickChildRoot) return path.join(DESKTOP_SOURCE_ROOT, ".venv", "Scripts", "python.exe");
    return "python";
  }
  const localPython = path.join(root, ".venv", "bin", "python");
  return existsSync(localPython) ? localPython : "python3";
}

/** DOC-08 / T-1824-03: force UTF-8 on sidecar pipes (Electron always decodes stdout as utf-8). */
function isCanonicalSandboxSidecarRoot(root: string): boolean {
  const registered = resolveRegisteredSandboxRoot(AGENT_ROOT);
  return Boolean(registered && samePath(root, registered));
}

function configuredSelfEvolutionAutoToken(): string | undefined {
  const token = process.env.MY_AGENT_SELF_EVOLUTION_AUTO_TOKEN;
  return token && SELF_EVOLUTION_AUTO_TOKEN_RE.test(token) ? token : undefined;
}

function operatorTokenForReadyPayload(payload: Record<string, unknown>, root: string, owned: boolean): string | undefined {
  if (!owned || payload.self_evolution_auto_enabled !== true || !isCanonicalSandboxSidecarRoot(root)) return undefined;
  return configuredSelfEvolutionAutoToken();
}

function sidecarSpawnEnv(root: string = AGENT_ROOT, nativeApproval?: { url: string; token: string }, pinAgentRootForExperimentalProfile = false): NodeJS.ProcessEnv {
  return buildSelfEvolutionSidecarEnvironment(process.env, root, nativeApproval, pinAgentRootForExperimentalProfile);
}

function finalizeAppExit(): void {
  if (!oneClickChildRoot && process.env.VITE_DEV_SERVER_URL) {
    app.exit(DEV_USER_QUIT_CODE);
    return;
  }
  app.quit();
}

function atomicWriteJson(filePath: string, payload: unknown): void {
  mkdirSync(path.dirname(filePath), { recursive: true });
  const tmpPath = `${filePath}.tmp`;
  writeFileSync(tmpPath, `${JSON.stringify(payload, null, 2)}\n`, "utf-8");
  renameSync(tmpPath, filePath);
}

function readConstellationFile(): { version: 1; stars: unknown[]; links: unknown[] } {
  const empty = { version: 1 as const, stars: [], links: [] };
  if (!existsSync(CONSTELLATION_PATH)) {
    return empty;
  }
  try {
    const loaded = JSON.parse(readFileSync(CONSTELLATION_PATH, "utf-8")) as {
      version?: number;
      stars?: unknown[];
      links?: unknown[];
    };
    if (!loaded || typeof loaded !== "object") {
      return empty;
    }
    return {
      version: 1,
      stars: Array.isArray(loaded.stars) ? loaded.stars : [],
      links: Array.isArray(loaded.links) ? loaded.links : [],
    };
  } catch {
    return empty;
  }
}

function setPreferredUi(ui: "electron" | "cli"): void {
  let payload: Record<string, unknown> = {};
  if (existsSync(STATE_PATH)) {
    try {
      const loaded = JSON.parse(readFileSync(STATE_PATH, "utf-8")) as Record<string, unknown>;
      if (loaded && typeof loaded === "object") {
        payload = loaded;
      }
    } catch {
      payload = {};
    }
  }
  payload.preferred_ui = ui;
  writeFileSync(STATE_PATH, `${JSON.stringify(payload, null, 2)}\n`, "utf-8");
}

function trayIcon() {
  return loadAppIcon(32);
}

function logWindowsIconProvenanceOnce(): void {
  if (process.platform !== "win32" || process.env.MY_AGENT_ICON_DEBUG !== "1") return;
  const runtime = describeAppIconResolution();
  console.log(
    `[icon] runtime tray/window: ${runtime.basename ?? "missing"} `
    + `(candidate #${runtime.candidateIndex}, sha256=${runtime.sha256 ?? "n/a"})`,
  );
}

function buildTray(): void {
  if (tray) return;
  logWindowsIconProvenanceOnce();
  tray = new Tray(trayIcon());
  tray.setToolTip("my-agent");
  const menu = Menu.buildFromTemplate([
    { label: "打开工作台", click: () => void openWorkbenchWindow() },
    { type: "separator" },
    { label: "改用终端 (CLI)", click: () => void switchToCli() },
    { type: "separator" },
    {
      label: "退出",
      click: () => {
        void requestAppQuit();
      },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on("double-click", () => void openWorkbenchWindow());
}

function lockUiLabel(ui: string): string {
  if (ui === "cli") return "CLI REPL";
  if (ui === "terminal") return "Terminal 狂野模式";
  return "Electron 桌面";
}

function closeSidecarNativeApplyTransport(owner?: ChildProcess): void {
  if (owner && sidecarNativeApplyOwner !== owner) return;
  const transport = sidecarNativeApplyTransport;
  sidecarNativeApplyTransport = null;
  sidecarNativeApplyOwner = null;
  if (transport) void transport.close();
}

function startSidecar(root: string = activeSidecarRoot, evolutionBootstrap?: EvolutionSidecarBootstrap): Promise<SidecarStartResult> {
  return new Promise((resolve, reject) => {
    void (async () => {
    if (sealedChatH1Fixture && (!evolutionTestHostContext || path.resolve(root) !== evolutionTestHostContext.app_root)) throw Error("sealed chat H1 sidecar root is not the sealed host app");
    const selectedBootstrap = evolutionBootstrap ?? evolutionSupervisorHost?.getSidecarBootstrap(root) ?? undefined;
    if (selectedBootstrap) evolutionSidecarBootstraps.register(root, selectedBootstrap);
    const privateFrame = selectedBootstrap ? evolutionSidecarBootstraps.forRoot(root) : null;
    const privateLaunch = sidecarBootstrapLaunch(privateFrame);
    if (sealedChatH1Fixture && (!selectedBootstrap || privateLaunch.privateInput === null)) throw Error("sealed chat H1 requires its private sidecar bootstrap");
    const script = sealedChatH1Fixture ? path.join(evolutionTestHostContext!.app_root, "agent-core", "server.py") : path.join(oneClickChildRoot ? DESKTOP_SOURCE_ROOT : root, "agent-core", fixedHostContext ? "fixed_host_entry.py" : "server.py");
    if(fixedHostContext && selectedBootstrap) throw Error("fixed E0 layout cannot be mixed with evolution test bootstrap");
    const fixedFrame=fixedHostContext?.sidecarLayoutFrame();
    const staticAstRequested = process.env.MY_AGENT_EXPERIMENTAL_SELF_EVOLUTION_STATIC_AST === "1";
    const nativeApprovalRequested = process.env.MY_AGENT_SELF_EVOLUTION_NATIVE_APPROVAL === "1";
    const args = fixedHostContext ? ["-I","-B","-S",script,"--port","0"] : [script, "--port", staticAstRequested ? "0" : String(DEFAULT_WS_PORT), ...privateLaunch.args, "--enable-approval-control"];
    if (oneClickChildRoot) args.push("--self-evolution-auto-stable-launcher");
    const experimentProfileOptIn = validateSelfEvolutionLaunchOptIn({
      platform: process.platform,
      staticAstEnabled: staticAstRequested,
      nativeApprovalEnabled: nativeApprovalRequested,
      packaged: app.isPackaged,
      fixedHost: Boolean(fixedHostContext),
      testHost: Boolean(evolutionTestHostContext || sealedChatH1Fixture),
    });
    const configuredTarget = experimentProfileOptIn ? resolveSelfEvolutionDisposableTarget(root, process.env.MY_AGENT_SELF_EVOLUTION_EXPERIMENT_TARGET_ROOT) : undefined;
    let nativeApproval: { url: string; token: string } | undefined;
    if (experimentProfileOptIn && !configuredTarget) throw new Error("experimental self-evolution disposable target is unavailable");
    if (experimentProfileOptIn && configuredTarget) {
      const sourceRoot = realpathSync.native(path.resolve(root));
      const targetRoot = realpathSync.native(path.resolve(configuredTarget));
      const protectedRoots = [
        AGENT_ROOT, DATA_ROOT, app.getPath("userData"), app.getPath("temp"),
        resolveSelfEvolutionGitCommonRoot(sourceRoot),
        process.env.MY_AGENT_STABLE_ROOT, process.env.MY_AGENT_STABLE_REPOSITORY,
        process.env.MY_AGENT_RUNTIME_ROOT, process.env.MY_AGENT_SELF_EVOLUTION_STORAGE_ROOT,
        process.env.MY_AGENT_SELF_EVOLUTION_TRUST_ROOT,
      ].filter((value): value is string => typeof value === "string" && path.isAbsolute(value) && existsSync(value));
      validateSelfEvolutionDisposableTarget({ sourceRoot, targetRoot, excludedRoots: protectedRoots });
      args.push("--experimental-self-evolution-static-ast", "--self-evolution-disposable-target", targetRoot);
      if (process.env.MY_AGENT_SELF_EVOLUTION_ENROLL_TRUST_ROOT === "1") args.push("--self-evolution-enroll-trust-root");
      if (nativeApprovalRequested) {
        const token = randomBytes(32).toString("hex");
        const transport = await createSelfEvolutionNativeApplyTransport({
          token,
          expectedTargetRoot: targetRoot,
          getChildIdentity: () => sidecar,
          isChildCurrent: (child: unknown) => child !== null && child === sidecar && !(child as ChildProcess).killed && (child as ChildProcess).exitCode === null,
          getOfficialWindow: () => workbenchWindow && !workbenchWindow.isDestroyed() ? workbenchWindow : null,
          isOfficialWindowCurrent: (window: unknown) => window === workbenchWindow && !!window && !(window as BrowserWindow).isDestroyed()
            && rendererOrigin((window as BrowserWindow).webContents.getURL()) === expectedWorkbenchOrigin(),
          showNativeConfirmation: async (window: unknown, request: unknown) => {
            const parent = window as BrowserWindow;
            if (!sidecar || !workbenchWindow || parent !== workbenchWindow || parent.isDestroyed()) return false;
            const detail = buildSelfEvolutionNativeApplyDetail(request);
            if (detail === null) return false;
            const item = request as Record<string, unknown>;
            const approved = await showManagedConfirmDialog({
              parent,
              assetDir: path.join(AGENT_ROOT, "desktop", "electron"),
              title: "Confirm experimental selected-file application",
              message: `Review the complete Host-selected change list for task ${String(item.task_id)}. Every listed path and digest is shown in the scrollable review; this never approves the stable project.`,
              sections: [{ heading: "Exact request, identities, and complete selected-file list", body: detail, tone: "warn" }],
              confirmLabel: "Apply these selected files",
              cancelLabel: "Cancel",
              width: 980,
              height: 820,
            });
            return approved === true && parent === workbenchWindow && !parent.isDestroyed() && !!sidecar && sidecar.exitCode === null;
          },
        });
        sidecarNativeApplyTransport = transport;
        nativeApproval = { url: transport.url, token: transport.token };
      }
    }
    try {
      if (quitting) throw new Error("sidecar launch cancelled during desktop shutdown");
      const childEnv = fixedHostContext
        ? {...cleanHostEnvironment(),TEMP:path.join(fixedHostContext.profileRoot,"tmp"),TMP:path.join(fixedHostContext.profileRoot,"tmp")}
        : sidecarSpawnEnv(root, nativeApproval, experimentProfileOptIn);
      if (emergencyStopLatched) throw new Error("服务已紧急停止");
      const beforeSpawn = Date.now();
      sidecar = spawn(pythonCommand(root, privateLaunch.privateInput !== null), args, {
        cwd: sealedChatH1Fixture ? evolutionTestHostContext!.app_root : fixedHostContext?.binding.instance_root ?? root,
        stdio: [oneClickChildRoot || fixedHostContext ? "pipe" : privateLaunch.stdin, "pipe", "pipe"],
        env: childEnv,
        windowsHide:true, shell:false,
      });
      rememberAgentChild(sidecar, beforeSpawn);
      sidecarEnvironment = childEnv;
      sidecarApprovalRememberEligible = !staticAstRequested && !nativeApprovalRequested && !selectedBootstrap && privateLaunch.privateInput === null;
    } catch (error) {
      closeSidecarNativeApplyTransport();
      throw error;
    }

    sidecarProcessRoot = root;
    const proc = sidecar;
    if (sidecarNativeApplyTransport) sidecarNativeApplyOwner = proc;
    const settledRef = { value: false };

    let settled = false;
    const timeout = setTimeout(() => {
      if (!settled) {
        settled = true;
        settledRef.value = true;
        if (sidecar === proc && !oneClickChildRoot) { sidecar = null; sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false; }
        closeSidecarNativeApplyTransport(proc);
        if (oneClickChildRoot) void stopOneClickSidecarProcess(proc);
        else { try { proc.kill(); } catch { /* best effort after startup timeout */ } }
        reject(new Error("sidecar ready timeout"));
      }
    }, SIDECAR_READY_TIMEOUT_MS);

    const handlePayload = (payload: Record<string, unknown>) => {
      if (payload.error === "lock_conflict") {
        closeSidecarNativeApplyTransport(proc);
        if (oneClickChildRoot) void stopOneClickSidecarProcess(proc);
        else { try { proc.kill(); } catch { /* startup lock conflict is terminal */ } }
        if (!settled) {
          settled = true;
          settledRef.value = true;
          clearTimeout(timeout);
          const lock = payload.lock;
          if (lock && typeof lock === "object") {
            resolve({ ok: false, lockConflict: lock as LockHolder });
          } else {
            resolve({
              ok: false,
              message: typeof payload.message === "string" ? payload.message : "lock_conflict",
            });
          }
        }
        return;
      }
      if (payload.ready === true && typeof payload.port === "number" && !settled) {
        const readyPort = payload.port;
        void (async () => {
          const control = parseApprovalControlBootstrap(payload);
          approvalControl = control;
          sidecarOwned = true;
          if (control && rememberEligibleForRoot(root, proc)) await restoreRememberedApprovalMode(root, proc, control);
          if (settled || quitting || sidecar !== proc || proc.exitCode !== null) return;
          settled = true;
          settledRef.value = true;
          clearTimeout(timeout);
          const host = typeof payload.host === "string" ? payload.host : "127.0.0.1";
          const autoToken = operatorTokenForReadyPayload(payload, root, sidecarOwned);
          sidecarInfo = { host, port: readyPort };
          sidecarAutoToken = autoToken;
          resolve({ ok: true, ...sidecarInfo });
        })().catch((error) => {
          if (!settled) {
            settled = true;
            settledRef.value = true;
            clearTimeout(timeout);
            if (sidecar === proc) { sidecar = null; sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false; }
            closeSidecarNativeApplyTransport(proc);
            try { proc.kill(); } catch { /* best effort after approval restore failure */ }
            reject(error);
          }
        });
      }
    };

    proc.stdout?.on("data", (chunk: Buffer) => {
      const line = chunk.toString("utf-8").trim();
      for (const part of line.split("\n")) {
        if (!part.trim()) continue;
        try {
          handlePayload(JSON.parse(part) as Record<string, unknown>);
        } catch {
          // ignore non-JSON stdout
        }
      }
    });

    proc.stderr?.on("data", (chunk: Buffer) => {
      console.error("[sidecar]", chunk.toString("utf-8"));
    });

    proc.on("error", (err) => {
      if (sidecar === proc) { sidecar = null; sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false; }
      closeSidecarNativeApplyTransport(proc);
      if (!settled) {
        settled = true;
        settledRef.value = true;
        clearTimeout(timeout);
        reject(err);
      }
    });

    proc.on("exit", (code) => {
      const wasReady = sidecarInfo !== null && sidecar === proc;
      if (sidecar === proc) {
        sidecar = null;
        sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false;
        sidecarInfo = null;
        sidecarAutoToken = undefined;
        approvalControl = null;
      }
      closeSidecarNativeApplyTransport(proc);

      if (!settled) {
        settled = true;
        settledRef.value = true;
        clearTimeout(timeout);
        if (code === 2) {
          resolve({ ok: false, message: "interface lock held by another UI" });
        } else {
          reject(new Error(`sidecar exited before ready (code ${code})`));
        }
        return;
      }

      if (!quitting && wasReady) {
        void restartSidecarAfterCrash();
      }
    });

    const privateInput = fixedFrame ?? privateLaunch.privateInput;
    if (privateInput) {
      const input = proc.stdin;
      const failBootstrapDelivery = () => {
        if (settled) {
          if (oneClickChildRoot) void stopOneClickSidecarProcess(proc);
          else { try { proc.kill(); } catch { /* do not keep a sidecar with unknown bootstrap state */ } }
          return;
        }
        settled = true;
        settledRef.value = true;
        clearTimeout(timeout);
        if (oneClickChildRoot) void stopOneClickSidecarProcess(proc);
        else { try { proc.kill(); } catch { /* startup failure remains explicit */ } }
        reject(new Error("sidecar private bootstrap delivery failed"));
      };
      if (!input) {
        failBootstrapDelivery();
      } else {
        input.once("error", failBootstrapDelivery);
        try {
          if (oneClickChildRoot) input.write(privateInput);
          else input.end(privateInput);
        } catch { failBootstrapDelivery(); }
      }
    }
    })().catch(reject);
  });
}

type CandidateSidecar = {
  proc: ChildProcess;
  info: { host: string; port: number };
};

function stopCandidateSidecar(candidate: CandidateSidecar, root: string): void {
  if (!candidate.proc.killed) {
    try {
      candidate.proc.kill();
    } catch {
      // best effort
    }
  }
  const lockPath = path.join(root, "data", "sessions", ".interface.lock");
  if (!fixedHostContext && existsSync(lockPath)) {
    try {
      unlinkSync(lockPath);
    } catch {
      // best effort
    }
  }
}

function startCandidateSidecar(root: string, port: number): Promise<CandidateSidecar> {
  return new Promise((resolve, reject) => {
    const script = path.join(root, "agent-core", "server.py");
    const proc = spawn(pythonCommand(root), [script, "--port", String(port)], {
      cwd: root,
      stdio: ["ignore", "pipe", "pipe"],
      env: sidecarSpawnEnv(root),
    });
    let settled = false;
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      try { proc.kill(); } catch { /* best effort */ }
      reject(new Error("candidate sidecar ready timeout"));
    }, SIDECAR_READY_TIMEOUT_MS);
    const onPayload = (payload: Record<string, unknown>) => {
      if (settled) return;
      if (payload.error === "lock_conflict") {
        settled = true;
        clearTimeout(timeout);
        try { proc.kill(); } catch { /* best effort */ }
        reject(new Error("candidate sidecar interface lock conflict"));
        return;
      }
      if (payload.ready === true && typeof payload.port === "number") {
        settled = true;
        clearTimeout(timeout);
        resolve({
          proc,
          info: {
            host: typeof payload.host === "string" ? payload.host : "127.0.0.1",
            port: payload.port,
          },
        });
      }
    };
    proc.stdout?.on("data", (chunk: Buffer) => {
      for (const line of chunk.toString("utf-8").split("\n")) {
        if (!line.trim()) continue;
        try { onPayload(JSON.parse(line) as Record<string, unknown>); } catch { /* ignore non-json */ }
      }
    });
    proc.stderr?.on("data", (chunk: Buffer) => console.error("[candidate-sidecar]", chunk.toString("utf-8")));
    proc.on("error", (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(error);
    });
    proc.on("exit", (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error(`candidate sidecar exited before ready (code ${code})`));
    });
  });
}

async function switchSidecarCandidate(rawRoot: unknown): Promise<Record<string, unknown>> {
  if (oneClickChildRoot || autoEvolutionLauncher.active) return { ok: false, state: "blocked", error: "自动改造实验窗口运行期间不能切换后端。" };
  if (sealedChatH1Fixture) return { ok: false, state: "blocked", recovered: false, error: "sealed chat H1 disables candidate sidecar switching" };
  if(fixedHostContext || adoptionInProgress) return {ok:false,state:"blocked",error:"固定控制入口不支持旧候选直接替换 sidecar；采用中也不切换。"};
  if (typeof rawRoot !== "string" || !rawRoot.trim()) {
    return { ok: false, state: "blocked", recovered: false, error: "candidate root is required" };
  }
  const candidateRoot = path.resolve(rawRoot);
  const allowedRoot = path.resolve(AGENT_ROOT);
  const relative = path.relative(allowedRoot, candidateRoot);
  if (relative.startsWith("..") || path.isAbsolute(relative)) {
    return { ok: false, state: "blocked", recovered: false, error: "candidate root must be under the Agent root" };
  }
  if (!sidecarOwned || !sidecarInfo) {
    return { ok: false, state: "blocked", recovered: false, error: "current Electron sidecar is not owned" };
  }
  let candidate: CandidateSidecar | null = null;
  sidecarCandidateSwitching = true;
  try {
    const result = await sidecarSupervisor.switchCandidate({
    startCandidate: async () => {
      candidate = await startCandidateSidecar(candidateRoot, 0);
      return { ok: true, ...candidate.info };
    },
    healthCandidate: async (info) => {
      return await waitForPortOpen(info.host, info.port, PORT_WAIT_MS);
    },
    stopCandidate: async () => {
      if (candidate) stopCandidateSidecar(candidate, candidateRoot);
    },
    stopCurrent: async () => {
      const currentPort = sidecarInfo?.port;
      stopSidecar();
      if (currentPort) {
        await waitForPortClosed("127.0.0.1", currentPort, PORT_WAIT_MS);
      }
    },
    promoteCandidate: async () => {
      if (!candidate) {
        return { ok: false, message: "candidate process is missing" };
      }
      return promoteCandidateWithRestart({
        candidateRoot,
        candidate,
        stopCandidate: async (readyCandidate, root) => {
          stopCandidateSidecar(readyCandidate, root);
        },
        startPromoted: async (root) => {
          activeSidecarRoot = root;
          return startSidecar(root);
        },
      });
    },
    recoverCurrent: async () => {
      activeSidecarRoot = AGENT_ROOT;
      return await startSidecar(AGENT_ROOT);
    },
  });
    return { ...result, candidateRoot };
  } finally {
    sidecarCandidateSwitching = false;
  }
}

async function ensureSidecar(): Promise<void> {
  if (emergencyStopLatched) throw new Error("Agent sidecar emergency stop is latched; explicit resume is required");
  const experimentalProfileRequested = process.env.MY_AGENT_EXPERIMENTAL_SELF_EVOLUTION_STATIC_AST === "1"
    || process.env.MY_AGENT_SELF_EVOLUTION_NATIVE_APPROVAL === "1";
  if (!experimentalProfileRequested && DEFAULT_WS_PORT !== 0 && !sidecarOwned && (await waitForPortOpen("127.0.0.1", DEFAULT_WS_PORT))) {
    console.log(`[sidecar] reusing listener on 127.0.0.1:${DEFAULT_WS_PORT}`);
    sidecarInfo = { host: "127.0.0.1", port: DEFAULT_WS_PORT };
    approvalControl = null;
    setPreferredUi("electron");
    return;
  }

  let result = await startSidecar();
  let autoRetry = true;
  while (!result.ok && result.lockConflict) {
    if (oneClickChildRoot) throw new Error(ONE_CLICK_FAILURES.occupied);
    const { ui, pid } = result.lockConflict;
    const released = autoRetry && ui === "electron" && await waitForLockRelease(pid, holderAlive, sleep, () => quitting);
    autoRetry = false;
    if (quitting) return;
    if (!released) {
      await dismissOpeningSplash();
      const answer = await dialog.showMessageBox({
        type: "warning", title: "会话暂时无法打开",
        message: `上次检查时，${lockUiLabel(ui)} 占用了会话（PID ${pid}）`,
        detail: "如果刚关闭了上一个窗口，请稍等几秒后重试。重试只会重新检查，不会强制结束其他会话。",
        buttons: ["重新检查", "退出"], defaultId: 0, cancelId: 1,
      });
      if (answer.response !== 0 || quitting) {
        quitting = true;
        finalizeAppExit();
        return;
      }
    }
    result = await startSidecar();
  }
  if (!result.ok) {
    throw new Error(result.message ?? "Failed to start Python sidecar");
  }
  setPreferredUi("electron");
}

function stopOneClickSidecarProcess(child: ChildProcess): Promise<SidecarShutdownOutcome> {
  return stopAutoEvolutionSidecarGracefully(child, AUTO_SIDECAR_SHUTDOWN_GRACE_MS, 3_000);
}

function reportSidecarShutdownOutcome(outcome: SidecarShutdownOutcome | { status: "not-running" }): void {
  if (outcome.status === "unknown") console.error("[sidecar] shutdown state is unknown after bounded EOF and termination waits");
  else if (outcome.status === "exited" && outcome.forced) console.error("[sidecar] process exited only after forced termination; interface-lock cleanup is unconfirmed");
}

async function stopOneClickSidecarGracefully(): Promise<SidecarShutdownOutcome | { status: "not-running" }> {
  if (!oneClickChildRoot || !sidecar) return { status: "not-running" };
  const child = sidecar;
  closeSidecarNativeApplyTransport(child);
  const outcome = await stopOneClickSidecarProcess(child);
  if (sidecar === child) {
    sidecar = null;
    sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false;
    sidecarInfo = null;
    sidecarAutoToken = undefined;
    sidecarOwned = false;
    approvalControl = null;
  }
  reportSidecarShutdownOutcome(outcome);
  return outcome;
}

function stopSidecar(): void {
  closeSidecarNativeApplyTransport();
  if (sidecar && !sidecar.killed) {
    try {
      sidecar.kill();
    } catch {
      // process may already be gone
    }
  }
  // On Windows, ChildProcess.kill() uses TerminateProcess which skips Python's
  // atexit handlers, so the .interface.lock file is never cleaned up.  Remove it
  // here so the next launch doesn't see a stale "session occupied" lock.
  const lockPath = path.join(DATA_ROOT, "sessions", ".interface.lock");
  if (!oneClickChildRoot && existsSync(lockPath)) {
    try {
      unlinkSync(lockPath);
    } catch {
      // best-effort
    }
  }
  sidecar = null;
  sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false;
  sidecarInfo = null;
  sidecarAutoToken = undefined;
  sidecarOwned = false;
}

function legacySandboxLaneAllowed(): boolean {
  // Unpackaged dev desktop can always start the experiment sidecar.
  // Requiring VITE_DEV_SERVER_URL made 开实验会话 die whenever that env var was missing.
  return !fixedHostContext && !evolutionTestHostContext && !evolutionTestHostContextError
    && !app.isPackaged && !oneClickChildRoot && !autoEvolutionLauncher.active;
}

const legacySandboxLane = createLegacySandboxLane({
  agentRoot: AGENT_ROOT,
  allowed: legacySandboxLaneAllowed,
  primary: () => ({ root: activeSidecarRoot, owned: sidecarOwned, running: Boolean(sidecar && !sidecar.killed), info: sidecarInfo }),
  spawn: (root) => spawn(pythonCommand(root), [path.join(root, "agent-core", "server.py"), "--port", "0"], {
    cwd: root, stdio: ["ignore", "pipe", "pipe"],
    env: { ...sidecarSpawnEnv(root), MY_AGENT_SANDBOX_ROOT: root }, windowsHide: true, shell: false,
  }),
  readyTimeoutMs: SIDECAR_READY_TIMEOUT_MS,
  onStderr: (chunk) => console.error("[sandbox-sidecar]", chunk.toString("utf8")),
});
function stopSandboxSidecar(): void { legacySandboxLane.stop(); }
function ensureSandboxSidecar() { return legacySandboxLane.ensure(); }
async function isAgentBusy(): Promise<boolean> {
  if (!workbenchWindow || workbenchWindow.isDestroyed()) {
    return false;
  }
  return workbenchWindow.webContents
    .executeJavaScript("Boolean(window.__myAgentIsBusy?.())", true)
    .catch(() => false);
}

async function requestAppQuit(): Promise<void> {
  if(adoptionInProgress){await dialog.showMessageBox({type:"warning",message:"源码采用正在进行，请等待完成或查看恢复状态后退出。",buttons:["继续等待"]});return;}
  if (quitting || quitInProgress) {
    return;
  }
  quitInProgress = true;
  try {
    const busy = await isAgentBusy();
    if (busy) {
      const parent =
        workbenchWindow && !workbenchWindow.isDestroyed() ? workbenchWindow : undefined;
      const { response } = await dialog.showMessageBox({
        type: "warning",
        title: "my-agent",
        message: "助手仍在执行任务",
        detail: "现在退出将中断当前轮次，未完成的工具调用和回复可能丢失。",
        buttons: ["仍要退出", "继续等待"],
        defaultId: 1,
        cancelId: 1,
        ...(parent ? { parent } : {}),
      });
      if (response !== 0) {
        return;
      }
    }
    await performAppQuit();
  } finally {
    quitInProgress = false;
  }
}

async function performAppQuit(): Promise<void> {
  if (quitting) {
    return;
  }
  quitting = true;
  autoEvolutionQuitPending = true;
  autoEvolutionQuitAttempted = true;
  const initialWindow = workbenchWindow;
  if (oneClickChildRoot && initialWindow && !initialWindow.isDestroyed()) {
    initialWindow.removeAllListeners("close");
    initialWindow.close();
  }
  const launcherOutcome = await autoEvolutionLauncher.close();
  if (launcherOutcome.status === "unknown") console.error("[evolution] child Electron shutdown state is unknown after bounded waits");
  await stopOneClickSidecarGracefully();
  globalShortcut.unregisterAll();
  if (tray) {
    tray.destroy();
    tray = null;
  }
  stopSidecar();
  try {
    await closeEvolutionSupervisorHost();
  } catch (error) {
    console.error("[evolution] supervisor shutdown failed:", error);
  }
  try {
    await closeEvolutionTestRendererServer();
  } catch (error) {
    console.error("[evolution] renderer server shutdown failed:", error);
  }
  if (workbenchWindow && !workbenchWindow.isDestroyed()) {
    workbenchWindow.removeAllListeners("close");
    workbenchWindow.close();
  }
  workbenchWindow = null;
  autoEvolutionQuitPending = false;
  finalizeAppExit();
}

async function restartSidecarAfterCrash(): Promise<void> {
  if (emergencyStopLatched) return;
  if (oneClickChildRoot) { app.quit(); return; }
  if(fixedHostContext){console.error("[fixed-host] owned sidecar exited; automatic restart is disabled");app.exit(2);return;}
  if (quitting || sidecarRestarting) {
    return;
  }
  sidecarRestarting = true;
  try {
    console.error("[sidecar] session backend stopped unexpectedly; restarting…");
    const result = await sidecarSupervisor.restart({
      stop: stopSidecar,
      start: async () => {
        await ensureSidecar();
        return sidecarInfo
          ? { ok: true, ...sidecarInfo }
          : { ok: false, message: "sidecar did not become ready" };
      },
    });
    if (!result.ok) {
      throw new Error(result.error ?? "sidecar restart failed");
    }
  } catch (err) {
    console.error("[sidecar] restart failed:", err);
    await dialog.showMessageBox({
      type: "error",
      title: "my-agent",
      message: "Python 会话后端已退出",
      detail: err instanceof Error ? err.message : String(err),
    });
  } finally {
    sidecarRestarting = false;
  }
}

function preloadPath(): string {
  const js = path.join(__dirname, "preload.js");
  const mjs = path.join(__dirname, "preload.mjs");
  if (existsSync(js)) return js;
  if (existsSync(mjs)) return mjs;
  return js;
}

function windowBackground(): string {
  return "#F6F3ED";
}

function applyApplicationMenu(): void {
  if (process.platform === "darwin") {
    Menu.setApplicationMenu(
      Menu.buildFromTemplate([
        {
          label: app.name,
          submenu: [{ role: "quit", label: `退出 ${app.name}` }],
        },
      ]),
    );
    return;
  }
  Menu.setApplicationMenu(null);
}

function rendererOrigin(url: string): string {
  try {
    const parsed = new URL(url);
    if(parsed.protocol === "file:"){parsed.search="";parsed.hash="";return parsed.href;}
    return parsed.origin;
  } catch {
    return "";
  }
}

function expectedWorkbenchOrigin(): string {
  if (oneClickChildRoot && oneClickDevBase) return rendererOrigin(oneClickDevBase);
  if(fixedHostContext) return pathToFileURL(path.join(__dirname,"../dist","index.html")).href;
  if (evolutionTestRendererServer) return rendererOrigin(evolutionTestRendererServer.origin);
  if (process.env.VITE_DEV_SERVER_URL) return rendererOrigin(resolveShellMainDevUrl() || defaultShellMainDevBase());
  return pathToFileURL(path.join(__dirname, "../dist", "index.html")).href;
}

function evolutionIpcAdapter(): EvolutionIpcAdapter {
  return {
    handle(channel, handler) {
      ipcMain.handle(channel, (event, payload) => {
        const frame = event.senderFrame;
        const mapped: EvolutionIpcEvent = {
          senderId: event.sender.id,
          isMainFrame: Boolean(frame && frame === event.sender.mainFrame),
          origin: frame ? rendererOrigin(frame.url) : "",
        };
        return handler(mapped, payload);
      });
    },
    removeHandler(channel) { ipcMain.removeHandler(channel); },
  };
}

function sendSessionControl(win: BrowserWindow | null, action: "suspend" | "resume"): void {
  if (!win || win.isDestroyed()) return;
  win.webContents.send("session:control", action);
}

function readPersistedShellRendererUrl(): string | null {
  if (!existsSync(STATE_PATH)) return null;
  try {
    const loaded = JSON.parse(readFileSync(STATE_PATH, "utf-8")) as Record<string, unknown>;
    const raw = typeof loaded.desktop_shell_renderer_url === "string" ? loaded.desktop_shell_renderer_url : "";
    const normalized = normalizeShellDevPreviewBase(raw);
    if (!normalized || !isAllowedShellRendererPromotion(normalized)) return null;
    return normalized;
  } catch {
    return null;
  }
}

function persistShellRendererUrl(url: string): void {
  const normalized = normalizeShellDevPreviewBase(url);
  if (!normalized || !isAllowedShellRendererPromotion(normalized)) return;
  let payload: Record<string, unknown> = {};
  if (existsSync(STATE_PATH)) {
    try {
      const loaded = JSON.parse(readFileSync(STATE_PATH, "utf-8")) as Record<string, unknown>;
      if (loaded && typeof loaded === "object") payload = loaded;
    } catch {
      payload = {};
    }
  }
  payload.desktop_shell_renderer_url = normalized;
  writeFileSync(STATE_PATH, `${JSON.stringify(payload, null, 2)}\n`, "utf-8");
}

function resolveShellMainDevUrl(): string {
  if(fixedHostContext) return "";
  if (optedInCanonicalSandboxDev) return defaultShellMainDevBase();
  if (process.env.VITE_DEV_SERVER_URL) {
    return readPersistedShellRendererUrl() || defaultShellMainDevBase();
  }
  return "";
}

async function loadRenderer(win: BrowserWindow): Promise<void> {
  if (oneClickChildRoot && oneClickDevBase) { await win.loadURL(oneClickDevBase); return; }
  if(fixedHostContext){fixedHostContext.revalidate();await win.loadFile(path.join(__dirname,"../dist","index.html"));return;}
  if (evolutionTestRendererServer) {
    await win.loadURL(evolutionTestRendererServer.indexUrl);
    return;
  }
  if (process.env.VITE_DEV_SERVER_URL) {
    await loadLegacyWorkbenchUrl(win, resolveShellMainDevUrl() || defaultShellMainDevBase());
    return;
  }
  await win.loadFile(path.join(__dirname, "../dist", "index.html"));
}

async function loadLegacyWorkbenchUrl(win: BrowserWindow, url: string): Promise<void> {
  const previous = legacySessionWorkbenchOrigin, origin = rendererOrigin(url);
  legacySessionWorkbenchOrigin = origin;
  try { await win.loadURL(url); }
  catch (error) { if (legacySessionWorkbenchOrigin === origin) legacySessionWorkbenchOrigin = previous; throw error; }
}

function isAppOwnedUrl(url: string): boolean {
  const text = url.trim();
  if (!text || text === "about:blank") return true;
  if (evolutionTestRendererServer) {
    try { return new URL(text).origin === evolutionTestRendererServer.origin; }
    catch { return false; }
  }
  if (text.startsWith("file:")) return fixedHostContext ? rendererOrigin(text)===expectedWorkbenchOrigin() : true;
  if(fixedHostContext) return false;
  const dev = process.env.VITE_DEV_SERVER_URL;
  if (dev && text.startsWith(dev)) return true;
  return false;
}

/** Chat markdown links must not navigate the workbench (white-screen / ERR_CONNECTION_REFUSED). */
function wireExternalNavigation(win: BrowserWindow): void {
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (!isAppOwnedUrl(url)) {
      void shell.openExternal(url);
      return { action: "deny" };
    }
    return { action: "allow" };
  });
  win.webContents.on("will-navigate", (event, url) => {
    if (isAppOwnedUrl(url)) return;
    event.preventDefault();
    void shell.openExternal(url);
  });
}


function wireShellDevPreviewNavigation(view: WebContentsView, baseUrl: string): void {
  const base = normalizeShellDevPreviewBase(baseUrl) || defaultShellDevPreviewBase();
  shellDevPreviewBaseUrl = base;
  view.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedShellDevPreviewNavigation(url, base)) {
      void view.webContents.loadURL(url).catch((error) => console.warn("[shell-dev] navigation failed:", error));
    } else if (/^https?:\/\//i.test(url)) {
      void shell.openExternal(url);
    }
    return { action: "deny" };
  });
  const guard = (event: Electron.Event, url: string): void => {
    if (isAllowedShellDevPreviewNavigation(url, base)) return;
    event.preventDefault();
    if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
  };
  view.webContents.on("will-navigate", guard);
  view.webContents.on("will-redirect", guard);
}

function wireBilibiliViewNavigation(view: WebContentsView): void {
  view.webContents.setWindowOpenHandler(({ url }) => {
    if (isOfficialBilibiliUrl(url)) {
      void view.webContents.loadURL(url).catch((error) => console.warn("[music] Bilibili navigation failed:", error));
    } else if (/^https?:\/\//i.test(url)) {
      void shell.openExternal(url);
    }
    return { action: "deny" };
  });
  const keepOfficialPage = (event: Electron.Event, url: string): void => {
    if (isOfficialBilibiliUrl(url)) return;
    event.preventDefault();
    if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
  };
  view.webContents.on("will-navigate", keepOfficialPage);
  view.webContents.on("will-redirect", keepOfficialPage);
}

function boundedMusicViewRect(raw: unknown): MusicViewBounds | null {
  if (!workbenchWindow || workbenchWindow.isDestroyed()) return null;
  const [width, height] = workbenchWindow.getContentSize();
  return clampMusicViewBounds(raw, { width, height });
}

let oneClickRendererMounted = false;

function waitForOneClickRendererMount(win: BrowserWindow): Promise<void> {
  return new Promise((resolve, reject) => {
    const contents = win.webContents;
    let settled = false;
    let failed = false;
    const timer = setTimeout(() => fail(new Error("renderer mount timeout")), SIDECAR_READY_TIMEOUT_MS + 15_000);
    const cleanupStatus = () => ipcMain.off("self-evolution-auto:renderer-status", onStatus);
    const fail = (error: Error) => {
      if (failed || quitting) return;
      failed = true;
      clearTimeout(timer);
      cleanupStatus();
      if (!settled) {
        settled = true;
        reject(error);
      } else {
        void performAppQuit();
      }
    };
    const onStatus = (event: Electron.IpcMainEvent, status: unknown) => {
      if (event.sender !== contents || !event.senderFrame || event.senderFrame !== event.sender.mainFrame
          || rendererOrigin(event.senderFrame.url) !== (oneClickDevBase ? rendererOrigin(oneClickDevBase) : "")) return;
      if (status === "failed") { fail(new Error("renderer boot failed")); return; }
      if (status !== "ready") return;
      oneClickRendererMounted = true;
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        resolve();
      }
    };
    ipcMain.on("self-evolution-auto:renderer-status", onStatus);
    contents.once("render-process-gone", () => fail(new Error("renderer process exited")));
    contents.on("preload-error", () => fail(new Error("renderer preload failed")));
    contents.on("did-fail-load", (_event, errorCode, _description, _url, isMainFrame) => {
      if (isMainFrame && errorCode !== -3) fail(new Error("renderer navigation failed"));
    });
    contents.once("destroyed", () => fail(new Error("renderer webContents destroyed")));
  });
}

async function showAndFocusOneClickWindow(): Promise<boolean> {
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const win = workbenchWindow;
    if (!oneClickRendererMounted || !win || win.isDestroyed() || win.webContents.isDestroyed() || win.webContents.isCrashed()) return false;
    try {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    } catch { /* bounded retry below */ }
    await new Promise((resolve) => setTimeout(resolve, 100));
    if (!win.isDestroyed() && !win.webContents.isCrashed() && win.isVisible() && !win.isMinimized()) return true;
  }
  return false;
}

async function createWorkbenchWindow(): Promise<void> {
  if (workbenchWindow && !workbenchWindow.isDestroyed()) {
    return;
  }

  workbenchInstance.windowUnavailable();
  const windowIcon = loadAppIcon(256);
  const { width, height } = workbenchDefaultWindowSize(screen.getPrimaryDisplay().workAreaSize);
  workbenchWindow = new BrowserWindow({
    width,
    height,
    minWidth: 640,
    minHeight: 480,
    title: oneClickChildRoot ? "my-agent · 自动改造实验区" : "my-agent",
    ...(process.platform === "win32" ? {
      titleBarStyle: "hidden" as const,
      titleBarOverlay: { color: "#00000000", symbolColor: "#35566d", height: 40 },
    } : {}),
    show: false,
    autoHideMenuBar: true,
    backgroundColor: windowBackground(),
    icon: windowIcon.isEmpty() ? undefined : windowIcon,
    webPreferences: {
      preload: preloadPath(),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  removeEvolutionIpcHandlers?.();
  activeEvolutionConversationId = null;
  removeEvolutionIpcHandlers = bindEvolutionIpc({
    mainWindow: workbenchWindow.webContents,
    ipc: evolutionIpcAdapter(),
    trustedOrigin: expectedWorkbenchOrigin(),
    getConversationId: () => activeEvolutionConversationId,
    setConversationId: (conversationId) => { activeEvolutionConversationId = conversationId; },
    callHost: async (message) => {
      if (!evolutionSupervisorHost?.getSidecarBootstrap(activeSidecarRoot)) return { status: "disabled", message: "当前 sidecar 不是固定测试 Host" };
      if (!workbenchWindow || workbenchWindow.isDestroyed()) return { status: "disabled", message: "工作台窗口已关闭" };
      workbenchWindow.webContents.send("evolution:request", message);
      return { status: "queued" };
    },
  });

  if (oneClickChildRoot) workbenchWindow.on("page-title-updated", (event) => event.preventDefault());
  workbenchWindow.on("close", (event) => {
    if (quitting) return;
    event.preventDefault();
    if (oneClickChildRoot) { void requestAppQuit(); return; }
    sendSessionControl(workbenchWindow, "suspend");
    workbenchWindow?.hide();
    // Phase 34: hide to tray; do not bounce back to pet as default entry
  });

  oneClickRendererMounted = false;
  if (oneClickChildRoot) {
    const rendererMounted = waitForOneClickRendererMount(workbenchWindow);
    await Promise.all([loadRenderer(workbenchWindow), rendererMounted]);
  } else {
    await loadRenderer(workbenchWindow);
  }
  wireExternalNavigation(workbenchWindow);

  workbenchWindow.on("closed", () => {
    removeEvolutionIpcHandlers?.();
    removeEvolutionIpcHandlers = null;
    activeEvolutionConversationId = null;
    const bilibili = bilibiliSearchView;
    bilibiliSearchView = null;
    if (bilibili && !bilibili.webContents.isDestroyed()) bilibili.webContents.close();
    const shellDev = shellDevPreviewView;
    shellDevPreviewView = null;
    if (shellDev && !shellDev.webContents.isDestroyed()) shellDev.webContents.close();
    const popout = shellDevPopoutWindow;
    shellDevPopoutWindow = null;
    if (popout && !popout.isDestroyed()) popout.close();
    workbenchWindow = null;
    workbenchInstance.windowUnavailable();
  });
  workbenchInstance.windowReady();
}

async function openWorkbenchWindow(): Promise<void> {
  try {
    if (!sidecar || sidecar.killed || !sidecarInfo) {
      await ensureSidecar();
    }
    let workbenchNeedsResume = false;
    if (workbenchWindow && !workbenchWindow.isDestroyed() && !workbenchWindow.isVisible()) {
      workbenchNeedsResume = true;
    }
    await createWorkbenchWindow();
    if (workbenchNeedsResume) {
      sendSessionControl(workbenchWindow, "resume");
    }
    workbenchWindow?.show();
    workbenchWindow?.focus();
  } catch (err) {
    await dialog.showMessageBox({
      type: "error",
      title: "my-agent",
      message: "无法打开工作台",
      detail: err instanceof Error ? err.message : String(err),
    });
  }
}

async function switchToCli(): Promise<void> {
  if (oneClickChildRoot) return;
  if (sealedChatH1Fixture) { await dialog.showMessageBox({ type: "info", message: "ordinary-chat H1 disables CLI switching", buttons: ["知道了"] }); return; }
  if(fixedHostContext || adoptionInProgress){await dialog.showMessageBox({type:"info",message:"固定控制入口不从可变源码启动旧 CLI；采用期间也不切换。",buttons:["知道了"]});return;}
  const { response } = await dialog.showMessageBox({
    type: "question",
    title: "改用终端",
    message: "切换到终端 REPL？",
    detail: "桌面将释放会话锁并缩到托盘；请在终端中继续对话。",
    buttons: ["切换", "取消"],
    defaultId: 0,
    cancelId: 1,
  });
  if (response !== 0) {
    return;
  }

  setPreferredUi("cli");
  stopSidecar();

  const startBat = path.join(AGENT_ROOT, "scripts", "start.bat");
  if (process.platform === "win32") {
    spawn("cmd.exe", ["/c", "start", "cmd", "/k", startBat], {
      cwd: AGENT_ROOT,
      detached: true,
      stdio: "ignore",
    }).unref();
  } else {
    const term = process.env.SHELL || "/bin/bash";
    spawn(term, ["-lc", `cd "${AGENT_ROOT}" && python3 agent-core/main.py`], {
      detached: true,
      stdio: "ignore",
    }).unref();
  }

  workbenchWindow?.hide();
}

function registerShortcuts(): void {
  if (!globalShortcut.register(SHOW_SHORTCUT, () => void openWorkbenchWindow())) {
    console.warn(`Failed to register shortcut ${SHOW_SHORTCUT}`);
  }
}

function oneClickAutoAvailable(): boolean {
  return process.platform === "win32" && !app.isPackaged && !fixedHostContext && !evolutionTestHostContext
    && !evolutionTestLaunchIntent && !evolutionTestHostContextError && !oneClickChildRoot && Boolean(oneClickDevBase)
    && !(path.basename(DESKTOP_SOURCE_ROOT).toLowerCase() === "sandbox" && path.basename(path.dirname(DESKTOP_SOURCE_ROOT)).toLowerCase() === ".worktrees")
    && process.env.MY_AGENT_EXPERIMENTAL_SELF_EVOLUTION_STATIC_AST !== "1"
    && process.env.MY_AGENT_SELF_EVOLUTION_NATIVE_APPROVAL !== "1"
    && !process.env.MY_AGENT_SELF_EVOLUTION_AUTO_POLICY;
}

let sourceDraftOnly = oneClickChildRequested && process.env.MY_AGENT_SOURCE_DRAFT_ONLY === "1";
async function prepareOneClickAuto(signal: AbortSignal): Promise<void> {
  const registered = resolveRegisteredSandboxRoot(DESKTOP_SOURCE_ROOT);
  if (registered && (legacySandboxLane.active || samePath(activeSidecarRoot, registered))) {
    throw new Error("普通实验会话仍在运行。请退出该会话后从稳定桌面重试；不会中断现有工作。");
  }
  const systemRoot = process.env.SystemRoot || "C:\\Windows";
  const powershell = path.join(systemRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
  const script = path.join(DESKTOP_SOURCE_ROOT, "tools", "self-evolution-verifier", "prepare-one-click.ps1");
  const { response } = await dialog.showMessageBox({
    type: "question", title: "忆梦 · 自动改造", message: "从哪里开始改造？",
    detail: "源码副本：从当前磁盘源码开始，不需要 Docker。桌面 TS/CSS 改动可在本地检查并查看日夜截图。需要采用改动或撤回副本时，会先核对差异并请你单独确认。仍需连接模型。\n完整模式：检查 Docker 和验证镜像，提供定向测试及审阅合入。",
    buttons: ["源码副本", "完整模式", "取消"], defaultId: 0, cancelId: 2,
  });
  if (signal.aborted || response === 2) throw new Error("已取消启动，未更改源码。");
  sourceDraftOnly = response === 0;
  return new Promise((resolve, reject) => {
    const proc = spawn(powershell, ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, "-StableRoot", DESKTOP_SOURCE_ROOT, ...(sourceDraftOnly ? ["-SourceDraftOnly"] : [])], {
      cwd: DESKTOP_SOURCE_ROOT, stdio: ["ignore", "pipe", "pipe"], windowsHide: true, signal, timeout: 300_000,
    });
    let output = "";
    for (const stream of [proc.stdout, proc.stderr]) {
      stream.setEncoding("utf8");
      stream.on("data", (chunk: string) => { output = (output + chunk).slice(-8192); });
    }
    proc.once("error", () => reject(new Error("无法运行自动改造准备程序。")));
    proc.once("close", (code, terminationSignal) => {
      if (code === 0) { resolve(); return; }
      const reason = output.split(/\r?\n/).find((line) => line.startsWith("AUTO_SETUP_ERROR:"))?.slice(17).trim();
      reject(new Error(reason || (terminationSignal ? "准备实验区超时或已取消。" : "自动改造准备失败，请检查 Docker、实验区和模型配置。")));
    });
  });
}

function startOneClickAuto(): ChildProcess {
  const root = resolveRegisteredSandboxRoot(DESKTOP_SOURCE_ROOT);
  if (!root || samePath(root, DESKTOP_SOURCE_ROOT) || !oneClickDevBase) throw new Error("没有可用的受控实验区。");
  const env = buildSelfEvolutionSidecarEnvironment(process.env, root, undefined, true);
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.NODE_OPTIONS;
  env.MY_AGENT_ONE_CLICK_AUTO = "1";
  env.MY_AGENT_SOURCE_DRAFT_ONLY = sourceDraftOnly ? "1" : "0";
  env.VITE_DEV_SERVER_URL = oneClickDevBase;
  env.MY_AGENT_SELF_EVOLUTION_AUTO_POLICY = path.join(root, "data", "self-evolution-auto.policy.json");
  env.MY_AGENT_SELF_EVOLUTION_AUTO_TOKEN = randomBytes(32).toString("hex");
  env.MY_AGENT_WS_ALLOWED_ORIGINS = new URL(oneClickDevBase).origin;
  return spawn(process.execPath, [app.getAppPath(), "--disable-gpu"], oneClickChildSpawnOptions({
    cwd: path.join(DESKTOP_SOURCE_ROOT, "desktop"), env,
  }));
}

const autoEvolutionLauncher = createAutoEvolutionLauncher({
  prepare: prepareOneClickAuto,
  start: startOneClickAuto,
  readyMs: SIDECAR_READY_TIMEOUT_MS + 15_000,
  shutdownMs: AUTO_SIDECAR_SHUTDOWN_GRACE_MS + 5_000,
  killWaitMs: 3_000,
});
function oneClickAutoTrusted(event: IpcMainInvokeEvent): boolean {
  return oneClickAutoAvailable() && !!oneClickDevBase && assertShellDevWorkbenchSender(event, rendererOrigin(oneClickDevBase));
}
ipcMain.handle("self-evolution-auto:available", (event) => oneClickAutoTrusted(event));
ipcMain.handle("self-evolution-auto:launch", (event) => oneClickAutoTrusted(event) && !quitting && !adoptionInProgress
  ? autoEvolutionLauncher.launch()
  : { ok: false, message: "仅可从稳定开发桌面的可信主页面启动自动改造。" });

async function emergencyStopOwnedAgent(): Promise<{ status: "exited" | "not-running" | "unknown"; message?: string }> {
  if (emergencyStopInFlight) return emergencyStopInFlight;
  const child = sidecar;
  if (!child || !sidecarProcessRoot) return { status: "not-running" };
  emergencyStopLatched = true;
  closeSidecarNativeApplyTransport(child);
  emergencyStopInFlight = (async () => {
    const result = await stopOwnedAgentProcessTree(child);
    if (result.status === "exited") {
      if (sidecar === child) {
        sidecar = null; sidecarProcessRoot = null; sidecarEnvironment = null; sidecarApprovalRememberEligible = false;
        sidecarInfo = null; sidecarAutoToken = undefined; sidecarOwned = false; approvalControl = null;
      }
      return { status: "exited" as const };
    }
    if (result.status === "not-running") return { status: "not-running" as const };
    return { status: "unknown" as const, message: result.message };
  })().finally(() => { emergencyStopInFlight = null; });
  return emergencyStopInFlight;
}

async function resumeOwnedAgent(): Promise<{ status: "resumed" | "unknown"; message?: string }> {
  if (emergencyStopInFlight || sidecarRestarting || quitting || sidecarCandidateSwitching || adoptionInProgress) {
    return { status: "unknown", message: "服务仍在切换或停止中。" };
  }
  if (!emergencyStopLatched || sidecar || sidecarInfo) return { status: "unknown", message: "服务尚未确认退出，未重复启动。" };
  emergencyStopLatched = false;
  sidecarRestarting = true;
  try {
    await ensureSidecar();
    return sidecarInfo ? { status: "resumed" } : { status: "unknown", message: "Agent sidecar did not become ready" };
  } catch (error) {
    emergencyStopLatched = true;
    return { status: "unknown", message: error instanceof Error ? error.message : String(error) };
  } finally {
    sidecarRestarting = false;
  }
}

ipcMain.handle("agent-sidecar:emergency-stop", (event) => assertShellDevWorkbenchSender(event)
  ? emergencyStopOwnedAgent()
  : { status: "unknown", message: "Only the trusted workbench can stop the Agent sidecar" });
ipcMain.handle("agent-sidecar:resume", (event) => assertShellDevWorkbenchSender(event)
  ? resumeOwnedAgent()
  : { status: "unknown", message: "Only the trusted workbench can resume the Agent sidecar" });
ipcMain.handle("evolution-draft:open-latest-report", async (event) => {
  if (!assertShellDevWorkbenchSender(event) || !workbenchWindow || !sourceDraftOnly || !oneClickChildRoot) return { ok: false, message: "最近副本报告仅在专属源码副本模式的可信主窗口提供。" };
  try {
    const report = readLatestEvolutionDraftReport(DESKTOP_SOURCE_ROOT);
    if (!report) return { ok: false, message: "尚未找到完整且安全的源码副本改造报告。" };
    const reportWindow = new BrowserWindow({ width: 980, height: 780, minWidth: 640, minHeight: 480, title: "最近源码副本改造报告", parent: workbenchWindow, autoHideMenuBar: true, webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true } });
    reportWindow.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    reportWindow.webContents.on("will-navigate", navigationEvent => navigationEvent.preventDefault());
    // Two full-resolution images can exceed Chromium's data URL navigation limit.
    const file = path.join(app.getPath("temp"), `ym-preview-${randomBytes(16).toString("hex")}.html`);
    try {
      writeFileSync(file, renderEvolutionDraftReportPage(report), { flag: "wx", mode: 0o600 });
      try { await reportWindow.loadFile(file); }
      finally { try { unlinkSync(file); } catch { /* locked by OS */ } }
    } catch (error) {
      if (!reportWindow.isDestroyed()) reportWindow.destroy();
      throw error;
    }
    return { ok: true };
  } catch { return { ok: false, message: "读取报告失败；报告未打开。" }; }
});
import { openArtifact } from './artifact-window';
ipcMain.handle('artifact:open', async (event, kind, source) => {
  if (!assertShellDevWorkbenchSender(event) || !workbenchWindow) throw Error('仅允许主窗口预览');
  await openArtifact(workbenchWindow, kind, source);
});
ipcMain.handle("sidecar:get", (event) => {
  if (!sidecarInfo) return null;
  if (!sidecarOwned || !sidecarAutoToken) return sidecarInfo;
  const validatedDevOrigin = normalizeShellDevPreviewBase(process.env.VITE_DEV_SERVER_URL ?? "");
  const pinnedDevOrigin = validatedDevOrigin ? rendererOrigin(validatedDevOrigin) : "";
  if (!pinnedDevOrigin || !assertShellDevWorkbenchSender(event, pinnedDevOrigin)) return sidecarInfo;
  return { ...sidecarInfo, autoToken: sidecarAutoToken };
});
function rememberEligibleForRoot(root: string, owner: ChildProcess): boolean {
  const inheritedRoot = sidecarEnvironment?.MY_AGENT_ROOT;
  const canonicalPath = (value: string) => { try { return realpathSync.native(path.resolve(value)); } catch { return path.resolve(value); } };
  const sameCanonicalPath = (left: string, right: string) => {
    const a = canonicalPath(left), b = canonicalPath(right);
    return process.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b;
  };
  return process.platform === "win32" && !quitting && !adoptionInProgress && !fixedHostContext
    && !evolutionTestHostContext && !sealedChatH1Fixture && !oneClickChildRoot && sidecarApprovalRememberEligible
    && (!inheritedRoot || sameCanonicalPath(inheritedRoot, root))
    && sidecar === owner && sidecarOwned && sameCanonicalPath(root, AGENT_ROOT);
}
function approvalRememberIdentity(root: string): ApprovalRememberIdentity {
  return { root, dataPath: path.resolve(root, "data"), profile: "normal-workbench", userDataPath: app.getPath("userData") };
}
async function restoreRememberedApprovalMode(root: string, owner: ChildProcess, control: ApprovalControlBootstrap): Promise<void> {
  if (!rememberEligibleForRoot(root, owner)) return;
  const identity = approvalRememberIdentity(root);
  const grant = approvalModeRemember.read(identity);
  if (!grant) return;
  let current: ApprovalPreferencesPayload;
  try { current = await requestApprovalPreferences(control); } catch { return; }
  if (!rememberEligibleForRoot(root, owner) || approvalControl !== control) return;
  // The backend deliberately restarts in manual. Restore only when its independent saved preference agrees.
  if (current.status !== "ok" || current.state_known === false) return;
  if (current.saved_approval_mode !== grant.mode || current.approval_mode !== "manual") { approvalModeRemember.clear(identity); return; }
  let applied: ApprovalPreferencesPayload;
  try { applied = await requestApprovalPreferences(control, grant.mode); } catch { return; }
  if (applied.status !== "ok" || applied.approval_mode !== grant.mode || applied.saved_approval_mode !== grant.mode
      || !rememberEligibleForRoot(root, owner) || approvalControl !== control) {
    approvalModeRemember.clear(identity);
  }
}
function serializeApprovalPreferenceChange<T>(operation: () => Promise<T>): Promise<T> {
  const result = approvalPreferencesQueue.then(operation, operation);
  approvalPreferencesQueue = result.then(() => undefined, () => undefined);
  return result;
}
ipcMain.handle("approval-preferences:get", async (event): Promise<ApprovalPreferencesPayload> => {
  if (!assertShellDevWorkbenchSender(event)) throw new Error("审批设置仅允许可信工作台主页面读取");
  const control = approvalControl;
  if (!control) return unavailableApprovalPreferences("当前 sidecar 未提供可信审批控制接口，无法确认当前实际审批档位；切换已禁用。");
  try { return await requestApprovalPreferences(control); }
  catch { return unavailableApprovalPreferences("可信审批控制接口不可用，无法确认当前实际审批档位；切换已禁用。"); }
});
ipcMain.handle("approval-preferences:set", async (event, rawMode: unknown): Promise<ApprovalPreferencesPayload> => serializeApprovalPreferenceChange(async () => {
  if (!assertShellDevWorkbenchSender(event)) throw new Error("审批设置仅允许可信工作台主页面修改");
  if (rawMode !== "manual" && rawMode !== "auto" && rawMode !== "full" && rawMode !== "unrestricted") throw new Error("审批档位无效");
  const control = approvalControl;
  if (!control) return unavailableApprovalPreferences("当前 sidecar 未提供可信审批控制接口，无法确认当前实际审批档位；切换已禁用。");
  const mode = rawMode as ApprovalPreferenceMode;
  const description = mode === "manual" ? "恢复所有操作均需逐项确认"
    : mode === "auto" ? "启用受限的自动审批；勾选后才会在本设备重启后沿用，直到切回手动审批。"
      : mode === "full" ? "启用项目内命令自动放行：命令可能删除文件、访问网络或密钥。仅在已绑定项目且动手意图时生效。" : "启用全局无需逐次审批：在 Agent 模式且意图为「动手」时，普通工具操作不再逐项确认；特定高风险工具仍由后端硬性拦截。可跳过审批的操作仍可能删除数据、访问网络或密钥。只有一次明确高风险确认后才启用；勾选记住设备会在重启后尝试恢复此授权。";
  const parent = workbenchWindow;
  if (!parent || parent.isDestroyed()) return unavailableApprovalPreferences("工作台窗口已关闭，设置未更改。");
  const dialogOwner = sidecar;
  const dialogRoot = sidecarProcessRoot;
  const rememberAllowed = mode !== "manual" && !!dialogOwner && !!dialogRoot && rememberEligibleForRoot(dialogRoot, dialogOwner);
  const answer = await dialog.showMessageBox(parent, {
    type: "warning", title: "确认更改审批设置",
    message: mode === "unrestricted" ? "是否启用全局无需逐次审批？" : `是否将审批设置切换为“${mode}”？`, detail: `${description}。只有点击“确认切换”后才会保存。`,
    buttons: ["确认切换", "取消"], defaultId: 1, cancelId: 1, noLink: true,
    ...(rememberAllowed ? { checkboxLabel: "记住此设备（重启后自动沿用）", checkboxChecked: false } : {}),
  });
  if (approvalControl !== control || sidecar !== dialogOwner || sidecarProcessRoot !== dialogRoot || (dialogOwner && dialogOwner.exitCode !== null)) return unavailableApprovalPreferences("sidecar 所有者已变化，设置未更改，请重新读取。");
  if (answer.response !== 0 || !assertShellDevWorkbenchSender(event) || quitting || workbenchWindow !== parent || parent.isDestroyed()) {
    try {
      const current = await requestApprovalPreferences(control);
      return { ...current, type: "approval_preferences.done", status: "rejected", state_known: current.status === "ok" && current.state_known !== false, message: "用户未确认切换；请重新读取当前审批档位。" };
    } catch { return unavailableApprovalPreferences("用户未确认切换；请重新读取当前审批档位。"); }
  }
  if (approvalControl !== control || quitting || sidecar !== dialogOwner || sidecarProcessRoot !== dialogRoot || (dialogOwner && dialogOwner.exitCode !== null)) return unavailableApprovalPreferences("sidecar 已切换或应用正在退出，设置未更改，请刷新后重试。");
  const identity = dialogRoot && dialogOwner && rememberEligibleForRoot(dialogRoot, dialogOwner)
    ? approvalRememberIdentity(dialogRoot) : null;
  const clearFailed = identity !== null && !approvalModeRemember.clear(identity).ok;
  const stillCurrent = () => approvalControl === control && !quitting && sidecar === dialogOwner && sidecarProcessRoot === dialogRoot
    && workbenchWindow === parent && !parent.isDestroyed() && assertShellDevWorkbenchSender(event);
  if (mode !== "manual" && clearFailed) {
    const message = "无法清除本设备现有的跨重启审批授权，未切换档位。请先尝试重置为手动审批。";
    try {
      const current = await requestApprovalPreferences(control);
      if (stillCurrent() && current.status === "ok" && current.state_known !== false) {
        return { ...current, type: "approval_preferences.done", status: "rejected", state_known: true, message };
      }
    } catch { /* No authoritative current mode to report. */ }
    return unavailableApprovalPreferences(message);
  }
  const resetWarning = clearFailed ? "未能清除本设备现有的跨重启审批授权。请重试重置为手动审批。" : "";
  let applied: ApprovalPreferencesPayload;
  try { applied = await requestApprovalPreferences(control, mode); }
  catch { return unavailableApprovalPreferences("可信审批控制接口不可用，设置结果及当前实际档位均无法确认；切换已禁用。" + resetWarning); }
  if (!stillCurrent()) {
    return unavailableApprovalPreferences("设置请求完成后所有者状态已变化；请重新读取实际审批档位。" + resetWarning);
  }
  if (applied.status !== "ok" || applied.approval_mode !== mode || applied.saved_approval_mode !== mode) {
    return { ...applied, status: "rejected", state_known: false, ...(resetWarning ? { message: (applied.message ?? "手动审批重置未获确认。") + resetWarning } : {}) };
  }
  if (mode === "manual") {
    return clearFailed ? { ...applied, message: "已切回手动审批，但" + resetWarning } : applied;
  }
  const shouldRemember = rememberAllowed && answer.checkboxChecked === true && identity !== null
    && sidecar === dialogOwner && sidecarProcessRoot === dialogRoot && rememberEligibleForRoot(dialogRoot, dialogOwner);
  if (shouldRemember) {
    const persisted = approvalModeRemember.write(identity, mode);
    if (!persisted.ok) return { ...applied, message: `当前审批档位已切换，但未保存设备授权：${persisted.message ?? "安全存储不可用"}。重启后将回到手动审批。` };
  }
  return applied;
}));
function unavailableApprovalPreferences(message: string): ApprovalPreferencesPayload {
  return { type: "approval_preferences.done", status: "rejected", approval_mode: "manual", saved_approval_mode: "manual", available_modes: ["manual", "auto", "full", "unrestricted"], state_known: false, message };
}
const legacySandboxLaneIpc = createTrustedLegacyLaneHandlers({
  isTrusted: (event: IpcMainInvokeEvent) => Boolean(legacySessionWorkbenchOrigin)
    && assertShellDevWorkbenchSender(event, legacySessionWorkbenchOrigin),
  allowed: legacySandboxLaneAllowed,
  get: () => legacySandboxLane.get(),
  ensure: ensureSandboxSidecar,
  restart: () => legacySandboxLane.restart(),
});
ipcMain.handle("sidecar:session-lane-capabilities", (event) => legacySandboxLaneIpc.capabilities(event));
ipcMain.handle("sidecar:get-sandbox", (event) => legacySandboxLaneIpc.get(event));
ipcMain.handle("sidecar:ensure-sandbox", (event) => legacySandboxLaneIpc.ensure(event));
ipcMain.handle("sidecar:restart-sandbox", (event) => legacySandboxLaneIpc.restart(event));
ipcMain.handle("sidecar:switch-candidate", (_event, rawRoot: unknown) => switchSidecarCandidate(rawRoot));
ipcMain.handle("app:switch-to-cli", () => switchToCli());

ipcMain.handle("music:open-bilibili-search", async (event, rawQuery: unknown, rawBounds: unknown) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) return false;
  const url = buildBilibiliSearchUrl(rawQuery);
  const bounds = boundedMusicViewRect(rawBounds);
  if (!url || !bounds) return false;

  let view = bilibiliSearchView;
  if (!view || view.webContents.isDestroyed()) {
    view = new WebContentsView({
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        partition: "persist:bilibili-search",
      },
    });
    bilibiliSearchView = view;
    view.webContents.setZoomMode("isolated");
    const zoomView = view;
    bindMusicPageZoom(zoomView.webContents, () => zoomView.getBounds().width);
    workbenchWindow.contentView.addChildView(view);
    wireBilibiliViewNavigation(view);
  }
  view.setBounds(bounds);
  view.webContents.setZoomFactor(musicPageZoomFactor(bounds.width));
  view.setVisible(true);
  try {
    await view.webContents.loadURL(url);
    return !view.webContents.isDestroyed();
  } catch (error) {
    console.warn("[music] Bilibili search page failed to load:", error);
    view.setVisible(false);
    return false;
  }
});

ipcMain.handle("shell-dev:get-preview-url", (event) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return configuredShellDevPreviewBase();
  }
  return configuredShellDevPreviewBase();
});

ipcMain.handle("shell-dev:get-main-url", (event) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return defaultShellMainDevBase();
  }
  const live = normalizeShellDevPreviewBase(workbenchWindow.webContents.getURL());
  return live || resolveShellMainDevUrl() || defaultShellMainDevBase();
});

function assertShellDevWorkbenchSender(event: IpcMainInvokeEvent, pinnedOrigin?: string): boolean {
  if (!workbenchWindow || workbenchWindow.isDestroyed()) return false;
  if (event.sender.id !== workbenchWindow.webContents.id || !event.senderFrame || event.senderFrame !== event.sender.mainFrame) return false;
  return isTrustedSandboxAdoptSender({
    senderId: event.sender.id, windowId: workbenchWindow.webContents.id,
    isMainFrame: Boolean(event.senderFrame && event.senderFrame === event.sender.mainFrame),
    origin: event.senderFrame ? rendererOrigin(event.senderFrame.url) : "", expectedOrigin: pinnedOrigin ?? expectedWorkbenchOrigin(),
  });
}

function captureMcpSettingsRuntime(event: IpcMainInvokeEvent): McpSettingsRuntime | null {
  if (!assertShellDevWorkbenchSender(event) || fixedHostContext || evolutionTestHostContext
      || evolutionTestHostContextError || sealedChatH1Fixture || oneClickChildRoot
      || adoptionInProgress || quitting || sidecarRestarting || sidecarCandidateSwitching || legacySandboxLane.active) return null;
  const child = sidecar;
  const root = activeSidecarRoot;
  const parent = workbenchWindow;
  if (!child || !sidecarOwned || !sidecarInfo || child.killed || child.exitCode !== null
      || !root || !samePath(root, AGENT_ROOT) || sidecarProcessRoot !== root || !sidecarEnvironment || !parent || parent.isDestroyed()) return null;
  try {
    return { root, python: pythonCommand(root), env: sidecarEnvironment, child, window: parent };
  } catch { return null; }
}

function isMcpSettingsRuntimeCurrent(event: IpcMainInvokeEvent, runtime: McpSettingsRuntime): boolean {
  return assertShellDevWorkbenchSender(event) && !fixedHostContext && !evolutionTestHostContext
    && !evolutionTestHostContextError && !sealedChatH1Fixture && !oneClickChildRoot
    && !adoptionInProgress && !quitting && !sidecarRestarting && !sidecarCandidateSwitching && !legacySandboxLane.active
    && sidecar === runtime.child && sidecarOwned && sidecarInfo !== null && sidecarProcessRoot === runtime.root
    && samePath(activeSidecarRoot, AGENT_ROOT) && activeSidecarRoot === runtime.root && workbenchWindow === runtime.window && !workbenchWindow.isDestroyed()
    && !(runtime.child as ChildProcess).killed && (runtime.child as ChildProcess).exitCode === null;
}

const mcpSettingsIpc = createMcpSettingsIpcService<IpcMainInvokeEvent>({
  isTrusted: (event) => assertShellDevWorkbenchSender(event),
  captureRuntime: captureMcpSettingsRuntime,
  isCurrent: isMcpSettingsRuntimeCurrent,
  runProbe: (runtime, args) => runMcpSettingsProbe({ python: runtime.python, root: runtime.root, env: runtime.env, args }),
  requestDiscoveryConsent: async (event, service) => {
    const runtime = captureMcpSettingsRuntime(event);
    if (!runtime || !isMcpSettingsRuntimeCurrent(event, runtime)) return false;
    const parent = runtime.window as BrowserWindow;
    const answer = await dialog.showMessageBox(parent, {
      type: "warning",
      ...buildMcpDiscoveryConfirmation(service),
    });
    return answer.response === 0 && isMcpSettingsRuntimeCurrent(event, runtime);
  },
});

ipcMain.handle("mcp-settings:get-status", (event) => mcpSettingsIpc.getStatus(event));
ipcMain.handle("mcp-settings:test-service", (event, name: unknown) => mcpSettingsIpc.testService(event, name));

const selfEvolutionConfirmation = createSelfEvolutionConfirmationService<IpcMainInvokeEvent>({
  isTrustedSender: (event) => assertShellDevWorkbenchSender(event),
  senderIdentity: (event) => event.sender.id,
  // This renderer-synchronized conversation is not a Host-authenticated session.
  // Keep the session capability unavailable until independently authenticated by Host.
  sessionIdentity: () => "",
  // Fail closed until Electron can resolve a prepared intent from the private Host store.
  resolveAuthoritativePreview: async (_event, _request) => null,
  showNativeConfirmation: async (event, preview) => {
    const parent = workbenchWindow;
    if (!parent || parent.isDestroyed() || !assertShellDevWorkbenchSender(event)) return false;
    const confirmationDetail = buildSelfEvolutionNativeConfirmationDetail(preview);
    if (confirmationDetail === null) return false;
    const { response } = await dialog.showMessageBox(parent, {
      type: "warning",
      title: "Confirm self-evolution candidate",
      message: `Accept candidate changes for task ${preview.taskId}?`,
      detail: confirmationDetail,
      buttons: ["Confirm candidate", "Cancel"],
      defaultId: 1,
      cancelId: 1,
      noLink: true,
    });
    return response === 0 && assertShellDevWorkbenchSender(event) && !parent.isDestroyed() && workbenchWindow === parent;
  },
  authorizationNotConsumed: SELF_EVOLUTION_AUTHORIZATION_NOT_CONSUMED,
});
registerSelfEvolutionConfirmationIpc(ipcMain, selfEvolutionConfirmation);

const managedReviewHandler = createManagedReviewHandler({
  isTrusted: (caller) => assertShellDevWorkbenchSender(caller as IpcMainInvokeEvent),
  hasArgs: (args) => args.length > 0,
  isFixture: Boolean(fixedHostContext || evolutionTestHostContext),
  inspect: (caller) => new Promise((resolve, reject) => {
    const worker = new Worker(path.join(AGENT_ROOT, "desktop", "electron", "managed-review-worker.mjs"), {
      workerData: { mode: "managed_source_review_worker_v1", codeRoot: AGENT_ROOT },
      // Launcher Git subprocesses need only path/system roots; do not copy tokens or unrelated Host secrets.
      env: {
        PATH: process.env.PATH ?? process.env.Path ?? "",
        SYSTEMROOT: process.env.SYSTEMROOT ?? process.env.SystemRoot ?? "",
        WINDIR: process.env.WINDIR ?? process.env.Windir ?? "",
      },
    });
    let settled = false;
    const finish = (error?: Error, value?: Record<string, unknown>) => {
      if (settled) return;
      settled = true;
      if (error) { reject(error); void worker.terminate(); } else resolve(value!);
    };
    worker.on("message", (message: any) => {
      if (!message || typeof message !== "object") { finish(new Error("managed review worker protocol invalid")); return; }
      if (message.type === "authorization_required") {
        const signal = message.signal instanceof SharedArrayBuffer && message.signal.byteLength === Int32Array.BYTES_PER_ELEMENT
          ? new Int32Array(message.signal) : null;
        let allowed = false;
        try { allowed = Boolean(signal && assertShellDevWorkbenchSender(caller as IpcMainInvokeEvent)); } catch { allowed = false; }
        if (signal) { Atomics.store(signal, 0, allowed ? 1 : 2); Atomics.notify(signal, 0); }
        return;
      }
      if (message.type === "finished" && message.report && typeof message.report === "object" && !Array.isArray(message.report)) {
        finish(undefined, message.report); return;
      }
      if (message.type === "failed") { finish(new Error("managed review worker failed")); return; }
      finish(new Error("managed review worker protocol invalid"));
    });
    worker.once("error", (error) => finish(error));
    worker.once("exit", (code) => { if (!settled) finish(new Error(`managed review worker exited (${code})`)); });
  }),
});

ipcMain.handle("shell-dev:managed-source-review", async (event, ...args: unknown[]) => {
  return managedReviewHandler(event, ...args);
});
const managedSelectionHandler = createManagedSelectionHandler({
  isTrusted: (event: IpcMainInvokeEvent) => assertShellDevWorkbenchSender(event),
  isFixture: Boolean(fixedHostContext || evolutionTestHostContext),
  validateRequest: validateManagedSelectionRequest,
  resolveRoots: async (event: IpcMainInvokeEvent) => resolveManagedReviewRoots(AGENT_ROOT, async (roots) => {
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "identity", roots, isTrusted: () => assertShellDevWorkbenchSender(event) });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted selection caller");
    return result.identity;
  }),
  inspect: async (roots, event: IpcMainInvokeEvent) => {
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "review", roots, isTrusted: () => assertShellDevWorkbenchSender(event) });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted selection caller");
    return result.report;
  },
  propose: createManagedSourceSelectionProposal,
});

ipcMain.handle("shell-dev:managed-source-selection", (event, ...args: unknown[]) => {
  // The caller must still be trusted after every asynchronous source capture.
  return managedSelectionHandler(event, ...args);
});

let managedCheckpointBackend: typeof import("../launcher/managed-source-checkpoint.mjs") | null = null;
function nativeCheckpointConfirmSections(pack: import("../launcher/managed-source-checkpoint.mjs").ManagedSourceCheckpoint) {
  const selectionRequest = { format: 1 as const, mode: "managed_source_selection_request_v1" as const, reviewDigest: pack.request.reviewDigest, selectedPaths: [...pack.request.selectedPaths] };
  const proposal = createManagedSourceSelectionProposal({ review: pack.review, request: selectionRequest });
  const files = pack.files.map((file) => `${String(file.path)} · SHA-256=${String(file.workingSha256)} · mode=${String(file.mode)} · ${String(file.size)} 字节`);
  return [
    {
      heading: "指纹",
      pairs: [
        ["Review", String(pack.request.reviewDigest)],
        ["Proposal", String(pack.request.proposalDigest)],
        ["Checkpoint", String(pack.checkpointDigest)],
        ["原始字节", String(pack.rawBytes)],
      ] as Array<[string, string]>,
    },
    {
      heading: `入选文件 · ${files.length} 个`,
      bullets: files,
    },
    summarizeBlockers("审查阻塞项", pack.review.blockers),
    summarizeBlockers("范围提案阻塞项", proposal.blockers),
    {
      heading: "边界",
      body: "仅保存当前已核验的源码字节快照；不合入、不启动，也不证明来源所有权。",
      tone: "danger" as const,
    },
  ];
}
const managedCheckpointHandler = createManagedCheckpointHandler<IpcMainInvokeEvent>({
  isTrusted: (event) => assertShellDevWorkbenchSender(event),
  isFixture: Boolean(fixedHostContext || evolutionTestHostContext),
  validateRequest: validateManagedCheckpointRequest,
  resolveRoots: async (event) => resolveManagedReviewRoots(AGENT_ROOT, async (roots) => {
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "identity", roots, isTrusted: () => assertShellDevWorkbenchSender(event) });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted checkpoint caller");
    return result.identity;
  }),
  inspect: async (roots, event) => {
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "review", roots, isTrusted: () => assertShellDevWorkbenchSender(event) });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted checkpoint caller");
    return result.report;
  },
  propose: createManagedSourceSelectionProposal,
  loadBackend: async (event) => {
    const checkpointUrl = pathToFileURL(path.join(AGENT_ROOT, "desktop", "launcher", "managed-source-checkpoint.mjs")).href;
    const backend = await import(checkpointUrl);
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted checkpoint caller");
    managedCheckpointBackend = backend;
  },
  capture: async (input, event) => {
    if (!managedCheckpointBackend || !assertShellDevWorkbenchSender(event)) throw new Error("checkpoint backend unavailable");
    const pack = await new Promise<import("../launcher/managed-source-checkpoint.mjs").ManagedSourceCheckpoint>((resolve, reject) => {
      const worker = new Worker(path.join(AGENT_ROOT, "desktop", "electron", "managed-checkpoint-capture-worker.mjs"), {
        workerData: { mode: "managed_source_checkpoint_capture_worker_v1", codeRoot: AGENT_ROOT, roots: { stableRoot: input.stableRoot, sandboxRoot: input.sandboxRoot }, captureInput: { review: input.review, request: input.request } },
        env: { PATH: process.env.PATH ?? process.env.Path ?? "", SYSTEMROOT: process.env.SYSTEMROOT ?? process.env.SystemRoot ?? "", WINDIR: process.env.WINDIR ?? process.env.Windir ?? "" },
      });
      let settled = false;
      const finish = (error?: Error, value?: import("../launcher/managed-source-checkpoint.mjs").ManagedSourceCheckpoint) => {
        if (settled) return; settled = true;
        if (error) { reject(error); void worker.terminate(); } else resolve(value!);
      };
      worker.on("message", (message: any) => {
        if (!message || typeof message !== "object") { finish(new Error("checkpoint capture worker protocol invalid")); return; }
        if (message.type === "authorization_required") {
          const signal = message.signal instanceof SharedArrayBuffer && message.signal.byteLength === Int32Array.BYTES_PER_ELEMENT ? new Int32Array(message.signal) : null;
          let allowed = false; try { allowed = Boolean(signal && assertShellDevWorkbenchSender(event)); } catch { allowed = false; }
          if (!signal) { finish(new Error("checkpoint capture authorization channel invalid")); return; }
          Atomics.store(signal, 0, allowed ? 1 : 2); Atomics.notify(signal, 0); return;
        }
        if (message.type === "finished" && message.pack && typeof message.pack === "object" && !Array.isArray(message.pack)) finish(undefined, message.pack);
        else finish(new Error("checkpoint capture worker failed"));
      });
      worker.once("error", (error) => finish(error));
      worker.once("exit", (code) => { if (!settled) finish(new Error(`checkpoint capture worker exited (${code})`)); });
    });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted checkpoint caller");
    return pack;
  },
  confirm: async (pack, event) => {
    const parent = workbenchWindow;
    if (!parent || parent.isDestroyed() || !assertShellDevWorkbenchSender(event)) return false;
    const answer = await showManagedConfirmDialog({
      parent,
      assetDir: path.join(AGENT_ROOT, "desktop", "electron"),
      title: "确认保存选定源码检查点",
      message: "确认仅保存当前已核验的源码字节快照？此操作不合入、不启动，也不证明来源所有权。",
      sections: nativeCheckpointConfirmSections(pack),
      confirmLabel: "保存检查点",
      cancelLabel: "取消",
    });
    return answer === true && assertShellDevWorkbenchSender(event) && !parent.isDestroyed() && workbenchWindow === parent
  },
  persist: ({ sandboxRoot, checkpoint }) => {
    const backend = managedCheckpointBackend;
    if (!backend) throw new Error("checkpoint backend unavailable");
    return backend.persistManagedSourceCheckpoint({ sandboxRoot, checkpoint });
  },
});
ipcMain.handle("shell-dev:managed-source-checkpoint", (event, ...args: unknown[]) => {
  return managedCheckpointHandler(event, ...args);
});

let managedSelectedMergeBackend: typeof import("../launcher/managed-selected-merge.mjs") | null = null;
let managedSelectedMergeCheckpointBackend: typeof import("../launcher/managed-source-checkpoint.mjs") | null = null;
let managedSelectedMergeCheckpoint: import("../launcher/managed-source-checkpoint.mjs").ManagedSourceCheckpoint | null = null;
function nativeSelectedMergeDetails(input: { plan: import("../launcher/managed-selected-merge.mjs").ManagedSelectedMergePlan; checkpoint: import("../launcher/managed-source-checkpoint.mjs").ManagedSourceCheckpoint }): string {
  const { plan } = input;
  const preservation = plan.stablePreservation;
  const preservationDetails = preservation ? [
    `稳定已选中原始工作改动保留（${preservation.files.length} 个文件，${preservation.rawBytes} 字节）`,
    "以下原始未提交工作改动将先成为保留父提交中的已提交历史，不会继续保留为未提交改动；随后所选检查点内容作为子提交合入。只提交这些所选原始内容，不广泛暂存其他文件。",
    ...preservation.files.map((file) => `- ${file.path} · preserved original SHA-256=${file.sha256} · preserved Git blob OID=${file.oid} · preserved mode=${file.mode}`),
    `Preservation tree=${preservation.expectedTree}`,
    `Preservation commit=${preservation.expectedCommit}`,
    `Preservation parent=${plan.stable.head}`,
  ].join("\n") : "本计划不包含稳定原始工作改动保留提交。";
  const files = plan.files.map((file) =>
    `- ${file.path} · stable before SHA-256=${String(file.beforeSha256 ?? "absent/new path")} · selected after SHA-256=${String(file.rawSha256)} · stable before mode=${String(file.expectedBaseMode ?? "absent/new path")} · selected after mode=${String(file.mode)} · before Git blob OID=${String(file.expectedBaseOid ?? "absent/new path")} · action=${file.action}`
  ).join("\n");
  const laneDetails = (label: string, lane: typeof plan.stable) => [
    `${label} worktreeRoot=${lane.worktreeRoot}`,
    `${label} gitDir=${lane.gitDir}`,
    `${label} commonDir=${lane.commonDir}`,
    `${label} branch=${lane.branch}`,
    `${label} HEAD=${lane.head}`,
    `${label} index SHA-256=${lane.rawIndexSha256 ?? "absent"}`,
  ].join("\n");
  const blockerGroups = new Map<string, { disposition: string; code: string; count: number; paths: number }>();
  for (const blocker of plan.blockers) {
    const disposition = String(blocker.disposition);
    const code = String(blocker.code);
    const key = `${disposition}:${code}`;
    const group = blockerGroups.get(key) ?? { disposition, code, count: 0, paths: 0 };
    group.count++;
    group.paths += Array.isArray(blocker.paths) ? blocker.paths.length : 0;
    blockerGroups.set(key, group);
  }
  const blockers = blockerGroups.size
    ? [...blockerGroups.values()].map((group) => {
        const label = group.disposition === "preserve" ? "保留" : group.disposition === "exclude" ? "排除" : group.disposition === "review_required" ? "需人工复核" : "其他";
        return `- ${label} (${group.disposition}) · ${group.code} · ${group.count} 条 · ${group.paths} 个路径关联`;
      }).join("\n")
    : "（无计划 blocker）";
  return [
    "将真正通过项目 Git 采用下列检查点内容；所选 stable 原始工作改动仅按下述保留计划先提交为父提交。不会合入 sandbox 整段历史。其他未选中 dirty 文件、stable 未选中 index 条目及完整 sandbox 原 index 与 stashes 保持原状态；stable 已选中 index 条目会随项目合入更新。所选 stable 暂存/index/新路径碰撞或计划基线漂移仍拒绝。不直接覆盖原始改动、不清理未知锁。不会启动或激活候选版本，也不调用模型；source-only readyForLaunch=false。",
    "原生确认后即使 renderer 选择变化，也不会撤销宿主已确认的项目 Git 操作。",
    `Selected paths (${plan.selectedPaths.length}):`, files,
    laneDetails("Stable", plan.stable), laneDetails("Sandbox", plan.sandbox),
    preservationDetails,
    `Plan blockers（${plan.blockers.length} 条；按 disposition/code 归组）\n${blockers}\n这些是本计划保留/排除/需人工处理的约束，不表示原始检查点 blockers 已清空。`,
    `Plan digest=${plan.planDigest}`,
    `Checkpoint digest=${plan.checkpointDigest}`,
    `Expected tree=${plan.expectedMergedTree}`,
    `Expected commit=${plan.expectedCommit}`,
    `Final expected commit parent=${preservation?.expectedCommit ?? plan.stable.head}`,
    `Preservation digest=${plan.preservationDigest}`,
  ].join("\n\n");
}
const managedSelectedMergeHandler = createManagedSelectedMergeHandler<IpcMainInvokeEvent>({
  isTrusted: (event) => assertShellDevWorkbenchSender(event),
  isFixture: Boolean(fixedHostContext || evolutionTestHostContext),
  validateRequest: validateManagedSelectedMergeRequest,
  loadBackend: async (event) => {
    if (process.platform !== "win32") throw new Error("native project Git merge is currently Windows-only");
    const backendUrl = pathToFileURL(path.join(AGENT_ROOT, "desktop", "launcher", "managed-selected-merge.mjs")).href;
    const checkpointUrl = pathToFileURL(path.join(AGENT_ROOT, "desktop", "launcher", "managed-source-checkpoint.mjs")).href;
    const [backend, checkpointBackend] = await Promise.all([import(backendUrl), import(checkpointUrl)]);
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted selected merge caller");
    managedSelectedMergeBackend = backend;
    managedSelectedMergeCheckpointBackend = checkpointBackend;
  },
  resolveRoots: async (event) => resolveManagedReviewRoots(AGENT_ROOT, async (roots) => {
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "identity", roots, isTrusted: () => assertShellDevWorkbenchSender(event) });
    if (!assertShellDevWorkbenchSender(event)) throw new Error("untrusted selected merge caller");
    return result.identity;
  }),
  readCheckpoint: (_event, request, roots) => {
    const backend = managedSelectedMergeCheckpointBackend;
    if (!backend) throw new Error("checkpoint reader unavailable");
    const checkpoint = backend.readManagedSourceCheckpoint({ sandboxRoot: roots.sandboxRoot, checkpointDigest: request.checkpointDigest });
    managedSelectedMergeCheckpoint = checkpoint;
    return checkpoint;
  },
  prepare: async ({ caller, roots, checkpoint }) => {
    if (!managedSelectedMergeBackend || !assertShellDevWorkbenchSender(caller)) throw new Error("selected merge backend unavailable");
    const result = await runManagedSourceAnalysis({ codeRoot: AGENT_ROOT, operation: "prepare", roots, checkpoint, isTrusted: () => assertShellDevWorkbenchSender(caller) });
    if (!assertShellDevWorkbenchSender(caller)) throw new Error("untrusted selected merge caller");
    return result.plan as import("../launcher/managed-selected-merge.mjs").ManagedSelectedMergePlan;
  },
  confirm: async ({ caller, request, plan }) => {
    const parent = workbenchWindow;
    if (!parent || parent.isDestroyed() || !assertShellDevWorkbenchSender(caller)) return false;
    const checkpoint = managedSelectedMergeCheckpoint;
    if (!checkpoint || checkpoint.checkpointDigest !== request.checkpointDigest || plan.checkpointDigest !== request.checkpointDigest
        || JSON.stringify(plan.selectedPaths) !== JSON.stringify(checkpoint.request.selectedPaths)
        || JSON.stringify(plan.files.map((file) => file.path)) !== JSON.stringify(checkpoint.request.selectedPaths)) return false;
    const isRecord = (value: unknown): value is Record<string, unknown> =>
      value !== null && typeof value === "object" && !Array.isArray(value);
    const stableReview = checkpoint.review.stable;
    const sandboxReview = checkpoint.review.sandbox;
    if (!isRecord(stableReview) || !isRecord(sandboxReview)
        || !isRecord(stableReview.identity) || !isRecord(sandboxReview.identity)
        || plan.stable.worktreeRoot !== stableReview.identity.worktreeRoot
        || plan.sandbox.worktreeRoot !== sandboxReview.identity.worktreeRoot) return false;
    const mergeMessage = plan.stablePreservation
      ? "这将真实修改 stable 项目 Git：先将所选原始未提交工作改动提交为保留父提交，再以子提交采用已选检查点内容。"
      : "这将真实修改 stable 项目 Git：仅采用已选内容，不合入 sandbox 整段历史。";
    const answer = await showManagedConfirmDialog({
      parent,
      assetDir: path.join(AGENT_ROOT, "desktop", "electron"),
      title: "确认通过项目 Git 合入所选源码",
      message: mergeMessage,
      sections: [
        { heading: "合入明细", body: nativeSelectedMergeDetails({ plan, checkpoint }) },
        { heading: "边界", body: "此操作会真实改写 stable 项目 Git；取消则不做任何写入。", tone: "danger" },
      ],
      confirmLabel: "通过项目 Git 合入所选内容",
      cancelLabel: "取消",
      height: 680,
    });
    return answer === true && assertShellDevWorkbenchSender(caller) && !parent.isDestroyed() && workbenchWindow === parent
  },
  execute: ({ caller, request, plan, roots, finalCheckpoint }) => {
    if (!managedSelectedMergeBackend || !assertShellDevWorkbenchSender(caller) || finalCheckpoint.checkpointDigest !== request.checkpointDigest || plan.checkpointDigest !== request.checkpointDigest) throw new Error("selected merge backend unavailable");
    if (process.platform !== "win32") throw new Error("native project Git merge is currently Windows-only");
    const directory = path.join(roots.sandboxRoot, "artifacts", "managed-selected-merges", plan.planDigest);
    const backendPath = path.join(AGENT_ROOT, "desktop", "launcher", "managed-selected-merge.mjs");
    return new Promise((resolve, reject) => {
      const worker = new Worker(path.join(AGENT_ROOT, "desktop", "electron", "managed-selected-merge-worker.mjs"), {
        workerData: {
          mode: "managed_selected_merge_worker_v1", backendPath, plan, checkpoint: finalCheckpoint,
          stableRoot: roots.stableRoot, sandboxRoot: roots.sandboxRoot, directory,
          gitExecutable: "C:\\Program Files\\Git\\cmd\\git.exe",
        },
      });
      let settled = false;
      const finish = (error: Error | null, value?: unknown) => {
        if (settled) return;
        settled = true;
        if (error) { reject(error); void worker.terminate(); } else resolve(value);
      };
      worker.on("message", (message) => {
        if (!message || typeof message !== "object") { finish(new Error("selected merge worker protocol invalid")); return; }
        if (message.type === "authorization_required") {
          const signal = message.signal instanceof SharedArrayBuffer && message.signal.byteLength === Int32Array.BYTES_PER_ELEMENT
            ? new Int32Array(message.signal) : null;
          let allowed = false;
          try { allowed = Boolean(signal && assertShellDevWorkbenchSender(caller)); } catch { allowed = false; }
          if (signal) { Atomics.store(signal, 0, allowed ? 1 : 2); Atomics.notify(signal, 0); }
          else finish(new Error("selected merge worker authorization channel invalid"));
          return;
        }
        if (message.type === "finished") finish(null, message.receipt);
        else if (message.type === "failed") finish(new Error("selected merge worker failed"));
        else finish(new Error("selected merge worker protocol invalid"));
      });
      worker.on("messageerror", () => finish(new Error("selected merge worker message could not be deserialized")));
      worker.once("error", () => finish(new Error("selected merge worker failed")));
      worker.once("exit", (code) => { if (!settled) finish(new Error("selected merge worker exited (" + code + ")")); });
    });
  },
});
ipcMain.handle("shell-dev:managed-selected-merge", (event, ...args: unknown[]) => managedSelectedMergeHandler(event, ...args));

let snapshotUndo: ReturnType<typeof rememberSnapshot> | undefined;
function canSnapshot(status: SandboxAdoptStatus) {
  return !fixedHostContext && status.sandboxActive && !!status.snapshotId && status.stableDirtyProduct.length > 0;
}
ipcMain.handle("shell-dev:sandbox-adopt-status", async (event) => {
  if (!assertShellDevWorkbenchSender(event)) {
    return { ok: false, message: "workbench unavailable" };
  }
  const status = await sandboxAdoptionService.getStatus();
  try {fixedAdoptionJournal?.assertIdle();} catch(error){status.fatalBlockers.unshift(error instanceof Error?error.message:String(error));status.readyToMerge=false;}
  const blocker = sandboxAdoptionHostBlocker({ mutableDevelopmentHost: Boolean(process.env.VITE_DEV_SERVER_URL), testHost: Boolean(evolutionTestHostContext), fixedHostVerified:Boolean(fixedHostContext) });
  if (blocker) { status.fatalBlockers.unshift(blocker); status.readyToMerge = false; }
  return { ...status, workingSnapshotAvailable: !blocker && canSnapshot(status),
    canUndoWorkingSnapshot: !blocker && !!snapshotUndo && snapshotUndo.root === status.sandboxRoot && snapshotUndo.head === status.sandboxHead };
});

function showSandboxAdoptResultDialog(result: {
  ok: boolean;
  message: string;
  detail?: string;
  steps?: string[];
}): void {
  const parent = workbenchWindow && !workbenchWindow.isDestroyed() ? workbenchWindow : null;
  const detail = [result.steps?.join(" → "), result.detail].filter(Boolean).join("\n\n");
  const box = {
    type: result.ok ? "info" : "error",
    title: result.ok ? "实验分支已合入" : "合入未完成",
    message: result.message,
    detail: detail || undefined,
    buttons: ["知道了"],
    defaultId: 0,
  } as Electron.MessageBoxOptions;
  if (parent) void dialog.showMessageBox(parent, box);
  else void dialog.showMessageBox(box);
}

const requestSandboxAdoption = createSandboxAdoptRequestHandler(sandboxAdoptionService, async (status: SandboxAdoptStatus) => {
  const parent = workbenchWindow;
  if (!parent || parent.isDestroyed()) return false;
  const changed = [...new Set([...status.mergeFiles, ...status.sandboxDirtyProduct.map((line) => line.slice(3))])];
  const answer = await dialog.showMessageBox(parent, {
    type: "warning", title: "确认将实验版合入稳定版", message: "将保存实验改动并合入稳定分支，继续吗？",
    detail: [
      "目标：" + status.currentBranch + "；来源：" + status.sandboxBranch,
      "稳定目录：" + status.repoRoot, "实验目录：" + status.sandboxRoot,
      "已有实验提交：" + (status.commitsAhead ?? "未知") + " 个；待保存实验文件：" + status.sandboxDirtyProduct.length + " 个。",
      ...(snapshotUndo ? ["注意：整区合入也可能包含从稳定区同步的未提交文件。若只想采用单项，请取消并在对话中审阅。"] : []),
      "本次会备份并精确恢复稳定区 " + status.stableDirtyProduct.length + " 项本地改动及其暂存状态。",
      "本次备份保留至你验收后处理；不自动删除任何 stash。其它稳定区本地改动不自动提交、不自动备份。",
      "出现冲突将停止，不自动选边；只有恢复和同步都成功才报告完成。",
      fixedHostContext ? "本入口仅操作已登记的隔离 Git 夹具；同步源码后仍运行当前固定发行，不会激活新程序。" : "成功后将同步实验分支，并将下次启动的主壳恢复到稳定地址；不会自动重启当前会话。",
      "不安装依赖、不启动候选、不调用模型；Git 合入不是 P1/H1/M1 或正式发行验收。",
      "待合入或保存的文件（整支实验提交）：", ...changed,
      "稳定区本次备份范围：", ...status.stableDirtyProduct,
    ].join("\n"),
    buttons: ["取消", "确认合入"], defaultId: 0, cancelId: 0, noLink: true,
  });
  return answer.response === 1 && !parent.isDestroyed() && workbenchWindow === parent;
});

ipcMain.handle("shell-dev:merge-sandbox", async (event) => {
  if (!assertShellDevWorkbenchSender(event)) return { ok: false, message: "仅允许稳定版工作台的可信主页面发起合入。" };
  const blocker = sandboxAdoptionHostBlocker({ mutableDevelopmentHost: Boolean(process.env.VITE_DEV_SERVER_URL), testHost: Boolean(evolutionTestHostContext), fixedHostVerified:Boolean(fixedHostContext) });
  if (blocker) return { ok: false, message: blocker };
  if(adoptionInProgress) return {ok:false,message:"合入确认或执行正在进行中。"};
  adoptionInProgress=true;
  try {
  const result = await requestSandboxAdoption();
  if (result.ok) {
    try {
      restoreStableShellPreference();
      if(fixedHostContext){result.message="源码已合入并同步；当前仍运行固定发行 "+fixedHostContext.binding.release.release_id+"，未激活新程序。";result.steps?.push("当前固定发行及数据未切换");}
      else result.steps?.push("下次启动已恢复稳定主壳；当前会话未自动重启");
    } catch (error) {
      result.ok = false;
      result.message = "代码合入及同步已完成，但稳定主壳设置未恢复；未报告完整成功。";
      result.detail = error instanceof Error ? error.message : String(error);
    }
  }
  showSandboxAdoptResultDialog(result);
  return result;
  } finally {adoptionInProgress=false;}
});

function restoreStableShellPreference(): void {
  clearSandboxPreviewPreference(STATE_PATH);
}

ipcMain.handle("shell-dev:reset-main", async (event) => {
  if (!assertShellDevWorkbenchSender(event) || evolutionTestHostContext) return { ok: false, message: "仅允许普通工作台操作。" };
  try {
    restoreStableShellPreference();
    if(fixedHostContext){fixedHostContext.revalidate();await loadRenderer(workbenchWindow!);return {ok:true,message:"已返回当前固定稳定工作台；未切换发行。"};}
    const mainUrl = defaultShellMainDevBase();
    if (process.env.VITE_DEV_SERVER_URL) await loadLegacyWorkbenchUrl(workbenchWindow!, mainUrl);
    return { ok: true, mainUrl, message: "主壳已恢复稳定版。" };
  } catch (error) { return { ok: false, message: error instanceof Error ? error.message : String(error) }; }
});

ipcMain.handle("shell-dev:reset-main-lane", async (event) => {
  if (!legacySandboxLaneAllowed() || !assertShellDevWorkbenchSender(event)) return { ok: false, message: "仅普通可变开发 Host 可重置旧主壳通道。" };
  try {
    restoreStableShellPreference();
    const mainUrl = defaultShellMainDevBase();
    if (workbenchWindow && !workbenchWindow.isDestroyed()) await loadLegacyWorkbenchUrl(workbenchWindow, mainUrl);
    return { ok: true, mainUrl, message: "主窗口已恢复稳定开发通道。" };
  } catch (error) { return { ok: false, message: error instanceof Error ? error.message : String(error) }; }
});

ipcMain.handle("shell-dev:sync-sandbox", async (event, options?: { workingSnapshot?: boolean; restoreSnapshot?: boolean }) => {
  if (!assertShellDevWorkbenchSender(event)) return { ok: false, message: "仅允许稳定版工作台的可信主页面发起同步。" };
  const hostBlocker = sandboxAdoptionHostBlocker({
    mutableDevelopmentHost: Boolean(process.env.VITE_DEV_SERVER_URL),
    testHost: Boolean(evolutionTestHostContext),
    fixedHostVerified: Boolean(fixedHostContext),
  });
  if (hostBlocker) return { ok: false, message: hostBlocker };
  if (adoptionInProgress || quitting || sidecarRestarting) return { ok: false, message: "当前有其他操作，请稍后再试。" };
  adoptionInProgress = true;
  try {
    fixedAdoptionJournal?.assertIdle();
    const status = await sandboxAdoptionService.getStatus();
    if (!status.sandboxActive || !status.snapshotId) return { ok: false, message: status.fatalBlockers[0] || "无法确认实验区状态。" };
    const restore = options?.restoreSnapshot === true;
    if (restore || options?.workingSnapshot === true) {
      const parent = workbenchWindow;
      if (fixedHostContext || !parent || parent.isDestroyed()) return { ok: false, message: "当前环境已禁用工作树快照。" };
      const undo = snapshotUndo;
      if (restore ? !undo || undo.root !== status.sandboxRoot || undo.head !== status.sandboxHead : !canSnapshot(status)) {
        return { ok: false, message: "快照状态已变化，请刷新。" };
      }
      const files = restore ? undo!.files : status.stableDirtyProduct;
      const answer = await dialog.showMessageBox(parent, {
        type: "question", title: "进化空间", cancelId: 0, defaultId: 0,
        buttons: ["取消", restore ? "撤销上次同步" : "同步未提交改动"],
        message: restore ? "将实验文件恢复到上次同步前？" : "将稳定区未提交的产品改动同步到实验区？",
        detail: ["不提交代码，不移动分支。冲突时停止。本次运行仅保留最近一次快照用于撤销。",
          `目标：${status.sandboxRoot}`, `核对范围（${files.length} 项）`, ...files].join("\n"),
      });
      if (answer.response !== 1 || quitting || !assertShellDevWorkbenchSender(event)) return { ok: false, message: "已取消，未写入。" };
      if (restore && undo) {
        const fresh = await sandboxAdoptionService.getStatus();
        if (fresh.snapshotId !== status.snapshotId || fresh.fatalBlockers.some(line => line !== "没有待合入的实验改动。")) {
          return { ok: false, message: "工作区已变化或存在阻塞，未撤销。" };
        }
        undo.restore();
        snapshotUndo = undefined;
        return { ok: true, message: `已恢复 ${files.length} 项实验文件。` };
      }
      return await sandboxAdoptionService.syncSandboxWithStable({ workingSnapshot: true, expectedSnapshotId: status.snapshotId,
        onApplied: changes => {
          if (changes.length) snapshotUndo = rememberSnapshot(status.sandboxRoot, status.sandboxHead, changes, safeFile);
        } });
    }
    return await sandboxAdoptionService.syncSandboxWithStable({});
  } catch (error) {
    return { ok: false, message: error instanceof Error ? error.message : String(error) };
  } finally { adoptionInProgress = false; }
});
ipcMain.handle("shell-dev:promote-preview", async (event) => {
  if(fixedHostContext) return {ok:false,message:"固定控制工作台不能采用可变预览 URL 作为可信主页面。"};
  const mainWindow = workbenchWindow;
  if (!mainWindow || mainWindow.isDestroyed() || !assertShellDevWorkbenchSender(event)) {
    return { ok: false, message: "workbench unavailable" };
  }
  const previewUrl = normalizeShellDevPreviewBase(shellDevPreviewBaseUrl || defaultShellDevPreviewBase());
  if (!previewUrl || !isAllowedShellRendererPromotion(previewUrl)) {
    return { ok: false, message: "预览地址无效" };
  }
  const previousMain =
    normalizeShellDevPreviewBase(mainWindow.webContents.getURL()) || defaultShellMainDevBase();
  try {
    persistShellRendererUrl(previewUrl);
    await loadLegacyWorkbenchUrl(mainWindow, previewUrl);
    const view = shellDevPreviewView;
    if (view && !view.webContents.isDestroyed() && previousMain !== previewUrl) {
      shellDevPreviewBaseUrl = previousMain;
      wireShellDevPreviewNavigation(view, previousMain);
      if (view.getVisible()) {
        await view.webContents.loadURL(previousMain).catch(() => {});
      }
    }
    return { ok: true, mainUrl: previewUrl, previewUrl: previousMain };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return { ok: false, message };
  }
});

function applyShellDevPreviewViewBounds(view: WebContentsView, bounds: MusicViewBounds): void {
  view.setBounds(bounds);
  if (!workbenchWindow || workbenchWindow.isDestroyed() || view.webContents.isDestroyed()) return;
  const hostZoom = workbenchWindow.webContents.getZoomFactor() || 1;
  const fit = shellDevEmbedZoom(bounds.width, bounds.height);
  view.webContents.setZoomFactor(hostZoom * fit);
}

async function ensureShellDevPreviewView(bounds: MusicViewBounds): Promise<WebContentsView | null> {
  if (!workbenchWindow || workbenchWindow.isDestroyed()) return null;
  let view = shellDevPreviewView;
  if (!view || view.webContents.isDestroyed()) {
    view = new WebContentsView({
      webPreferences: {
        ...(fixedHostContext ? {} : {preload:preloadPath()}),
        contextIsolation: true,
        nodeIntegration: false,
        partition: "persist:shell-dev-preview",
      },
    });
    shellDevPreviewView = view;
    wireShellDevPreviewNavigation(view, defaultShellDevPreviewBase());
  }
  const bilibili = bilibiliSearchView;
  if (bilibili && !bilibili.webContents.isDestroyed()) bilibili.setVisible(false);
  workbenchWindow.contentView.addChildView(view);
  applyShellDevPreviewViewBounds(view, bounds);
  view.setVisible(true);
  return view;
}

ipcMain.handle("shell-dev:open-preview", async (event, rawBounds: unknown): Promise<ShellDevOpenResult> => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return { ok: false, message: "工作台不可用" };
  }
  const bounds = boundedMusicViewRect(rawBounds);
  if (!bounds) {
    return { ok: false, message: "预览区域尺寸无效" };
  }
  let pick = await pickShellPreviewLoadUrl();
  shellDevPreviewBaseUrl = pick.url;
  const view = await ensureShellDevPreviewView(bounds);
  if (!view) return { ok: false, message: "无法创建预览视图" };
  wireShellDevPreviewNavigation(view, pick.url);
  let loaded = await loadShellPreviewUrl(view, pick.url);
  const mainDev = defaultShellMainDevBase();
  if (!loaded && pick.url !== mainDev && await isDevServerReachable(mainDev)) {
    loaded = await loadShellPreviewUrl(view, mainDev);
    if (loaded) {
      pick = { url: mainDev, fallback: true, configured: pick.configured };
      shellDevPreviewBaseUrl = mainDev;
      wireShellDevPreviewNavigation(view, mainDev);
    }
  }
  if (!loaded) {
    view.setVisible(false);
    const hint = await isDevServerReachable(mainDev)
      ? `开发服在 ${mainDev}，但嵌入预览失败。下方将尝试页内预览；或点「重新加载预览」。`
      : "无法连接开发服。请用 start-desktop.bat 启动（默认含 5173+5174）；或单独 npm run dev:preview。";
    return {
      ok: false,
      url: pick.url,
      configuredUrl: pick.configured,
      message: hint,
    };
  }
  return {
    ok: true,
    url: pick.url,
    configuredUrl: pick.configured,
    fallbackToMain: pick.fallback,
    message: pick.fallback
      ? `未检测到 ${pick.configured}，已临时嵌入主壳 ${pick.url}。请重启 start-desktop.bat（默认会起 5174）。`
      : undefined,
  };
});

ipcMain.handle("shell-dev:open-popout", async (event): Promise<ShellDevOpenResult> => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return { ok: false, message: "工作台不可用" };
  }
  const pick = await pickShellPreviewLoadUrl();
  const reachable = await resolveReachableDevServerUrl(pick.url);
  if (!reachable) {
    return {
      ok: false,
      configuredUrl: pick.configured,
      message: "预览开发服未就绪。请用 start-desktop.bat 启动（默认含 5174）。",
    };
  }
  let win = shellDevPopoutWindow;
  if (!win || win.isDestroyed()) {
    win = new BrowserWindow({
      width: 1000,
      height: 760,
      minWidth: 720,
      minHeight: 540,
      title: "壳预览 · my-agent",
      autoHideMenuBar: true,
      backgroundColor: windowBackground(),
      icon: (() => {
        const popoutIcon = loadAppIcon(256);
        return popoutIcon.isEmpty() ? undefined : popoutIcon;
      })(),
      webPreferences: {
        ...(fixedHostContext ? {} : {preload:preloadPath()}),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    shellDevPopoutWindow = win;
    wireExternalNavigation(win);
    win.on("closed", () => {
      shellDevPopoutWindow = null;
    });
  }
  try {
    await win.loadURL(reachable);
    win.show();
    win.focus();
  } catch {
    return { ok: false, message: "预览窗口暂时无法打开。" };
  }
  return {
    ok: true,
    url: reachable,
    configuredUrl: pick.configured,
    fallbackToMain: pick.fallback,
    message: pick.fallback
      ? `未检测到 ${pick.configured}，独立窗口已打开主壳 ${reachable}。`
      : undefined,
  };
});

ipcMain.handle("shell-dev:reload-preview", async (event) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return false;
  }
  const view = shellDevPreviewView;
  if (!view || view.webContents.isDestroyed()) return false;
  try {
    await view.webContents.loadURL(shellDevPreviewBaseUrl || defaultShellDevPreviewBase());
    return true;
  } catch {
    return false;
  }
});

ipcMain.handle("shell-dev:set-view-state", (event, rawState: unknown) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) {
    return false;
  }
  const view = shellDevPreviewView;
  if (!view || view.webContents.isDestroyed()) return false;
  if (!rawState || typeof rawState !== "object" || typeof (rawState as { visible?: unknown }).visible !== "boolean") {
    return false;
  }
  const state = rawState as { visible: boolean; bounds?: unknown };
  if (!state.visible) {
    view.setVisible(false);
    return true;
  }
  const bounds = boundedMusicViewRect(state.bounds);
  if (!bounds) {
    view.setVisible(false);
    return false;
  }
  applyShellDevPreviewViewBounds(view, bounds);
  view.setVisible(true);
  return true;
});

ipcMain.handle("music:set-bilibili-view-state", (event, rawState: unknown) => {
  if (!workbenchWindow || workbenchWindow.isDestroyed() || event.sender !== workbenchWindow.webContents) return false;
  const view = bilibiliSearchView;
  if (!view || view.webContents.isDestroyed()) return false;
  if (!rawState || typeof rawState !== "object" || typeof (rawState as { visible?: unknown }).visible !== "boolean") return false;
  const state = rawState as { visible: boolean; bounds?: unknown };
  if (!state.visible) {
    view.setVisible(false);
    return true;
  }
  const bounds = boundedMusicViewRect(state.bounds);
  if (!bounds) {
    view.setVisible(false);
    return false;
  }
  view.setBounds(bounds);
  view.webContents.setZoomFactor(musicPageZoomFactor(bounds.width));
  view.setVisible(true);
  return true;
});

ipcMain.handle("app:open-external", async (_event, raw: unknown) => {
  if (typeof raw !== "string" || !raw.trim()) return false;
  const url = raw.trim();
  if (!/^https?:\/\//i.test(url)) return false;
  await shell.openExternal(url);
  return true;
});

ipcMain.handle("dialog:pick-directory", async () => {
  const parent =
    (workbenchWindow && !workbenchWindow.isDestroyed() ? workbenchWindow : null) ??
    BrowserWindow.getFocusedWindow();
  const result = parent
    ? await dialog.showOpenDialog(parent, {
        title: "选择托管文件夹",
        properties: ["openDirectory", "createDirectory"],
      })
    : await dialog.showOpenDialog({
        title: "选择托管文件夹",
        properties: ["openDirectory", "createDirectory"],
      });
  if (result.canceled || !result.filePaths.length) {
    return null;
  }
  return result.filePaths[0];
});

ipcMain.handle("app:get-downloads-path", () => app.getPath("downloads"));
ipcMain.handle("app:get-desktop-path", () => app.getPath("desktop"));

ipcMain.handle("staging:write-temp", async (_event, name: unknown, data: unknown) => {
  if (typeof name !== "string" || !name.trim()) {
    throw new Error("staging name required");
  }
  const bytes =
    data instanceof Uint8Array
      ? Buffer.from(data)
      : Buffer.isBuffer(data)
        ? data
        : null;
  if (!bytes?.length) {
    throw new Error("staging payload empty");
  }
  const safeName = path.basename(name).replace(/[^\w.\-()+ ]+/g, "_") || "paste.png";
  const dir = fixedHostContext ? path.join(DATA_ROOT,"paste") : path.join(os.tmpdir(), "my-agent-paste");
  mkdirSync(dir, { recursive: true });
  const filePath = path.join(dir, `${Date.now()}-${safeName}`);
  writeFileSync(filePath, bytes);
  return filePath;
});

async function readClipboardNativeImage(): Promise<Electron.NativeImage | null> {
  const imageMimes = ["image/png", "image/jpeg", "image/bmp", "image/webp"];
  for (const mime of imageMimes) {
    if (!(await clipboard.has(mime))) continue;
    const items = await clipboard.read();
    for (const item of items) {
      if (!item.types.includes(mime)) continue;
      const payload = await item.getType(mime);
      if (!(payload instanceof Blob)) continue;
      const image = nativeImage.createFromBuffer(Buffer.from(await payload.arrayBuffer()));
      if (!image.isEmpty()) return image;
    }
  }
  const items = await clipboard.read();
  for (const item of items) {
    const mime = item.types.find((t) => t.startsWith("image/"));
    if (!mime) continue;
    const payload = await item.getType(mime);
    if (!(payload instanceof Blob)) continue;
    const image = nativeImage.createFromBuffer(Buffer.from(await payload.arrayBuffer()));
    if (!image.isEmpty()) return image;
  }
  return null;
}

ipcMain.handle("agent:read-image-data-url", (_event, rawPath: unknown) => {
  if (typeof rawPath !== "string" || !rawPath.trim()) return null;
  return readAgentImageDataUrl(fixedHostContext?.binding.instance_root ?? activeSidecarRoot, rawPath.trim());
});

ipcMain.handle("agent:read-text-preview", (_event, rawPath: unknown) => {
  if (typeof rawPath !== "string" || !rawPath.trim()) return null;
  return readAgentTextPreview(fixedHostContext?.binding.instance_root ?? activeSidecarRoot, rawPath.trim());
});

ipcMain.handle("clipboard:read-image-temp", async () => {
  const image = await readClipboardNativeImage();
  if (!image) return null;
  const dir = fixedHostContext ? path.join(DATA_ROOT,"paste") : path.join(os.tmpdir(), "my-agent-paste");
  mkdirSync(dir, { recursive: true });
  const filePath = path.join(dir, `${Date.now()}-clipboard.png`);
  writeFileSync(filePath, image.toPNG());
  return filePath;
});

ipcMain.handle("constellation:read", () => readConstellationFile());

ipcMain.handle(
  "constellation:write",
  (_event, payload: { version: 1; stars: unknown[]; links: unknown[] }) => {
    if (!payload || payload.version !== 1 || !Array.isArray(payload.stars) || !Array.isArray(payload.links)) {
      throw new Error("invalid constellation payload");
    }
    atomicWriteJson(CONSTELLATION_PATH, payload);
    return true;
  },
);

async function runSidecarStartup(): Promise<void> {
  if (evolutionTestHostContextError) throw evolutionTestHostContextError;
  if (evolutionTestHostContext) {
    const hostConfig = await buildEvolutionTestSupervisorConfig(evolutionTestHostContext);
    evolutionSupervisorHost = await createEvolutionSupervisorHost(hostConfig, { bootstrapRegistry: evolutionSidecarBootstraps });
  }
  if (evolutionTestHostContext && sealedChatH1Fixture) {
    evolutionTestRendererServer = await startEvolutionTestRendererServer(path.join(__dirname, "../dist"));
    if (evolutionTestRendererServer?.origin) {
      process.env.MY_AGENT_WS_ALLOWED_ORIGINS = evolutionTestRendererServer.origin;
    }
  }
  await ensureSidecar();
  if (quitting) return;
  // Start the legacy lane on demand: it and the opt-in desktop must not share a session lock.
  if (legacySandboxLaneAllowed() && !oneClickAutoAvailable()) void ensureSandboxSidecar().catch((error) => console.warn("[sandbox-sidecar] optional start failed:", error));
  if (evolutionTestHostContext) {
    if (!evolutionTestRendererServer) {
      evolutionTestRendererServer = await startEvolutionTestRendererServer(path.join(__dirname, "../dist"));
    }
    if (controlledH1) {
      const renderer = evolutionTestRendererServer;
      const ready = { type: h1Control.ready, host: sidecarInfo?.host ?? "127.0.0.1", port: sidecarInfo?.port ?? 0 };
      process.stdout.write(`${JSON.stringify(sealedChatH1Fixture && renderer ? { ...ready, renderer_host: "127.0.0.1", renderer_port: renderer.port } : ready)}\n`);
    }
  }
}

/** Cold start: prepare workbench behind splash (do not show / dismiss yet). */
async function prepareColdStartWorkbench(): Promise<void> {
  await createWorkbenchWindow();
}

/** Reveal workbench and drop splash only after sidecar is ready (failure path dismisses separately). */
async function revealColdStartWorkbench(): Promise<void> {
  if (wasSplashMinimized()) {
    workbenchWindow?.minimize();
  } else if (shouldActivateAfterSplash()) {
    workbenchWindow?.show();
    workbenchWindow?.focus();
  } else {
    workbenchWindow?.showInactive();
  }
  await dismissOpeningSplash();
}

async function handleSidecarStartupFailure(err: unknown): Promise<void> {
  await dismissOpeningSplash();
  try {
    await closeEvolutionSupervisorHost();
  } catch (closeError) {
    console.error("[evolution] supervisor cleanup failed:", closeError);
  }
  try {
    await closeEvolutionTestRendererServer();
  } catch (closeError) {
    console.error("[evolution] renderer cleanup failed:", closeError);
  }
  stopSidecar();
  console.error("Failed to start Python sidecar or fixed test Host:", err);
  await dialog.showMessageBox({
    type: "error",
    title: "my-agent",
    message: "无法启动会话 sidecar",
    detail: err instanceof Error ? err.message : String(err),
  });
  quitting = true;
  finalizeAppExit();
}

ipcMain.handle("constellation:clear", () => {
  atomicWriteJson(CONSTELLATION_PATH, { version: 1, stars: [], links: [] });
  return true;
});

function reportOneClickChild(message: { type: "renderer-ready" } | { type: "focused"; id: number } | { type: "failed"; code: keyof typeof ONE_CLICK_FAILURES }): void {
  if (process.connected) process.send?.(message, () => {});
}
if (oneClickChildRoot) {
  process.once("disconnect", () => app.quit());
  process.on("message", (raw: unknown) => {
    if (!raw || typeof raw !== "object") return;
    const message = raw as { type?: string; id?: number };
    if (message.type === "shutdown") { void performAppQuit(); return; }
    if (!sidecarOwned || !sidecarAutoToken) return;
    if (message.type === "focus" && typeof message.id === "number" && oneClickRendererMounted) {
      void showAndFocusOneClickWindow().then((focused) => {
        if (focused) reportOneClickChild({ type: "focused", id: message.id! });
        else { reportOneClickChild({ type: "failed", code: "renderer" }); void performAppQuit(); }
      });
    }
  });
}

app.whenReady().then(async () => {
  protocol.handle("agent-media", (request) => {
    const displayRef = displayRefFromAgentMediaUrl(request.url);
    const root = fixedHostContext?.binding.instance_root ?? activeSidecarRoot;
    const abs = displayRef ? resolveDisplayFile(root, displayRef) : null;
    if (!abs || !isDisplayVideoPath(abs)) {
      return new Response(null, { status: 404 });
    }
    return electronNet.fetch(pathToFileURL(abs).href);
  });
  if (!workbenchInstance.ownsInstance || quitting) return;
  const dockIcon = loadAppIcon(256);
  if (!dockIcon.isEmpty() && process.platform === "darwin") {
    app.dock?.setIcon(dockIcon);
  }
  applyApplicationMenu();
  if (oneClickChildRoot) {
    try {
      await runSidecarStartup();
      if (!sidecarOwned || !sidecarAutoToken) throw new Error(ONE_CLICK_FAILURES.sidecar);
    } catch (error) {
      reportOneClickChild({ type: "failed", code: error instanceof Error && error.message === ONE_CLICK_FAILURES.occupied ? "occupied" : "sidecar" });
      await performAppQuit();
      return;
    }
    try {
      await prepareColdStartWorkbench();
      if (!await showAndFocusOneClickWindow()) throw new Error("window not visible and focused");
      reportOneClickChild({ type: "renderer-ready" });
    } catch {
      reportOneClickChild({ type: "failed", code: "renderer" });
      await performAppQuit();
    }
    return;
  }
  buildTray();
  registerShortcuts();

  const splashWork = openingSplashEnabled(Boolean(evolutionTestHostContext))
    ? playOpeningSplash()
    : Promise.resolve();

  try {
    if (evolutionTestHostContext) {
      await runSidecarStartup();
      await prepareColdStartWorkbench();
    } else {
      // Overlap sidecar boot with workbench load; keep splash until sidecar is ready.
      await Promise.all([runSidecarStartup(), prepareColdStartWorkbench()]);
    }
    // Play through the splash if startup is faster; otherwise it holds the last frame until readiness.
    await splashWork;
    if (quitting) return;
    await revealColdStartWorkbench();
  } catch (err) {
    await handleSidecarStartupFailure(err);
    return;
  }
  if(fixedHostContext){fixedHostContext.revalidate();process.stdout.write(JSON.stringify(fixedHostContext.readyFrame())+"\n");}
});

app.on("window-all-closed", () => {
  h1ShutdownStage("window_all_closed");
  if (autoEvolutionQuitPending) return;
  if (quitting && !evolutionHostShutdownInProgress) {
    finalizeAppExit();
  }
});

app.on("before-quit", (event) => {
  h1ShutdownStage("before_quit");
  if (autoEvolutionQuitPending) { event.preventDefault(); return; }
  if(adoptionInProgress){h1ShutdownStage("adoption_blocked");event.preventDefault();return;}
  if (!oneClickChildRoot && !autoEvolutionQuitAttempted && autoEvolutionLauncher.active) {
    event.preventDefault();
    quitting = true;
    if (!autoEvolutionQuitPending) {
      autoEvolutionQuitPending = true;
      void autoEvolutionLauncher.close().then((outcome) => {
        if (outcome.status === "unknown") console.error("[evolution] child Electron shutdown state is unknown after bounded waits");
      }).finally(() => {
        autoEvolutionQuitAttempted = true;
        autoEvolutionQuitPending = false;
        app.quit();
      });
    }
    return;
  }
  if (oneClickChildRoot && sidecar) {
    event.preventDefault();
    if (!autoEvolutionQuitPending) {
      autoEvolutionQuitPending = true;
      quitting = true;
      const window = workbenchWindow;
      if (window && !window.isDestroyed()) {
        window.removeAllListeners("close");
        window.close();
      }
      void stopOneClickSidecarGracefully().finally(() => {
        autoEvolutionQuitPending = false;
        app.quit();
      });
    }
    return;
  }
  quitting = true;
  autoEvolutionLauncher.close();
  globalShortcut.unregisterAll();
  h1ShutdownStage("sidecars_stop_started");
  stopSandboxSidecar();
  stopSidecar();
  h1ShutdownStage("sidecars_stop_finished");
  if (evolutionHostShutdownInProgress) {
    h1ShutdownStage("cleanup_reentry");
    event.preventDefault();
    return;
  }
  if (evolutionSupervisorHost || evolutionTestRendererServer) {
    event.preventDefault();
    evolutionHostShutdownInProgress = true;
    void (async () => {
      h1ShutdownStage("renderer_close_started");
      try { await closeEvolutionTestRendererServer(); h1ShutdownStage("renderer_close_finished"); }
      catch (error) { h1ShutdownStage("renderer_close_failed"); console.error("[evolution] renderer server shutdown failed:", error); }
      h1ShutdownStage("supervisor_close_started");
      try { await closeEvolutionSupervisorHost(); h1ShutdownStage("supervisor_close_finished"); }
      catch (error) { h1ShutdownStage("supervisor_close_failed"); console.error("[evolution] supervisor shutdown failed:", error); }
    })().finally(() => {
      evolutionSidecarBootstraps.clearAll();
      evolutionHostShutdownInProgress = false;
      h1ShutdownStage("quit_reissued");
      app.quit();
    });
  }
});

app.on("will-quit", () => {
  h1ShutdownStage("will_quit");
  globalShortcut.unregisterAll();
});
