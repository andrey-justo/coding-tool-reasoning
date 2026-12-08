#requires -Version 5.1
#requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('runtime', 'masstransit')]
    [string]$Profile,
    [string]$Root = 'C:\experiment-environment',
    [switch]$ConfirmIsolatedGuest,
    [switch]$BuildBaseline
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (-not $ConfirmIsolatedGuest) {
    throw 'Run only inside a dedicated Windows VM, explicitly passing -ConfirmIsolatedGuest.'
}
$model = (Get-CimInstance Win32_ComputerSystem).Model
if ($model -notmatch 'Virtual Machine|VMware|VirtualBox|KVM|QEMU|HVM domU|Google Compute Engine') {
    throw 'This machine was not recognized as a virtual guest. Shared-host installation is prohibited.'
}
if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    throw 'Use an isolated Windows VM with App Installer/winget already available.'
}
if (-not [System.IO.Path]::IsPathRooted($Root)) {
    throw 'Root must be an absolute guest-local path.'
}
New-Item -ItemType Directory -Path $Root -Force | Out-Null
$manifestPath = Join-Path $Root "$Profile-environment.json"
$manifest = [ordered]@{
    profile = $Profile
    status = 'provisioning'
    started_at = [DateTimeOffset]::UtcNow.ToString('o')
    isolated_guest_acknowledged = $true
    build_requested = [bool]$BuildBaseline
    tests_executed = $false
    packages = @()
}

function Save-Manifest {
    $manifest | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
}

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    Write-Host ("Running: {0} {1}" -f $Executable, ($Arguments -join ' '))
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Executable"
    }
}

function Install-GuestPackage {
    param([string]$Id, [string]$Override)
    $arguments = @(
        'install', '--exact', '--id', $Id, '--source', 'winget',
        '--silent', '--accept-package-agreements', '--accept-source-agreements',
        '--disable-interactivity'
    )
    if ($Override) { $arguments += @('--override', $Override) }
    Invoke-Checked 'winget' $arguments
    $manifest.packages += $Id
    Save-Manifest
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
        [Environment]::GetEnvironmentVariable('Path', 'User')
}

