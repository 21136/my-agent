$global:oneClickScriptPath = Join-Path $PSScriptRoot 'prepare-one-click.ps1'

Describe 'prepare-one-click trusted path and repeat policy checks' {
    BeforeEach {
        $global:oneClickFixture = Join-Path ($TestDrive) ('one-click-test-' + [guid]::NewGuid().ToString('N'))
        $null = New-Item -ItemType Directory -Path (Join-Path $global:oneClickFixture '.worktrees/sandbox') -Force
        if (Test-Path -LiteralPath $global:oneClickScriptPath) { . $global:oneClickScriptPath -StableRoot $global:oneClickFixture }
    }

    It 'returns an actionable error for a non-Git root without creating a target' {
        $empty = Join-Path ($TestDrive) ('one-click-empty-' + [guid]::NewGuid().ToString('N'))
        $null = New-Item -ItemType Directory -Path $empty
        $output = @(& powershell.exe -NoProfile -NonInteractive -File $global:oneClickScriptPath -StableRoot $empty 2>&1)
        $code = $LASTEXITCODE
        $code | Should Be 1
        ($output -join "`n") | Should Match '(?m)^AUTO_SETUP_ERROR:.*sandbox'
        (Test-Path -LiteralPath (Join-Path (Split-Path $empty -Parent) 'my-agent-auto-target')) | Should Be $false
    }
    It 'resolves only the canonical sandbox and exact sibling target/policy paths' {
        $paths = Resolve-OneClickPaths -StableRoot $global:oneClickFixture
        $paths.SandboxRoot | Should Be ([IO.Path]::GetFullPath((Join-Path $global:oneClickFixture '.worktrees/sandbox')))
        $paths.TargetRoot | Should Be (Join-Path (Split-Path $global:oneClickFixture -Parent) 'my-agent-auto-target')
        $paths.PolicyPath | Should Be (Join-Path $paths.SandboxRoot 'data/self-evolution-auto.policy.json')
    }

    It 'rejects a relative stable root before touching prerequisites' {
        $caught = $false
        try { Resolve-OneClickPaths -StableRoot '.\relative' } catch { $caught = $true }
        $caught | Should Be $true
    }

    It 'accepts an existing policy only when model, target, and image are exactly pinned' {
        $target = Join-Path (Split-Path $global:oneClickFixture -Parent) 'my-agent-auto-target'
        $image = 'sha256:' + ('a' * 64)
        $policy = [ordered]@{
            schema = 'self-evolution-auto.v1'; target_root = $target; model_id = '0x567-flash'; test_image = $image
            editable_files = @('agent-core/execution_lifecycle.py')
            verification_files = @('agent-core/execution_lifecycle.py', 'agent-core/tests/test_execution_lifecycle.py')
            tests = @('agent-core/tests/test_execution_lifecycle.py'); max_attempts = 3; test_timeout_sec = 90
        } | ConvertTo-Json -Depth 4 -Compress
        (Test-OneClickPolicyContent -Content $policy -ExpectedTarget $target -ExpectedImage $image).ModelId | Should Be '0x567-flash'
    }

    It 'rejects a policy that uses an alias instead of the exact registry ID' {
        $target = Join-Path (Split-Path $global:oneClickFixture -Parent) 'my-agent-auto-target'
        $policy = '{"schema":"self-evolution-auto.v1","target_root":"' + $target.Replace('\','\\') + '","model_id":"0x567","test_image":"sha256:' + ('a' * 64) + '","editable_files":["agent-core/execution_lifecycle.py"],"verification_files":["agent-core/execution_lifecycle.py","agent-core/tests/test_execution_lifecycle.py"],"tests":["agent-core/tests/test_execution_lifecycle.py"],"max_attempts":3,"test_timeout_sec":90}'
        $caught = $false
        try { Test-OneClickPolicyContent -Content $policy -ExpectedTarget $target -ExpectedImage ('sha256:' + ('a' * 64)) } catch { $caught = $true }
        $caught | Should Be $true
    }
    It 'accepts the full multi-module profile but rejects extra editable files' {
        $target = Join-Path (Split-Path $global:oneClickFixture -Parent) 'my-agent-auto-target'
        $image = 'sha256:' + ('a' * 64)
        $scope = Get-ExperimentScope MultiModule
        $data = [ordered]@{
            schema='self-evolution-auto.v1'; target_root=$target; model_id='0x567-flash'; test_image=$image
            editable_files=$scope.Editable; verification_files=$scope.Verification; tests=$scope.Tests
            max_attempts=3; test_timeout_sec=90
        }
        (Test-OneClickPolicyContent ($data | ConvertTo-Json -Depth 4) $target $image).ModelId | Should Be '0x567-flash'
        $data.editable_files += 'agent-core/server.py'
        $caught = $false
        try { Test-OneClickPolicyContent ($data | ConvertTo-Json -Depth 4) $target $image } catch { $caught = $true }
        $caught | Should Be $true
    }
}
