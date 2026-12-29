param(
    [string]$SandboxBranch = "experiment/sandbox"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$SandboxPath = Join-Path $RepoRoot ".worktrees\sandbox"

function Invoke-Git([string]$Directory, [string[]]$Arguments) {
    $output = & git -C $Directory @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "git $($Arguments -join ' ') failed in '$Directory': $output"
    }
    return ($output | Out-String).Trim()
}

function Get-CanonicalDirectory([string]$Path) {
    return (Resolve-Path -LiteralPath $Path).Path.TrimEnd('\', '/')
}

if (-not (Test-Path -LiteralPath $SandboxPath -PathType Container)) {
    Write-Host "[sync] Sandbox missing. Run scripts/init-sandbox.bat first." -ForegroundColor Red
    exit 1
}

try {
    $stableRoot = Get-CanonicalDirectory (Invoke-Git $RepoRoot @('rev-parse', '--show-toplevel'))
    $sandboxRoot = Get-CanonicalDirectory (Invoke-Git $SandboxPath @('rev-parse', '--show-toplevel'))
    $stableBranch = Invoke-Git $stableRoot @('symbolic-ref', '--quiet', '--short', 'HEAD')
    $actualSandboxBranch = Invoke-Git $sandboxRoot @('symbolic-ref', '--quiet', '--short', 'HEAD')
    $stableCommon = Get-CanonicalDirectory (Invoke-Git $stableRoot @('rev-parse', '--path-format=absolute', '--git-common-dir'))
    $sandboxCommon = Get-CanonicalDirectory (Invoke-Git $sandboxRoot @('rev-parse', '--path-format=absolute', '--git-common-dir'))
} catch {
    Write-Host "[sync] FAIL: cannot verify stable/sandbox Git identity: $_" -ForegroundColor Red
    exit 1
}

$expectedSandbox = [System.IO.Path]::GetFullPath($SandboxPath).TrimEnd('\', '/')
if (-not [string]::Equals($sandboxRoot, $expectedSandbox, [System.StringComparison]::OrdinalIgnoreCase)) {
    Write-Host "[sync] FAIL: sandbox path mismatch. Expected '$expectedSandbox', actual worktree is '$sandboxRoot'." -ForegroundColor Red
    exit 1
}
if ($actualSandboxBranch -ne $SandboxBranch) {
    Write-Host "[sync] FAIL: sandbox branch mismatch. Expected '$SandboxBranch', actual '$actualSandboxBranch'." -ForegroundColor Red
    exit 1
}
if (-not [string]::Equals($stableCommon, $sandboxCommon, [System.StringComparison]::OrdinalIgnoreCase)) {
    Write-Host "[sync] FAIL: stable and sandbox do not share a Git common repository ('$stableCommon' vs '$sandboxCommon')." -ForegroundColor Red
    exit 1
}

$stableHead = Invoke-Git $stableRoot @('rev-parse', '--verify', 'HEAD')
$sandboxHead = Invoke-Git $sandboxRoot @('rev-parse', '--verify', 'HEAD')
$productPaths = @('agent-core', 'desktop', 'docs', 'protocol', 'scripts', 'evolve/tools', 'evolve/skills',
    'evolve/tool-catalog', 'AGENTS.md', 'README.md', '.gitignore', 'start-desktop.bat', 'init-sandbox.bat',
    'check-stable-before-sandbox-merge.bat', 'sync-sandbox-worktree.bat')
foreach ($root in @($stableRoot, $sandboxRoot)) {
    $changes = Invoke-Git $root (@('status', '--porcelain=v1', '--untracked-files=all', '--') + $productPaths)
    if ($changes) {
        Write-Host "[sync] BLOCKED: uncommitted product files in $root are NOT included in Git sync. No changes made." -ForegroundColor Yellow
        Write-Host $changes
        exit 2
    }
}
$ahead = Invoke-Git $stableRoot @('rev-list', '--count', "$sandboxHead..$stableHead")
if ($ahead -eq '0') {
    Write-Host "[sync] OK: sandbox already contains stable commit $stableHead."
    exit 0
}

Write-Host "[sync] Fast-forwarding stable branch '$stableBranch' ($stableHead) into sandbox '$SandboxBranch' at '$sandboxRoot' ($ahead commits)..."
& git -C $sandboxRoot merge --ff-only $stableHead
if ($LASTEXITCODE -ne 0) {
    Write-Host '[sync] FAIL: sandbox is diverged or cannot fast-forward; no merge was created. Preserve both sides and resolve manually.' -ForegroundColor Red
    exit 1
}

Write-Host '[sync] Done. Restart start-desktop.bat so 5174 picks up the synced tree.'