Save-Manifest
try {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Install-GuestPackage 'Git.Git' ''
    }
    if ($Profile -eq 'runtime') {
        Set-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -Value 1
        $repository = 'https://github.com/dotnet/runtime.git'
        $pin = '2e738f3b09eee1bb4911b98b7ef3de80570d307c'
        foreach ($package in @(
            @('python', 'Python.Python.3.11'),
            @('cmake', 'Kitware.CMake'),
            @('ninja', 'Ninja-build.Ninja')
        )) {
            if (-not (Get-Command $package[0] -ErrorAction SilentlyContinue)) {
                Install-GuestPackage $package[1] ''
            }
        }
        $workloads = '--wait --quiet --norestart --add Microsoft.VisualStudio.Workload.VCTools --add Microsoft.VisualStudio.Workload.ManagedDesktopBuildTools --add Microsoft.VisualStudio.Component.VC.CLI.Support --includeRecommended'
    } else {
        $repository = 'https://github.com/MassTransit/MassTransit.git'
        $pin = 'd2b193c70e944ad699514ec659a70bfda01b1eff'
        $workloads = '--wait --quiet --norestart --add Microsoft.VisualStudio.Workload.ManagedDesktopBuildTools --includeRecommended'
    }
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere)) {
        Install-GuestPackage 'Microsoft.VisualStudio.2022.BuildTools' $workloads
    }
    if (-not (Test-Path -LiteralPath $vswhere)) {
        throw 'Visual Studio Build Tools installation is unavailable; reboot the guest if requested and rerun.'
    }
    $msbuild = & $vswhere -latest -products '*' -requires Microsoft.Component.MSBuild -find 'MSBuild\**\Bin\MSBuild.exe' |
        Select-Object -First 1
    if (-not $msbuild) { throw 'MSBuild was not found in the guest.' }
    $manifest.msbuild_version = (& $msbuild -version -nologo | Out-String).Trim()
    if ($Profile -eq 'runtime') {
        $native = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 Microsoft.VisualStudio.Component.VC.CLI.Support -property installationPath
        if (-not $native) { throw 'C++ x86/x64 or C++/CLI tools are missing; modify the guest Build Tools installation and rerun.' }
    } else {
        $feature = Enable-WindowsOptionalFeature -Online -FeatureName MSMQ-Server -All -NoRestart
        if ($feature.RestartNeeded) { throw 'Reboot the isolated guest to finish MSMQ installation, then rerun.' }
        Start-Service -Name MSMQ
        $manifest.msmq_status = (Get-Service -Name MSMQ).Status.ToString()
    }
    $cache = Join-Path $Root "$Profile-cache"
    $worktree = Join-Path $Root "$Profile-worktree"
    if (-not (Test-Path -LiteralPath $cache)) {
        Invoke-Checked 'git' @('clone', '--filter=blob:none', '--no-checkout', '--depth', '1', $repository, $cache)
    }
    $origin = (& git -C $cache remote get-url origin | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $origin -ne $repository) { throw 'Existing cache has an unexpected origin.' }
    Invoke-Checked 'git' @('-C', $cache, 'config', 'core.longpaths', 'true')
    Invoke-Checked 'git' @('-C', $cache, 'fetch', '--depth', '1', 'origin', $pin)
    if (-not (Test-Path -LiteralPath $worktree)) {
        Invoke-Checked 'git' @('-C', $cache, 'worktree', 'add', '--detach', $worktree, $pin)
    }
    $head = (& git -C $worktree rev-parse HEAD | Out-String).Trim()
    $dirty = (& git -C $worktree status --porcelain --untracked-files=no | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $head -ne $pin -or $dirty) {
        throw 'Guest worktree is not pinned and tracked-clean; no reset will be performed.'
    }
    $manifest.repository = $repository
    $manifest.base_commit = $pin
    $manifest.worktree = $worktree
    if ($BuildBaseline) {
        Push-Location $worktree
        try {
            if ($Profile -eq 'runtime') {
                Invoke-Checked $env:ComSpec @('/c', 'build.cmd', 'clr+libs', '-arch', 'x86', '-c', 'Release')
                Invoke-Checked $env:ComSpec @('/c', 'src\tests\build.cmd', 'x86', 'Release', 'generatelayoutonly')
                Invoke-Checked $env:ComSpec @(
                    '/c', 'src\tests\build.cmd', 'x86', 'Release', 'test',
                    'JIT\Regression\CLR-x86-JIT\V1-M10\b05617\b05617.ilproj'
                )
                $hostPath = Join-Path $worktree 'artifacts\tests\coreclr\windows.x86.Release\Tests\Core_Root\corerun.exe'
                if (-not (Test-Path -LiteralPath $hostPath)) { throw 'The x86 CoreCLR test host was not produced.' }
                $manifest.native_test_host = $hostPath
            } else {
                $tools = Join-Path $Root 'tools'
                New-Item -ItemType Directory -Path $tools -Force | Out-Null
                $nuget = Join-Path $tools 'nuget.exe'
                if (-not (Test-Path -LiteralPath $nuget)) {
                    Invoke-WebRequest 'https://dist.nuget.org/win-x86-commandline/latest/nuget.exe' -OutFile $nuget -UseBasicParsing
                }
                if ((Get-AuthenticodeSignature -LiteralPath $nuget).Status -ne 'Valid') {
                    throw 'NuGet executable signature validation failed.'
                }
                $manifest.nuget_sha256 = (Get-FileHash -LiteralPath $nuget -Algorithm SHA256).Hash
                $manifest.nuget_version = (Get-Item -LiteralPath $nuget).VersionInfo.FileVersion
                Invoke-Checked $nuget @('restore', 'src\MassTransit.sln', '-PackagesDirectory', 'src\packages', '-NonInteractive')
                Invoke-Checked $nuget @('install', 'Microsoft.NETFramework.ReferenceAssemblies.net40', '-Version', '1.0.3', '-OutputDirectory', $tools, '-NonInteractive')
                Invoke-Checked $nuget @('install', 'NUnit.Runners', '-Version', '2.6.4', '-OutputDirectory', $tools, '-NonInteractive')
                $references = Join-Path $tools 'Microsoft.NETFramework.ReferenceAssemblies.net40.1.0.3\build'
                Invoke-Checked $msbuild @(
                    'src\Transports\MassTransit.Transports.Msmq.Tests\MassTransit.Transports.Msmq.Tests.csproj',
                    '/m:2', '/p:Configuration=Debug', "/p:TargetFrameworkRootPath=$references"
                )
                $manifest.test_runner = Join-Path $tools 'NUnit.Runners.2.6.4\tools\nunit-console-x86.exe'
                if (-not (Test-Path -LiteralPath $manifest.test_runner)) { throw 'The legacy x86 NUnit runner was not installed.' }
            }
        } finally { Pop-Location }
    }
    $manifest.status = 'provisioned-not-test-qualified'
    $manifest.finished_at = [DateTimeOffset]::UtcNow.ToString('o')
    Save-Manifest
} catch {
    $manifest.status = 'failed'
    $manifest.error = $_.Exception.Message
    Save-Manifest
    throw
}
