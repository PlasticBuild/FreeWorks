# Checks install-freeworks.ps1 in a scratch folder: default target, FREEWORKS_DIR (Mod folder or FreeWorks folder),
# backup of an existing install, a target on a drive that does not exist, and no hard-coded drive letters.
# Run: pwsh -File tools/test-install-freeworks.ps1   (exit 0 = all passed). Never touches the real FreeCAD folders.
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$installerPath = Join-Path $repo 'install-freeworks.ps1'
$fails = 0
function Check([bool]$ok, [string]$what) {
    if ($ok) { Write-Host "PASS  $what" } else { Write-Host "FAIL  $what"; $script:fails++ }
}

$scratch = Join-Path ([System.IO.Path]::GetTempPath()) ("fw-install-test-" + [guid]::NewGuid().ToString('N'))
$src = Join-Path $scratch 'unzipped/FreeWorks'
New-Item -ItemType Directory -Force -Path (Join-Path $src 'swstyle') | Out-Null
Copy-Item -LiteralPath $installerPath -Destination $src
Set-Content -LiteralPath (Join-Path $src 'InitGui.py') -Value '# stub'
Set-Content -LiteralPath (Join-Path $src 'swstyle/x.py') -Value '# stub'
New-Item -ItemType Directory -Force -Path (Join-Path $src '.git') | Out-Null
Set-Content -LiteralPath (Join-Path $src '.git/HEAD') -Value 'ref: refs/heads/main'  # like a git clone: never copied
$installer = Join-Path $src 'install-freeworks.ps1'

$savedAppData = $env:APPDATA; $savedDir = $env:FREEWORKS_DIR
function Run-Installer([hashtable]$extra = @{}) {
    $out = & $installer -NoFreeCADQuery @extra *>&1 | Out-String
    return $out
}

