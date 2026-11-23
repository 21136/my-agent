import type { ChildProcess } from "node:child_process";
import { spawn as nodeSpawn } from "node:child_process";
import path from "node:path";

export type McpTransport = "stdio" | "streamable-http";
export type McpSettingsStatus = "not_configured" | "disabled" | "invalid" | "configured" | "unsupported";
export type McpSettingsPublicStatus = {
  status: McpSettingsStatus;
  services: Array<{ name: string; transport: McpTransport }>;
};
export type McpSettingsProbeResponse = {
  status: "connected" | "failed" | "changed" | "cancelled" | "unsupported" | "busy";
  tool_count?: number;
};
export type McpSettingsRuntime = {
  root: string;
  python: string;
  env: NodeJS.ProcessEnv;
  child: ChildProcess | object;
  window: object;
};
type ProbePrivateStatus = McpSettingsPublicStatus & { revision?: string };
type ProbeOptions = { python: string; root: string; env: NodeJS.ProcessEnv; args: string[] };
type ProbeRunner = (options: ProbeOptions) => Promise<unknown | null>;

const REVISION = /^[a-f0-9]{64}$/;
const SERVICE_NAME = /^[\p{L}\p{N}._-]{1,128}$/u;
const MAX_OUTPUT_BYTES = 64 * 1024;
const STATUS_PROBE_TIMEOUT_MS = 10_000;
const TEST_PROBE_TIMEOUT_MS = 125_000;

function parseJsonLine(value: string): unknown {
  const lines = value.trim().split(/\r?\n/);
  if (lines.length !== 1 || !lines[0]) return null;
  try { return JSON.parse(lines[0]) as unknown; } catch { return null; }
}

function parsePrivateStatus(value: unknown): ProbePrivateStatus | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const item = value as Record<string, unknown>;
  if (!( ["not_configured", "disabled", "invalid", "configured", "unsupported"] as unknown[]).includes(item.status)
      || !Array.isArray(item.services) || item.services.length > 128
      || Object.keys(item).some((key) => !["status", "services", "revision"].includes(key))) return null;
  const services: Array<{ name: string; transport: McpTransport }> = [];
  const names = new Set<string>();
  for (const entry of item.services) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
    const service = entry as Record<string, unknown>;
    if (Object.keys(service).some((key) => !["name", "transport"].includes(key))
        || typeof service.name !== "string" || !SERVICE_NAME.test(service.name)
        || names.has(service.name)
        || (service.transport !== "stdio" && service.transport !== "streamable-http")) return null;
    names.add(service.name);
    services.push({ name: service.name, transport: service.transport });
  }
  if (item.revision !== undefined && (typeof item.revision !== "string" || !REVISION.test(item.revision))) return null;
  if (item.status === "configured" && !item.revision) return null;
  if (item.status !== "configured" && item.revision !== undefined) return null;
  return { status: item.status as McpSettingsStatus, services, ...(item.revision ? { revision: item.revision } : {}) };
}

function parseTestResult(value: unknown): McpSettingsProbeResponse | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const item = value as Record<string, unknown>;
  const allowed = ["connected", "failed", "changed", "cancelled", "unsupported", "busy"];
  if (!allowed.includes(String(item.status)) || Object.keys(item).some((key) => !["status", "tool_count"].includes(key))) return null;
  if (item.status === "connected") {
    if (!Number.isSafeInteger(item.tool_count) || (item.tool_count as number) < 0 || (item.tool_count as number) > 10_000) return null;
    return { status: "connected", tool_count: item.tool_count as number };
  }
  if (item.tool_count !== undefined) return null;
  return { status: item.status as McpSettingsProbeResponse["status"] };
}

