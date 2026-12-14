# install_windows.ps1 - set Jarvis up on Windows 10 and make it start when you log in.
#
# Run it in PowerShell from the project folder:
#     powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
# (-ExecutionPolicy Bypass lets this one script run without changing your settings.)
#
# Safe to run again (e.g. after pulling new code): it reuses what's already there.
#   1. creates .venv (if missing) and installs requirements.txt into it
#   2. makes config.local.yaml (if missing) and saves claude's full path in it,
#      so Jarvis finds Claude Code even when started at login
#   3. puts a "Jarvis" shortcut in your Startup folder (shell:startup) that runs
#      .venv\Scripts\pythonw.exe -m jarvis.main in the project folder.
#      pythonw = Python without a console window. Its output and any crash
#      message go to %USERPROFILE%\Jarvis\startup.log instead.

$ErrorActionPreference = "Stop"     # stop at the first error instead of carrying on half-done

$ProjectDir = Split-Path -Parent $PSScriptRoot      # the folder above scripts\
Set-Location $ProjectDir
Write-Host "Setting up Jarvis in $ProjectDir"

# ---- 1. virtual environment and packages ----
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating .venv ..."
    # "py" is the Python launcher that the python.org installer adds; fall back to "python".
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv .venv
    } else {
        & python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) {
        throw "Could not create the venv. Install Python from python.org (tick 'Add to PATH') and try again."
    }
}
Write-Host "Installing packages (this can take a few minutes the first time) ..."
& $VenvPython -m pip install --quiet --upgrade pip
& $VenvPython -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Installing requirements.txt failed (see the messages above)." }

# ---- 2. personal settings and claude's path ----
$LocalConfig = Join-Path $ProjectDir "config.local.yaml"
if (-not (Test-Path $LocalConfig)) {
    Copy-Item (Join-Path $ProjectDir "config.local.example.yaml") $LocalConfig
    Write-Host "Made config.local.yaml: edit it to set your title and Whisper words."
}
$Claude = Get-Command claude -ErrorAction SilentlyContinue
if ($Claude) {
    $ClaudePath = $Claude.Source
    # Single quotes in YAML keep the backslashes in a Windows path as they are.
    $Line = "claude_path: '" + ($ClaudePath -replace "'", "''") + "'"
    $Text = Get-Content $LocalConfig -Raw
    if ($null -eq $Text) { $Text = "" }
    if ($Text -match "(?m)^claude_path:") {
        # A function as the replacement, so "$" in a path is never treated specially.
        $Text = [regex]::Replace($Text, "(?m)^claude_path:.*$", { param($m) $Line })
    } else {
        $Text += "`r`n# Filled in by scripts\install_windows.ps1: at login, claude may not be on the PATH.`r`n$Line`r`n"
    }
    # UTF-8 WITHOUT a byte-order mark (Windows PowerShell 5's Set-Content would add one).
    [System.IO.File]::WriteAllText($LocalConfig, $Text, (New-Object System.Text.UTF8Encoding $false))
    Write-Host "Claude Code: $ClaudePath (saved in config.local.yaml)"
} else {
    Write-Warning "'claude' wasn't found. Install Claude Code and log in, then run this again, or set claude_path in config.local.yaml by hand."
}

# ---- 3. start at login ----
$Pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$StartupFolder = [Environment]::GetFolderPath("Startup")     # the same folder as shell:startup
$ShortcutPath = Join-Path $StartupFolder "Jarvis.lnk"
$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $Pythonw
$Shortcut.Arguments = "-m jarvis.main"
$Shortcut.WorkingDirectory = $ProjectDir                    # so "-m jarvis.main" finds the code
$Shortcut.Description = "Jarvis voice assistant"
$Shortcut.Save()

Write-Host "Jarvis will start when you log in ($ShortcutPath)."
Write-Host "To start it now: double-click that shortcut, or run:  .venv\Scripts\pythonw.exe -m jarvis.main"
Write-Host "If it doesn't start, check $env:USERPROFILE\Jarvis\startup.log and jarvis.log."
