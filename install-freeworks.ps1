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
    # "F:" alone means "the current folder on F:" to Windows; a person typing it means the drive itself.
    if ($expanded -match '^[A-Za-z]:$') { $expanded += [System.IO.Path]::DirectorySeparatorChar }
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
    # The program that opens .FCStd files (also finds FreeCAD installed outside Program Files, if it registered).
    foreach ($key in 'HKCU:\Software\Classes\FreeCAD.Document\shell\open\command',
                     'HKLM:\Software\Classes\FreeCAD.Document\shell\open\command') {
        try {
            $cmdLine = (Get-ItemProperty -LiteralPath $key -ErrorAction Stop).'(default)'
            if ($cmdLine -match '^\s*"?([^"]+?\.exe)') {
                $bin = [System.IO.Path]::GetDirectoryName($Matches[1])
                foreach ($exe in 'FreeCADCmd.exe', 'freecadcmd.exe') {
                    $p = [System.IO.Path]::Combine($bin, $exe)
                    if (Test-Path -LiteralPath $p) { $found += Get-Item -LiteralPath $p; break }
                }
            }
        } catch { }
    }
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
        $out = & $Exe -c "import FreeCAD; print('FWUSERDIR=' + FreeCAD.getUserAppDataDir()); print('FWVERSION=' + '.'.join(FreeCAD.Version()[:2]))" 2>$null
        $info = @{ Dir = $null; Version = [version]'0.0' }
        foreach ($line in @($out)) {
            if ("$line" -match '^FWUSERDIR=(.+)$') { $info.Dir = $Matches[1].Trim() }
            elseif ("$line" -match '^FWVERSION=(\d+)\.(\d+)') { $info.Version = [version]("{0}.{1}" -f $Matches[1], $Matches[2]) }
        }
        if ($info.Dir) { return $info }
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
        # Only a folder of FreeCAD 26.3 or newer: never the folder of an older FreeCAD (v1-1 and so on).
        $newest = Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^v\d+-\d+$' -and (Get-VersionKey $_.Name) -ge $MinFreeCAD } |
            Sort-Object -Descending -Property @{ Expression = { Get-VersionKey $_.Name } } |
            Select-Object -First 1
        if ($newest) { return $newest.FullName }
    }
    return (Join-Path $base 'v26-3')
}

# FreeWorks 0.5.x is made for FreeCAD 26.3.
$MinFreeCAD = [version]'26.3'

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
        $info = Get-FreeCADUserDir $exe
        if ($info -and $info.Version -lt $MinFreeCAD) {
            # Usually an older FreeCAD next to a newer portable one: never install into the old one's folder silently.
            Write-Warning (("That is FreeCAD {0}; this FreeWorks needs FreeCAD {1} or newer, so its folder is not used. " +
                "If FreeCAD {1} is installed somewhere else (for example a portable copy), run again with " +
                "-FreeCADCmd ""<FreeCAD folder>\bin\FreeCADCmd.exe"".") -f $info.Version, $MinFreeCAD)
            if ($FreeCADCmd) { throw "The FreeCAD given with -FreeCADCmd is $($info.Version); FreeCAD $MinFreeCAD or newer is needed." }
        } elseif ($info) {
            $freecadUserDir = $info.Dir
            Write-Step "FreeCAD $($info.Version) reports its user folder as $freecadUserDir"
        }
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
$chosen = Resolve-FullPath $chosen
# Trim a trailing separator, but keep a bare drive root ("F:\") whole: "F:" alone means "current folder on F:".
if ($chosen.Length -gt ([System.IO.Path]::GetPathRoot($chosen)).Length) { $chosen = $chosen.TrimEnd('\', '/') }
if ([System.IO.Path]::GetFileName($chosen) -ieq 'FreeWorks') { $Dest = $chosen }
else { $Dest = [System.IO.Path]::Combine($chosen, 'FreeWorks') }
$ModDir = [System.IO.Path]::GetDirectoryName($Dest)
$UserDir = [System.IO.Path]::GetDirectoryName($ModDir)
if (-not $UserDir) { $UserDir = $ModDir }  # target directly under a drive root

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
# Files to copy: everything except a .git folder (a git clone), which is never copied.
$gitDir = [System.IO.Path]::Combine($Source.TrimEnd('\', '/'), '.git') + [System.IO.Path]::DirectorySeparatorChar
$total = 0
foreach ($f in [System.IO.Directory]::EnumerateFiles($Source, '*', [System.IO.SearchOption]::AllDirectories)) {
    if (-not $f.StartsWith($gitDir, [System.StringComparison]::OrdinalIgnoreCase)) { $total++ }
}
Write-Step "copying $total files into $Dest (this can take a few minutes)..."
$robocopy = $null
if ($env:OS -eq 'Windows_NT') { $robocopy = Get-Command 'robocopy.exe' -ErrorAction SilentlyContinue }
if ($robocopy) {
    # Robocopy copies with several threads (much faster for ~65,000 small files); progress = files counted in the target.
    $argLine = '"{0}" "{1}" /E /XD .git /MT:16 /R:1 /W:1 /NFL /NDL /NJH /NJS /NP' -f $Source.TrimEnd('\'), $Dest
    $proc = Start-Process -FilePath $robocopy.Source -ArgumentList $argLine -NoNewWindow -PassThru
    $last = -1
    while (-not $proc.WaitForExit(3000)) {
        $done = 0
        foreach ($f in [System.IO.Directory]::EnumerateFiles($Dest, '*', [System.IO.SearchOption]::AllDirectories)) { $done++ }
        if ($done -ne $last) {
            $pct = [int][Math]::Min(100, 100 * $done / [Math]::Max(1, $total))
            Write-Progress -Activity 'Installing FreeWorks' -Status "$done of $total files" -PercentComplete $pct
            Write-Step "  $done of $total files ($pct%)"
            $last = $done
        }
    }
    $proc.WaitForExit()
    if ($proc.ExitCode -ge 8) { throw "Copying failed (robocopy exit code $($proc.ExitCode)). The previous install, if any, is in $backup." }
} else {
    $n = 0
    foreach ($item in @(Get-ChildItem -LiteralPath $Source -Force | Where-Object { $_.Name -ne '.git' })) {
        Copy-Item -LiteralPath $item.FullName -Destination $Dest -Recurse -Force
        $n++
        Write-Progress -Activity 'Installing FreeWorks' -Status $item.Name -PercentComplete ([int](100 * $n / [Math]::Max(1, $total)))
    }
}
Write-Progress -Activity 'Installing FreeWorks' -Completed
$copied = 0
foreach ($f in [System.IO.Directory]::EnumerateFiles($Dest, '*', [System.IO.SearchOption]::AllDirectories)) { $copied++ }
if ($copied -lt $total) { throw "Only $copied of $total files were copied into $Dest. The previous install, if any, is in $backup." }

if (-not (Test-Path -LiteralPath ([System.IO.Path]::Combine($Dest, 'InitGui.py')))) {
    throw "Copy finished but $Dest\InitGui.py is missing. Please report this."
}
Write-Step "installed. Start FreeCAD to use FreeWorks."
