import { execFile } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { promisify } from "node:util";

export type OwnedTreeStopResult =
  | { status: "exited" }
  | { status: "not-running" }
  | { status: "unknown"; message: string };

const launched = new WeakMap<ChildProcess, [number, number]>();
export function rememberAgentChild(child: ChildProcess, beforeSpawn: number): void {
  launched.set(child, [beforeSpawn, Date.now()]);
}

const execFileAsync = promisify(execFile);

const windowsTreeStopScript = String.raw`
$ErrorActionPreference = 'Stop'
$rootPid = [int]$env:MY_AGENT_OWNED_ROOT_PID
$all = @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, CreationDate)
$root = $all | Where-Object { $_.ProcessId -eq $rootPid } | Select-Object -First 1
if (-not $root -or $root.ParentProcessId -ne [int]$env:MY_AGENT_HOST_PID) { throw 'Unverified root' }
$pin = Get-Process -Id $rootPid -ErrorAction Stop
$null = $pin.Handle
$born = ([DateTimeOffset]$pin.StartTime).ToUnixTimeMilliseconds()
if ($born -lt ([long]$env:MY_AGENT_MIN_MS - 20) -or $born -gt ([long]$env:MY_AGENT_MAX_MS + 20)) { throw 'Child identity changed' }
$tree = @{}
$tree[$rootPid] = $root.CreationDate
$queue = [System.Collections.Generic.Queue[int]]::new()
$queue.Enqueue($rootPid)
while ($queue.Count -gt 0) {
  $parentId = $queue.Dequeue()
  foreach ($p in $all) {
    if ($p.ParentProcessId -ne $parentId) { continue }
    $id = [int]$p.ProcessId
    if ($id -le 0 -or $tree.ContainsKey($id) -or !$p.CreationDate -or $p.CreationDate -lt $tree[$parentId]) { throw 'Ambiguous child tree' }
    $tree[$id] = $p.CreationDate
    $queue.Enqueue($id)
  }
}
if ($pin.HasExited) { throw 'Root exited during verification' }
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'
& $taskkill /PID $rootPid /T /F *> $null
$killCode = $LASTEXITCODE
$deadline = [DateTime]::UtcNow.AddSeconds(8)
do {
  $remaining = @(Get-CimInstance Win32_Process | Where-Object { $tree.ContainsKey([int]$_.ProcessId) -and $tree[[int]$_.ProcessId] -eq $_.CreationDate })
  if ($remaining.Count -eq 0 -and $killCode -eq 0 -and $pin.HasExited) { @{ status = 'exited' } | ConvertTo-Json -Compress; exit 0 }
  Start-Sleep -Milliseconds 100
} while ([DateTime]::UtcNow -lt $deadline)
@{ status = 'unknown'; message = "owned process tree did not exit; taskkill code $killCode" } | ConvertTo-Json -Compress
`;

async function runWindowsTreeStop(rootPid: number, times: [number, number]): Promise<OwnedTreeStopResult> {
  try {
    const { stdout } = await execFileAsync("powershell.exe", ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", windowsTreeStopScript], {
      windowsHide: true,
      timeout: 12_000,
      maxBuffer: 16 * 1024,
      env: { ...process.env, MY_AGENT_OWNED_ROOT_PID: String(rootPid), MY_AGENT_HOST_PID: String(process.pid), MY_AGENT_MIN_MS: String(times[0]), MY_AGENT_MAX_MS: String(times[1]) },
    });
    const result = JSON.parse(stdout.trim()) as { status?: unknown; message?: unknown };
    if (result.status === "exited") return { status: "exited" };
    return { status: "unknown", message: typeof result.message === "string" ? result.message : "process-tree termination was not confirmed" };
  } catch {
    return { status: "unknown", message: "could not verify or terminate the owned process tree" };
  }
}

/** Terminates only the tree rooted at the exact ChildProcess spawned by this Electron host. */
export async function stopOwnedAgentProcessTree(child: ChildProcess | null, platform = process.platform): Promise<OwnedTreeStopResult> {
  if (!child) return { status: "not-running" };
  if (child.exitCode !== null || child.signalCode !== null) return { status: "exited" };
  if (!Number.isInteger(child.pid) || child.pid! <= 0) return { status: "unknown", message: "owned sidecar PID is unavailable" };
  if (platform !== "win32") return { status: "unknown", message: "strict owned process-tree termination is unavailable on this platform" };
  const times = launched.get(child);
  if (!times) return { status: "unknown", message: "缺少启动记录，未终止进程。" };
  return runWindowsTreeStop(child.pid!, times);
}
