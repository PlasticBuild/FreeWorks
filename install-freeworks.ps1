<#
.SYNOPSIS
    Installs FreeWorks into your FreeCAD user Mod folder.

.DESCRIPTION
    Close FreeCAD, unzip the FreeWorks release, then run this script from the unzipped FreeWorks folder:

        powershell -ExecutionPolicy Bypass -File .\install-freeworks.ps1

    Where it installs, first rule that applies:
      1. -Target <folder>
      2. the FREEWORKS_DIR environment variable
      3. the Mod folder of the user folder FreeCAD itself reports (FreeCADCmd, FreeCAD.getUserAppDataDir())
      4. the newest %APPDATA%\FreeCAD\v<major>-<minor> folder, else %APPDATA%\FreeCAD\v26-3

    -Target and FREEWORKS_DIR may name the Mod folder (FreeWorks goes inside it) or the FreeWorks folder itself.
    No drive letter is assumed anywhere: every default comes from %APPDATA% or from FreeCAD.

    An existing FreeWorks folder is moved to <FreeCAD user folder>\FreeWorks-backups\ (outside Mod, so FreeCAD
    does not load it twice). Nothing is deleted.

.PARAMETER Target
    Mod folder, or FreeWorks folder, to install into. Overrides FREEWORKS_DIR.

.PARAMETER FreeCADCmd
    Full path of FreeCADCmd.exe, if the script cannot find it by itself.

.PARAMETER Source
    The unzipped FreeWorks folder. Default: the folder this script is in, or a FreeWorks folder next to it.

.PARAMETER NoFreeCADQuery
    Do not run FreeCADCmd to ask for the user folder; use %APPDATA% only.

.PARAMETER DryRun
    Print what would happen and change nothing.
#>
[CmdletBinding()]
param(
    [string]$Target,
    [string]$FreeCADCmd,
    [string]$Source,
    [switch]$NoFreeCADQuery,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

function Write-Step([string]$Text) { Write-Host "FreeWorks setup: $Text" }

function Resolve-FullPath([string]$Path) {
    $expanded = [Environment]::ExpandEnvironmentVariables($Path.Trim().Trim('"'))
    # GetFullPath does not care whether the drive exists, so a missing drive reaches the clear message below.
    if (-not [System.IO.Path]::IsPathRooted($expanded)) { $expanded = Join-Path (Get-Location).ProviderPath $expanded }
    return [System.IO.Path]::GetFullPath($expanded)
}

function Get-VersionKey([string]$Name) {
    # v26-3 -> 26.3 ; anything else sorts last
    if ($Name -match '^v(\d+)-(\d+)$') { return [version]("{0}.{1}" -f $Matches[1], $Matches[2]) }
    return [version]'0.0'
}

function Find-FreeCADCmd {
    foreach ($name in 'FreeCADCmd.exe', 'freecadcmd.exe', 'FreeCADCmd', 'freecadcmd') {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { return $cmd.Source }
    }
    $roots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramW6432)
    if ($env:LOCALAPPDATA) { $roots += (Join-Path $env:LOCALAPPDATA 'Programs') }
    $found = @()
    foreach ($root in ($roots | Where-Object { $_ } | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        foreach ($dir in Get-ChildItem -LiteralPath $root -Directory -Filter 'FreeCAD*' -ErrorAction SilentlyContinue) {
            foreach ($exe in 'FreeCADCmd.exe', 'freecadcmd.exe') {
                $p = Join-Path (Join-Path $dir.FullName 'bin') $exe
                if (Test-Path -LiteralPath $p) { $found += Get-Item -LiteralPath $p; break }
            }
        }
    }
    # Newest FreeCAD first (folder names such as "FreeCAD 26.3", "FreeCAD 1.1").
    $best = $found | Sort-Object -Descending -Property @{ Expression = {
            $m = [regex]::Match($_.Directory.Parent.Name, '(\d+)\.(\d+)')
            if ($m.Success) { [version]("{0}.{1}" -f $m.Groups[1].Value, $m.Groups[2].Value) } else { [version]'0.0' }
        } } | Select-Object -First 1
    if ($best) { return $best.FullName }
    return $null
}

function Get-FreeCADUserDir([string]$Exe) {
    try {
        $out = & $Exe -c "import FreeCAD; print('FWUSERDIR=' + FreeCAD.getUserAppDataDir())" 2>$null
        foreach ($line in @($out)) {
            if ("$line" -match '^FWUSERDIR=(.+)$') { return $Matches[1].Trim() }
        }
    } catch {
        Write-Step "could not ask FreeCAD for its user folder ($($_.Exception.Message))."
    }
    return $null
}

function Get-DefaultUserDir {
    if ($env:APPDATA) { $base = Join-Path $env:APPDATA 'FreeCAD' }
    elseif ($env:XDG_DATA_HOME) { $base = Join-Path $env:XDG_DATA_HOME 'FreeCAD' }
    else { $base = Join-Path (Join-Path (Join-Path $HOME '.local') 'share') 'FreeCAD' }
    if (Test-Path -LiteralPath $base) {
        $newest = Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^v\d+-\d+$' } |
            Sort-Object -Descending -Property @{ Expression = { Get-VersionKey $_.Name } } |
            Select-Object -First 1
        if ($newest) { return $newest.FullName }
    }
    return (Join-Path $base 'v26-3')
}

# --- source -------------------------------------------------------------------------------------------------------
if ($Source) { $Source = Resolve-FullPath $Source }
elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'InitGui.py')) { $Source = $PSScriptRoot }
else { $Source = Join-Path $PSScriptRoot 'FreeWorks' }
if (-not (Test-Path -LiteralPath (Join-Path $Source 'InitGui.py'))) {
    throw "Put this script inside the unzipped FreeWorks folder, or next to it, or pass -Source <folder> (InitGui.py was not found in $Source)."
}

