[CmdletBinding(SupportsShouldProcess)]
param([Parameter(Mandatory)][ValidateSet('Lifecycle','MultiModule')][string]$Scope)
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $PSScriptRoot 'prepare-one-click.ps1') -StableRoot $repo
$paths = Resolve-OneClickPaths $repo
Assert-NoReparsePath $paths.PolicyPath
Assert-IndependentTarget (Get-RequiredCommand 'git') $paths.TargetRoot $repo
$image = Get-DockerImageId (Get-RequiredCommand 'docker') 'my-agent-auto-verifier:pytest-8.3.5' $repo
$original = [IO.File]::ReadAllText($paths.PolicyPath)
$null = Test-OneClickPolicyContent $original $paths.TargetRoot $image
$policy = ConvertFrom-Json -InputObject $original
$files = Get-ExperimentScope $Scope
$policy.editable_files = $files.Editable
$policy.tests = $files.Tests
$policy.verification_files = $files.Verification
$content = ConvertTo-Json -InputObject $policy -Depth 4
$null = Test-OneClickPolicyContent $content $paths.TargetRoot $image
if ($PSCmdlet.ShouldProcess($paths.PolicyPath, "Select $Scope experiment policy ($($files.Editable -join ', '))")) {
    $tmp = $paths.PolicyPath + '.' + [guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllText($tmp, $content, [Text.UTF8Encoding]::new($false))
        if ([IO.File]::ReadAllText($paths.PolicyPath) -cne $original) { throw 'Policy changed during scope selection.' }
        [IO.File]::Replace($tmp, $paths.PolicyPath, ($tmp + '.bak'))
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
    }
}
