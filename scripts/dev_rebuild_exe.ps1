#Requires -Version 5.1
<#
.SYNOPSIS
    Local development build of ExileLens.exe from the latest origin/main, in its own worktree, with the desktop
    shortcut pointing at it.

.DESCRIPTION
    Development convenience only: the official artifact still comes from the Windows release workflow.

    1. git fetch origin;
    2. creates the build worktree (detached) when it does not exist yet, otherwise moves its detached HEAD to the
       target commit. It refuses a worktree that has local changes or sits on a branch, and never touches any
       other checkout;
    3. skips the build when dist\ExileLens\build_stamp.json already records the target commit (use -Force to rebuild);
    4. runs that commit's scripts\build_exe.ps1, which also (re)creates the desktop shortcut.

    It refuses to build while an ExileLens.exe from that worktree's dist folder is running (the files are locked).

.EXAMPLE
    .\scripts\dev_rebuild_exe.ps1
.EXAMPLE
    .\scripts\dev_rebuild_exe.ps1 -Force
#>
param(
    # The build worktree. Default: ExileLens-exe next to the repository's main worktree.
    [string]$WorktreePath = "",
    # What to build. Anything `git rev-parse` accepts; fetched from origin first.
    [string]$Ref = "origin/main",
    # Rebuild even when the existing build already comes from the target commit.
    [switch]$Force,
    # Build without touching the desktop shortcut.
    [switch]$SkipShortcut
)

$ErrorActionPreference = "Stop"

# Runs git and judges it by its exit code only. Git writes warnings to stderr even when it succeeds (for example
# "warning: Empty last update token." when core.fsmonitor is on but its daemon is not running), and under "Stop"
# Windows PowerShell 5.1 turns every native stderr line into a terminating error. So stderr is collected here with a
# local "Continue", shown as a warning, and only a non-zero exit code fails.
function Get-GitResult([string]$Directory, [string[]]$GitArgs) {
    $ErrorActionPreference = "Continue"
    $out = New-Object System.Collections.Generic.List[string]
    $err = New-Object System.Collections.Generic.List[string]
    & git -C $Directory @GitArgs 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { $err.Add($_.ToString()) } else { $out.Add([string]$_) }
    }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = $out.ToArray(); Err = $err.ToArray() }
}

# Invoke-Git <directory> <git arguments...>. A simple function on purpose: $args passes "--quiet" and friends through
# verbatim, where an advanced function would try to bind them as its own parameters.
function Invoke-Git {
    $directory = $args[0]
    $gitArgs = [string[]]@($args | Select-Object -Skip 1)
    $result = Get-GitResult -Directory $directory -GitArgs $gitArgs
    if ($result.Code -ne 0) {
        throw ("git {0} failed in {1} (exit {2}):`n{3}" -f ($gitArgs -join " "), $directory, $result.Code, ($result.Err -join "`n"))
    }
    foreach ($line in $result.Err) { Write-Host "    git: $line" -ForegroundColor DarkYellow }
    return $result.Out
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $WorktreePath) {
    # The first entry of `git worktree list` is the main worktree; place the build worktree next to it.
    $mainWorktree = ((Invoke-Git $RepoRoot worktree list --porcelain) | Select-Object -First 1) -replace '^worktree ', ''
    $WorktreePath = Join-Path (Split-Path -Parent ($mainWorktree -replace '/', '\')) "ExileLens-exe"
}
$WorktreePath = [System.IO.Path]::GetFullPath($WorktreePath)

Write-Host "==> Fetching origin..."
Invoke-Git $RepoRoot fetch --quiet origin | Out-Null
$Target = ((Invoke-Git $RepoRoot rev-parse --verify "$Ref^{commit}") | Select-Object -First 1).Trim()
Write-Host "==> Target: $Ref = $Target"

if (-not (Test-Path -LiteralPath $WorktreePath)) {
    Write-Host "==> Creating build worktree: $WorktreePath"
    Invoke-Git $RepoRoot worktree add --detach $WorktreePath $Target | Out-Null
}
else {
    $top = ((Invoke-Git $WorktreePath rev-parse --show-toplevel) | Select-Object -First 1).Trim() -replace '/', '\'
    if ([System.IO.Path]::GetFullPath($top) -ne $WorktreePath.TrimEnd('\')) {
        throw "$WorktreePath is not the root of a git worktree (its top level is $top)"
    }
    # Exit code 0 = HEAD is a branch; non-zero (detached) is the expected case, so this one is not Invoke-Git.
    if ((Get-GitResult -Directory $WorktreePath -GitArgs @("symbolic-ref", "--quiet", "HEAD")).Code -eq 0) {
        throw "$WorktreePath is on a branch. This script only moves a detached build worktree; pass another -WorktreePath."
    }
    $dirty = Invoke-Git $WorktreePath status --porcelain --untracked-files=normal
    if ($dirty) {
        throw "$WorktreePath has local changes; not moving it:`n$($dirty -join "`n")"
    }
    $current = ((Invoke-Git $WorktreePath rev-parse HEAD) | Select-Object -First 1).Trim()
    if ($current -ne $Target) {
        Write-Host "==> Moving build worktree from $current to $Target"
        Invoke-Git $WorktreePath checkout --quiet --detach $Target | Out-Null
    }
}

$DistDir = Join-Path $WorktreePath "dist\ExileLens"
$ExePath = Join-Path $DistDir "ExileLens.exe"
$StampPath = Join-Path $DistDir "build_stamp.json"

if ((-not $Force) -and (Test-Path -LiteralPath $StampPath) -and (Test-Path -LiteralPath $ExePath)) {
    $stamp = Get-Content -LiteralPath $StampPath -Raw | ConvertFrom-Json
    if ($stamp.git_commit -eq $Target) {
        Write-Host "==> Already built from $Target ($($stamp.version)); nothing to rebuild. Use -Force to rebuild."
        if (-not $SkipShortcut) {
            & (Join-Path $WorktreePath "scripts\create_desktop_shortcut.ps1") -ExePath $ExePath
        }
        return
    }
}

$running = @(Get-Process -Name ExileLens, ExileLensUpdater -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($DistDir, [System.StringComparison]::OrdinalIgnoreCase) })
if ($running.Count -gt 0) {
    throw "ExileLens from $DistDir is running (PID $($running.Id -join ', ')). Close it, then run this again."
}

Write-Host "==> Building in $WorktreePath"
$buildArgs = @{}
if ($SkipShortcut) { $buildArgs["SkipShortcut"] = $true }
& (Join-Path $WorktreePath "scripts\build_exe.ps1") @buildArgs
Write-Host "==> Done: $ExePath (commit $Target)"