# --- target -------------------------------------------------------------------------------------------------------
$freecadUserDir = $null
if (-not $NoFreeCADQuery) {
    $exe = $FreeCADCmd
    if (-not $exe) { $exe = Find-FreeCADCmd }
    if ($exe) {
        Write-Step "asking FreeCAD for its user folder ($exe)."
        $freecadUserDir = Get-FreeCADUserDir $exe
    } else {
        Write-Step 'FreeCADCmd was not found; using %APPDATA%\FreeCAD instead.'
    }
}

if ($Target) { $chosen = $Target; $why = '-Target' }
elseif ($env:FREEWORKS_DIR) { $chosen = $env:FREEWORKS_DIR; $why = 'FREEWORKS_DIR' }
elseif ($freecadUserDir) { $chosen = [System.IO.Path]::Combine($freecadUserDir, 'Mod'); $why = 'FreeCAD user folder' }
else { $chosen = Join-Path (Get-DefaultUserDir) 'Mod'; $why = 'default %APPDATA% folder' }

# From here on only [System.IO.Path] is used on the target: PowerShell's Join-Path and Split-Path fail with
# "Cannot find drive" when the path names a drive that does not exist, before any useful message can be shown.
$chosen = (Resolve-FullPath $chosen).TrimEnd('\', '/')
if ([System.IO.Path]::GetFileName($chosen) -ieq 'FreeWorks') { $Dest = $chosen }
else { $Dest = [System.IO.Path]::Combine($chosen, 'FreeWorks') }
$ModDir = [System.IO.Path]::GetDirectoryName($Dest)
$UserDir = [System.IO.Path]::GetDirectoryName($ModDir)

# A drive or share that does not exist gives a clear message, never a half-made folder.
$root = [System.IO.Path]::GetPathRoot($Dest)
if ($root -and -not (Test-Path -LiteralPath $root)) {
    throw "The target $Dest is on $root, which does not exist on this computer. Set FREEWORKS_DIR (or -Target) to a folder on a drive you have, or leave it unset to use FreeCAD's own Mod folder."
}

if ((Resolve-FullPath $Source).TrimEnd('\', '/') -ieq $Dest.TrimEnd('\', '/')) {
    Write-Step "FreeWorks is already in place at $Dest. Nothing to do."
    return
}

Write-Step "source  $Source"
Write-Step "target  $Dest  (from $why)"
if ($freecadUserDir) {
    $freecadMod = [System.IO.Path]::Combine($freecadUserDir, 'Mod')
    if ((Resolve-FullPath $freecadMod).TrimEnd('\', '/') -ine $ModDir.TrimEnd('\', '/')) {
        Write-Warning "FreeCAD loads add-ons from $freecadMod. The target above is elsewhere, so FreeCAD will not see it unless you point FreeCAD there yourself."
    }
}

$running = Get-Process -Name 'FreeCAD', 'freecad' -ErrorAction SilentlyContinue
if ($running -and -not $DryRun) {
    throw 'FreeCAD is running. Close it and run this script again.'
}

$backup = $null
if (Test-Path -LiteralPath $Dest) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backup = [System.IO.Path]::Combine($UserDir, 'FreeWorks-backups', "FreeWorks-$stamp")
    Write-Step "an existing FreeWorks folder will be moved to $backup"
}

if ($DryRun) {
    Write-Step 'dry run: nothing was changed.'
    return
}

if ($backup) {
    New-Item -ItemType Directory -Force -Path ([System.IO.Path]::GetDirectoryName($backup)) | Out-Null
    Move-Item -LiteralPath $Dest -Destination $backup
}
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
Get-ChildItem -LiteralPath $Source -Force | Where-Object { $_.Name -ne '.git' } | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $Dest -Recurse -Force
}

if (-not (Test-Path -LiteralPath ([System.IO.Path]::Combine($Dest, 'InitGui.py')))) {
    throw "Copy finished but $Dest\InitGui.py is missing. Please report this."
}
Write-Step "installed. Start FreeCAD to use FreeWorks."