/** Run only the fixed in-root probe script. Output is bounded and never logged. */
export function runMcpSettingsProbe(options: ProbeOptions, spawnProcess: typeof nodeSpawn = nodeSpawn): Promise<unknown | null> {
  if (!path.isAbsolute(options.root) || !path.isAbsolute(options.python)) return Promise.resolve(null);
  const script = path.join(options.root, "agent-core", "mcp_settings_probe.py");
  return new Promise((resolve) => {
    let child: ChildProcess;
    try {
      child = spawnProcess(options.python, ["-B", script, "--root", options.root, ...options.args], {
        cwd: options.root, env: options.env, windowsHide: true, shell: false, stdio: ["ignore", "pipe", "pipe"],
      });
    } catch { resolve(null); return; }
    let stdout = "";
    let outputBytes = 0;
    let settled = false;
    const finish = (value: unknown | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      resolve(value);
    };
    const timeout = setTimeout(() => {
      try { child.kill(); } catch { /* bounded probe cleanup */ }
      finish(null);
    }, options.args[0] === "test" ? TEST_PROBE_TIMEOUT_MS : STATUS_PROBE_TIMEOUT_MS);
    child.stdout?.on("data", (chunk: Buffer | string) => {
      const text = Buffer.isBuffer(chunk) ? chunk.toString("utf8") : chunk;
      outputBytes += Buffer.byteLength(text);
      if (outputBytes > MAX_OUTPUT_BYTES) {
        try { child.kill(); } catch { /* bounded probe cleanup */ }
        finish(null);
      } else stdout += text;
    });
    // stderr is intentionally consumed and discarded: configuration and transport errors can contain secrets.
    child.stderr?.on("data", () => undefined);
    child.once("error", () => finish(null));
    child.once("close", (code) => finish(code === 0 ? parseJsonLine(stdout) : null));
  });
}

export function createMcpSettingsIpcService<E>(deps: {
  isTrusted(event: E): boolean;
  captureRuntime(event: E): McpSettingsRuntime | null;
  isCurrent(event: E, runtime: McpSettingsRuntime): boolean;
  runProbe(runtime: McpSettingsRuntime, args: string[]): Promise<unknown | null>;
  requestDiscoveryConsent(event: E, service: { name: string; transport: McpTransport }): Promise<boolean>;
}) {
  let testInFlight = false;
  const unsupported: McpSettingsPublicStatus = { status: "unsupported", services: [] };
  const cancelled: McpSettingsProbeResponse = { status: "cancelled" };

  async function getStatus(event: E): Promise<McpSettingsPublicStatus> {
    if (!deps.isTrusted(event)) return unsupported;
    const runtime = deps.captureRuntime(event);
    if (!runtime) return unsupported;
    try {
      const result = parsePrivateStatus(await deps.runProbe(runtime, ["status"]));
      if (!deps.isCurrent(event, runtime)) return unsupported;
      return result ? { status: result.status, services: result.services } : { status: "invalid", services: [] };
    } catch { return { status: "invalid", services: [] }; }
  }

  async function testService(event: E, rawName: unknown): Promise<McpSettingsProbeResponse> {
    if (!deps.isTrusted(event) || typeof rawName !== "string" || !SERVICE_NAME.test(rawName)) return { status: "unsupported" };
    if (testInFlight) return { status: "busy" };
    const runtime = deps.captureRuntime(event);
    if (!runtime) return { status: "unsupported" };
    testInFlight = true;
    try {
      const before = parsePrivateStatus(await deps.runProbe(runtime, ["status"]));
      if (!deps.isCurrent(event, runtime)) return { status: "changed" };
      if (!before || before.status !== "configured" || !before.revision) return { status: "failed" };
      const service = before.services.find((item) => item.name === rawName);
      if (!service) return { status: "changed" };
      let consent = false;
      try { consent = await deps.requestDiscoveryConsent(event, service); } catch { consent = false; }
      if (!consent) return cancelled;
      if (!deps.isCurrent(event, runtime)) return { status: "changed" };
      const result = parseTestResult(await deps.runProbe(runtime, ["test", `--name=${service.name}`, "--revision", before.revision]));
      if (!deps.isCurrent(event, runtime)) return { status: "changed" };
      return result ?? { status: "failed" };
    } catch { return { status: "failed" }; }
    finally { testInFlight = false; }
  }
  return { getStatus, testService };
}



export function buildMcpDiscoveryConfirmation(service: { name: string; transport: McpTransport }) {
  const localRemote = service.transport === "stdio" ? "本地服务" : "远程服务";
  return {
    title: "确认测试 MCP 连接",
    message: `是否允许测试 MCP 服务“${service.name}”（${localRemote}）？`,
    detail: "此操作仅会启动已配置的 MCP 服务并发现工具列表，不会调用任何业务工具。请仅在信任此服务时继续。",
    buttons: ["允许测试", "取消"],
    defaultId: 1,
    cancelId: 1,
    noLink: true,
  };
}