try {
    Write-Host ("Drives on this machine: " + ((Get-PSDrive -PSProvider FileSystem | ForEach-Object Name) -join ', '))

    # 1. No FREEWORKS_DIR: newest %APPDATA%\FreeCAD\vNN-N\Mod wins (v26-3 over v1-1).
    $env:APPDATA = Join-Path $scratch 'appdata'
    $env:FREEWORKS_DIR = $null
    New-Item -ItemType Directory -Force -Path (Join-Path $env:APPDATA 'FreeCAD/v1-1/Mod'), (Join-Path $env:APPDATA 'FreeCAD/v26-3') | Out-Null
    Run-Installer | Out-Null
    $def = Join-Path $env:APPDATA 'FreeCAD/v26-3/Mod/FreeWorks'
    Check (Test-Path (Join-Path $def 'InitGui.py')) 'default target = newest FreeCAD user folder Mod (v26-3)'
    Check (Test-Path (Join-Path $def 'swstyle/x.py')) 'subfolders copied'
    Check (-not (Test-Path (Join-Path $def '.git'))) '.git folder of a clone is left out (and not counted as missing)'
    Check (-not (Test-Path (Join-Path $env:APPDATA 'FreeCAD/v1-1/Mod/FreeWorks'))) 'older v1-1 left alone'

    # 1b. Only an older FreeCAD folder (v1-1) under %APPDATA%: never chosen; v26-3 is used instead.
    $env:APPDATA = Join-Path $scratch 'appdata-old'
    New-Item -ItemType Directory -Force -Path (Join-Path $env:APPDATA 'FreeCAD/v1-1/Mod') | Out-Null
    $out = Run-Installer @{ DryRun = $true }
    Check (($out -match 'v26-3') -and ($out -notmatch 'v1-1')) 'an older FreeCAD folder (v1-1) is never the default target'
    $env:APPDATA = Join-Path $scratch 'appdata'

    # 2. Run again: old install moved to FreeWorks-backups outside Mod, Mod holds one FreeWorks only.
    Run-Installer | Out-Null
    $mod = Join-Path $env:APPDATA 'FreeCAD/v26-3/Mod'
    Check (@(Get-ChildItem -LiteralPath $mod -Directory).Count -eq 1) 'reinstall keeps one folder in Mod'
    Check (@(Get-ChildItem -LiteralPath (Join-Path $env:APPDATA 'FreeCAD/v26-3/FreeWorks-backups') -Directory).Count -eq 1) 'previous install backed up outside Mod'

    # 3. FREEWORKS_DIR = a Mod folder anywhere (no fixed drive).
    $env:FREEWORKS_DIR = Join-Path $scratch 'custom/FreeCAD/Mod'
    Run-Installer | Out-Null
    Check (Test-Path (Join-Path $scratch 'custom/FreeCAD/Mod/FreeWorks/InitGui.py')) 'FREEWORKS_DIR as Mod folder'

    # 4. FREEWORKS_DIR = the FreeWorks folder itself.
    $env:FREEWORKS_DIR = Join-Path $scratch 'other/Mod/FreeWorks'
    Run-Installer | Out-Null
    Check (Test-Path (Join-Path $scratch 'other/Mod/FreeWorks/InitGui.py')) 'FREEWORKS_DIR as FreeWorks folder'
    Check (-not (Test-Path (Join-Path $scratch 'other/Mod/FreeWorks/FreeWorks'))) 'no nested FreeWorks/FreeWorks'

    # 5. -Target beats FREEWORKS_DIR; -DryRun changes nothing.
    $dry = Join-Path $scratch 'dry/Mod'
    $out = Run-Installer @{ Target = $dry; DryRun = $true }
    Check (($out -match [regex]::Escape((Join-Path $dry 'FreeWorks'))) -and -not (Test-Path $dry)) '-Target wins over FREEWORKS_DIR; dry run writes nothing'

    # 5b. Script saved next to the unzipped FreeWorks folder (separate download) finds it.
    $side = Join-Path $scratch 'unzipped/install-freeworks.ps1'
    Copy-Item -LiteralPath $installerPath -Destination $side
    $out = & $side -NoFreeCADQuery -Target (Join-Path $scratch 'side/Mod') *>&1 | Out-String
    Check (Test-Path (Join-Path $scratch 'side/Mod/FreeWorks/InitGui.py')) 'script next to the FreeWorks folder installs it'

    # 6. Windows: a target on a drive letter that does not exist fails with a clear message and creates nothing.
    if ($IsWindows -or $env:OS -eq 'Windows_NT') {
        $used = Get-PSDrive -PSProvider FileSystem | ForEach-Object Name
        $free = [char[]]([int][char]'Q'..[int][char]'Z') | Where-Object { $used -notcontains "$_" } | Select-Object -First 1
        $env:FREEWORKS_DIR = "${free}:\FreeCAD\Mod"
        $msg = ''
        try { Run-Installer | Out-Null } catch { $msg = $_.Exception.Message }
        Check ($msg -match 'does not exist on this computer') "missing drive ${free}: gives a clear error ($msg)"
    }

    # 6b. Windows: a bare drive root keeps its backslash (F:\ -> F:\FreeWorks, never F:FreeWorks).
    if ($IsWindows -or $env:OS -eq 'Windows_NT') {
        $sysRoot = [System.IO.Path]::GetPathRoot($scratch)
        $env:FREEWORKS_DIR = $sysRoot
        $out = Run-Installer @{ DryRun = $true }
        Check ($out -match [regex]::Escape("target  ${sysRoot}FreeWorks ")) "drive root $sysRoot gives ${sysRoot}FreeWorks"
        $env:FREEWORKS_DIR = $sysRoot.TrimEnd('\')
        $out = Run-Installer @{ DryRun = $true }
        Check ($out -match [regex]::Escape("target  ${sysRoot}FreeWorks ")) "bare drive $($sysRoot.TrimEnd('\')) gives ${sysRoot}FreeWorks"

        # 6c. FreeCAD query: a FreeCAD older than 26.3 is not used; 26.3 is.
        $env:FREEWORKS_DIR = $null
        $fakeDir = Join-Path $scratch 'fake-userdir'
        $old = Join-Path $scratch 'old/FreeCADCmd.cmd'; $new = Join-Path $scratch 'new/FreeCADCmd.cmd'
        New-Item -ItemType Directory -Force -Path (Split-Path $old), (Split-Path $new) | Out-Null
        Set-Content -LiteralPath $old -Value "@echo FWUSERDIR=$fakeDir`r`n@echo FWVERSION=1.1" -Encoding ASCII
        Set-Content -LiteralPath $new -Value "@echo FWUSERDIR=$fakeDir`r`n@echo FWVERSION=26.3" -Encoding ASCII
        $msg = ''
        try { & $installer -FreeCADCmd $old -DryRun *>&1 | Out-Null } catch { $msg = $_.Exception.Message }
        Check ($msg -match 'FreeCAD 26.3 or newer is needed') "-FreeCADCmd pointing at FreeCAD 1.1 is refused ($msg)"
        $out = & $installer -FreeCADCmd $new -DryRun *>&1 | Out-String
        Check ($out -match [regex]::Escape((Join-Path $fakeDir 'Mod\FreeWorks'))) 'FreeCAD 26.3 user folder is used'
    }

    # 7. No hard-coded drive letters in the installer.
    $hits = Select-String -LiteralPath $installerPath -Pattern '(?<![A-Za-z%])[A-Za-z]:[\\/]' |
        Where-Object { $_.Line -notmatch '^\s*#' -and $_.Line -notmatch 'APPDATA%' }
    Check (-not $hits) ('no hard-coded drive letters' + ($(if ($hits) { ': ' + ($hits -join '; ') } else { '' })))
}
catch {
    Write-Host "FAIL  unexpected error: $($_.Exception.Message) at line $($_.InvocationInfo.ScriptLineNumber)"; $fails++
}
finally {
    $env:APPDATA = $savedAppData; $env:FREEWORKS_DIR = $savedDir
    Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
}
if ($fails) { Write-Host "$fails check(s) failed"; exit 1 }
Write-Host 'all install-script checks passed'
