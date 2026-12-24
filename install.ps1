# /voice for terminal Windows Receiver installer, upgrader and uninstaller.
# Usage (Windows 10 or newer, in a normal PowerShell window):
#   irm https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1 | iex
#
# Keep this file ASCII only: Windows PowerShell 5.1 misreads anything else.

[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$Purge,
    [switch]$Help
)

# With `irm | iex` this file runs in the user's own session. The child scope keeps functions and
# preferences out of it, and errors use `throw` because `exit` would close the window.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # The progress bar makes downloads many times slower.

    $ScriptUrl = 'https://raw.githubusercontent.com/s10ege/voice-for-terminal/main/install.ps1'
    $DefaultArchiveUrl = 'https://github.com/s10ege/voice-for-terminal/archive/refs/heads/main.zip'
    $UvVersion = '0.14.0'
    $UvSha256 = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
    $PythonVersion = '3.12.16'
    $TaskName = 'voice-for-terminal'
    $FirewallGroup = 'voice-for-terminal'

    # Uninstall removes $AppDir. Models, logs and config live outside it, and only -Purge removes them.
    $DataDir = Join-Path $env:LOCALAPPDATA 'voice-for-terminal'
    $AppDir = Join-Path $DataDir 'app'
    $LogFile = Join-Path $DataDir 'logs\receiver.log'
    $ConfigDir = Join-Path $env:USERPROFILE '.config\voice-for-terminal'
    $ConfigFile = Join-Path $ConfigDir 'config.toml'
    $Uv = Join-Path $AppDir 'uv\uv.exe'
    $PythonDir = Join-Path $AppDir 'python'
    $VenvDir = Join-Path $AppDir 'venv'
    $VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
    $PairExe = Join-Path $VenvDir 'Scripts\voice-for-terminal-pair.exe'
    $BinDir = Join-Path $AppDir 'bin'  # On the PATH of the account, so it holds only voice-qr.
    $QrCommand = Join-Path $BinDir 'voice-qr.cmd'
    $EnvironmentKey = 'Environment'  # Where Windows keeps the PATH of the account, under HKEY_CURRENT_USER.
    $UnfinishedMark = Join-Path $AppDir 'packages-unfinished'  # There while the environment may be half made.

    function Write-Info([string]$Message) {
        Write-Host "[/voice for terminal] $Message"
    }

    function Write-Warn([string]$Message) {
        Write-Host "[/voice for terminal] WARNING: $Message" -ForegroundColor Yellow
    }

    function Show-Usage {
        Write-Host @"
/voice for terminal Windows Receiver installer

Install or upgrade (keeps your config, bearer token and certificate):
  irm $ScriptUrl | iex

Uninstall:
  & ([scriptblock]::Create((irm $ScriptUrl))) -Uninstall
  & ([scriptblock]::Create((irm $ScriptUrl))) -Uninstall -Purge

Options:
  -Uninstall         Remove the Receiver: its logon task, private Python, all installed packages, the
                     voice-qr command and its Tailscale Serve route when that still points at this Receiver.
                     Keeps the config, certificate and bearer token, so a reinstall needs no new
                     Pairing. Also keeps the downloaded speech models, the logs and the
                     Receiver's Windows Firewall rules.
  -Uninstall -Purge  Remove everything the Receiver owns, including the speech models, config,
                     certificate, bearer token, logs and its Windows Firewall rules. Never touches
                     your GPU driver, other Python installs, shared caches or other Tailscale routes.
  -Help              Show this help message.

Environment overrides:
  VOICE_FOR_TERMINAL_ARCHIVE_URL      Source archive (default: $DefaultArchiveUrl)
  VOICE_FOR_TERMINAL_HEALTH_TIMEOUT   Seconds to wait for /health (default: 300)
"@
    }

    # Runs a program, whose exit code alone says whether it failed. Windows PowerShell can turn its error
    # output, such as the progress of uv, into errors. Only a program that does not start is an error here.
    function Invoke-Native([string]$Program, [string[]]$Arguments) {
        $ErrorActionPreference = 'Continue'
        try { & $Program @Arguments } catch { throw }
    }

    # Runs a program and stops the installer when it fails.
    function Invoke-Program([string]$FailureMessage, [string]$Program, [string[]]$Arguments) {
        Invoke-Native $Program $Arguments
        if ($LASTEXITCODE -ne 0) {
            throw $FailureMessage
        }
    }

    function Assert-Platform {
        if ($env:OS -ne 'Windows_NT') {
            throw 'This installer is for Windows. On Linux use install.sh.'
        }
        $version = [version](Get-CimInstance -ClassName Win32_OperatingSystem).Version
        if ($version.Major -lt 10) {
            throw "/voice for terminal needs Windows 10 or newer (detected: Windows version $version)."
        }
        if (-not [Environment]::Is64BitOperatingSystem) {
            throw '/voice for terminal needs 64-bit Windows.'
        }
        $system32 = if ([Environment]::Is64BitProcess) { 'System32' } else { 'Sysnative' }
        if (-not (Test-Path (Join-Path $env:SystemRoot "$system32\msvcp140.dll"))) {
            throw ('The speech engine needs the Microsoft Visual C++ Runtime, which is not installed. ' +
                'Install https://aka.ms/vs/17/release/vc_redist.x64.exe and run this installer again.')
        }
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $administrator = [Security.Principal.WindowsBuiltInRole]::Administrator
        if (([Security.Principal.WindowsPrincipal]$identity).IsInRole($administrator)) {
            Write-Warn 'This window runs as administrator, which the installer does not need. Upgrades and uninstalls from a normal window may then be refused.'
        }
    }

    function Test-NvidiaGpu {
        if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
            return $false
        }
        # Windows PowerShell turns redirected error output into errors, which must not stop the installer.
        $ErrorActionPreference = 'Continue'
        $null = & nvidia-smi -L 2>&1
        return $LASTEXITCODE -eq 0
    }

    function Get-ReceiverTask {
        Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }

    function Get-CurrentSid {
        [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    }

    # Returns nothing when the account cannot be read. The task's XML has the SID it was registered with;
    # the task object often has only a name, which can be the same for a local and a domain account.
    function Get-TaskOwnerSid($Task) {
        $user = try {
            ([xml](Export-ScheduledTask -TaskName $Task.TaskName -TaskPath $Task.TaskPath -ErrorAction Stop)).Task.Principals.Principal.UserId
        }
        catch { }
        if (-not $user) {
            $user = $Task.Principal.UserId
        }
        if ($user -like 'S-1-*') {
            return $user
        }
        try { ([Security.Principal.NTAccount]$user).Translate([Security.Principal.SecurityIdentifier]).Value } catch { }
    }

    # A normal window does not list a task it may not read, but Windows refuses it by name.
    function Test-HiddenTask {
        try {
            $service = New-Object -ComObject Schedule.Service
            $service.Connect()
            $null = $service.GetFolder('\').GetTask($TaskName)
        }
        catch {
            return $_.Exception.GetBaseException().HResult -eq 0x80070005  # Access is denied.
        }
        return $false
    }

    # The task has one name for the whole PC, and the Receivers of two accounts could not share their ports.
    # So a task of another account, or of an unknown one, stops the installer before it changes anything.
    function Assert-OwnTask {
        $tasks = @(Get-ReceiverTask)
        $owners = @($tasks | ForEach-Object { "$(Get-TaskOwnerSid $_)" })
        # A hidden task has no readable owner.
        if (-not $tasks -and (Test-HiddenTask)) {
            $owners = @('')
        }
        foreach ($owner in $owners) {
            if ($owner -eq (Get-CurrentSid)) {
                continue
            }
            $problem = 'Could not read which account the logon task of the Receiver belongs to, so nothing was changed. Run this command from the account that installed the Receiver, or in PowerShell as administrator if that is this account.'
            if ($owner) {
                $name = try { ([Security.Principal.SecurityIdentifier]$owner).Translate([Security.Principal.NTAccount]).Value } catch { $owner }
                $problem = "The Receiver on this PC belongs to another account ($name), so nothing was changed. Only one account can have it: upgrade or uninstall it from that account."
            }
            throw "$problem If that account no longer exists, first run this line in PowerShell as administrator: Unregister-ScheduledTask -TaskName '$TaskName'"
        }
    }

    function Stop-Receiver {
        if ((Get-ReceiverTask).State -eq 'Running') {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        }
        # Running programs lock their files, so wait until nothing from the private folder runs.
        $deadline = (Get-Date).AddSeconds(20)
        while ($running = @(Get-Process | Where-Object { $_.Path -like "$AppDir\*" })) {
            if ((Get-Date) -ge $deadline) {
                throw "Could not stop the running Receiver (process $($running[0].Id)). Close it and try again."
            }
            $running | Stop-Process -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 300
        }
    }

    function Remove-Tree([string]$Path) {
        if (Test-Path -LiteralPath $Path) {
            # rmdir removes links without following them, and \\?\ allows paths over 260 characters.
            $env:VFT_REMOVE_PATH = "\\?\$Path"
            try {
                Invoke-Native "$env:SystemRoot\System32\cmd.exe" @('/d', '/v:on', '/c', 'rmdir', '/s', '/q', '"!VFT_REMOVE_PATH!"')
            }
            finally {
                $env:VFT_REMOVE_PATH = $null
            }
            if (Test-Path -LiteralPath $Path) {
                throw "Could not remove $Path. Close programs that use it and try again."
            }
        }
    }

    function Install-Uv {
        # A damaged file does not start, which counts like a missing one.
        $found = try { if (Test-Path $Uv) { Invoke-Native $Uv @('--version') } } catch { }
        if ("$found" -like "uv $UvVersion*") {
            return
        }
        Write-Info "Downloading uv $UvVersion, which sets up a private Python..."
        $uvDir = Split-Path $Uv
        $null = New-Item -ItemType Directory -Force -Path $uvDir
        $zip = Join-Path $uvDir 'uv.zip'
        Invoke-WebRequest -UseBasicParsing -OutFile $zip -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip -ErrorAction Stop).Hash -ne $UvSha256) {
            Remove-Item -LiteralPath $zip
            throw 'The uv download does not match its expected checksum. Run the installer again.'
        }
        # Unpacked aside first, so a half-written file never has the final name.
        $unpacked = Join-Path $uvDir 'unpacked'
        Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force -ErrorAction Stop
        Move-Item -LiteralPath (Join-Path $unpacked 'uv.exe') -Destination $Uv -Force
        Remove-Item -LiteralPath $zip, $unpacked -Recurse
    }

    # Downloads the Receiver's source and returns the folder of its package.
    function Get-ReceiverSource {
        $sourceDir = Join-Path $AppDir 'source'
        Remove-Tree $sourceDir
        $null = New-Item -ItemType Directory -Path $sourceDir
        $zip = Join-Path $sourceDir 'source.zip'
        $archiveUrl = if ($env:VOICE_FOR_TERMINAL_ARCHIVE_URL) { $env:VOICE_FOR_TERMINAL_ARCHIVE_URL } else { $DefaultArchiveUrl }
        Write-Info 'Downloading the Receiver...'
        Invoke-WebRequest -UseBasicParsing -OutFile $zip -Uri $archiveUrl
        Expand-Archive -LiteralPath $zip -DestinationPath $sourceDir -ErrorAction Stop
        return Join-Path (Get-ChildItem -LiteralPath $sourceDir -Directory | Select-Object -First 1).FullName 'laptop'
    }

    function Install-ReceiverPackage([string]$LaptopDir, [bool]$UseCuda) {
        # A package step that was cut off can leave half a package that looks installed, so start afresh.
        $unfinished = Test-Path -LiteralPath $UnfinishedMark
        $null = New-Item -ItemType File -Force -Path $UnfinishedMark
        $found = try { if (Test-Path $VenvPython) { Invoke-Native $VenvPython @('-c', 'import platform; print(platform.python_version())') } } catch { }
        if ($unfinished -or $found -ne $PythonVersion) {
            Write-Info "Creating a private Python $PythonVersion environment in $VenvDir..."
            if (-not $found) {
                Remove-Tree $PythonDir  # It may be damaged, and uv would use it again as it is.
            }
            Invoke-Program 'Could not create the private Python environment. Check the output above and try again.' `
                $Uv @('venv', '--clear', '--managed-python', '--python', $PythonVersion, $VenvDir)
        }

        Write-Info 'Installing the Receiver...'
        $package = if ($UseCuda) { "$LaptopDir[cuda]" } else { $LaptopDir }
        Invoke-Program 'Could not install the Receiver. Check the output above and try again.' `
            $Uv @('pip', 'install', '--python', $VenvPython, '--reinstall-package', 'voice-for-terminal-laptop', $package)
        Remove-Item -LiteralPath $UnfinishedMark

        Initialize-Config (Join-Path $LaptopDir 'config.example.toml')
        Remove-Tree (Join-Path $AppDir 'source')
    }

    function Initialize-Config([string]$ExampleFile) {
        if (Test-Path -LiteralPath $ConfigFile) {
            Write-Info "Keeping existing config at $ConfigFile."
            return
        }
        $bytes = New-Object byte[] 32
        $random = [Security.Cryptography.RandomNumberGenerator]::Create()
        $random.GetBytes($bytes)
        $random.Dispose()
        $token = -join ($bytes | ForEach-Object { $_.ToString('x2') })

        $example = [IO.File]::ReadAllText($ExampleFile)
        $placeholder = [regex]'(?m)^token = ""'
        if (-not $placeholder.IsMatch($example)) {
            throw 'Could not find the token placeholder in config.example.toml.'
        }
        $null = New-Item -ItemType Directory -Force -Path $ConfigDir
        # Written aside first, so a failed write never leaves a broken config that later runs would keep.
        # .NET writes UTF-8 without a byte order mark, which TOML does not allow.
        [IO.File]::WriteAllText("$ConfigFile.tmp", $placeholder.Replace($example, "token = `"$token`"", 1))
        Move-Item -LiteralPath "$ConfigFile.tmp" -Destination $ConfigFile
        Write-Info "Created $ConfigFile with a freshly generated bearer token."
    }

    # The address, ports and program the running Receiver will use.
    function Get-ReceiverFacts {
        $code = @'
import json, os, sys
from voice_for_terminal.config import ConfigError, load_config
from voice_for_terminal.pair import format_local_target
try:
    config = load_config(sys.argv[1])
    config.validate_for_server()
except ConfigError as exc:
    sys.exit(f'Invalid config {sys.argv[1]}: {exc}')
print(json.dumps({
    'url': format_local_target(config.host, config.port),
    'port': config.port,
    'lan_port': config.lan_port,
    'ntfy_topic_url': config.ntfy_topic_url.strip(),
    'program': os.path.realpath(os.path.join(sys.base_prefix, 'pythonw.exe')),
}))
'@
        $json = Invoke-Native $VenvPython @('-c', $code, $ConfigFile)
        if ($LASTEXITCODE -ne 0) {
            throw "The Receiver cannot use $ConfigFile. Fix the problem above and run the installer again."
        }
        return $json | ConvertFrom-Json
    }

    # The venv's pythonw.exe only launches the private Python's pythonw.exe. That one opens the port,
    # so firewall rules name it. Nothing else uses it: every rule for it belongs to the Receiver.
    # Returns whether there are any, or $null when Windows cannot say. Never fatal.
    function Test-ReceiverFirewallRule {
        try {
            return [bool](Get-NetFirewallApplicationFilter -ErrorAction Stop |
                    Where-Object { $_.Program -like "$PythonDir\*" } |
                    Get-NetFirewallRule -ErrorAction Stop)
        }
        catch {
            Write-Warn "Could not read the Windows Firewall rules: $_"
            return $null
        }
    }

    # What the firewall must let in for the same Wi-Fi: the rules below are made and checked from this list.
    # The iPhone first asks for the Receiver's name over mDNS. Windows' own mDNS rule covers only its own service.
    function Get-LanOpening([int]$Port) {
        @{ Protocol = 'TCP'; Port = $Port }
        @{ Protocol = 'UDP'; Port = 5353 }
    }

    function Test-LanFirewallRule([string]$Program, [int]$Port) {
        try {
            $rules = @(Get-NetFirewallApplicationFilter -ErrorAction Stop | Where-Object { $_.Program -eq $Program } |
                    Get-NetFirewallRule -ErrorAction Stop |
                    Where-Object { $_.Direction -eq 'Inbound' -and $_.Enabled -eq 'True' })
            if ($rules | Where-Object { $_.Action -eq 'Block' }) {
                return $false
            }
            $allowed = @($rules | Where-Object { "$($_.Profile)" -match 'Any|Private' } |
                    Get-NetFirewallPortFilter -ErrorAction Stop)
            foreach ($opening in Get-LanOpening $Port) {
                if (-not ($allowed | Where-Object { $_.Protocol -in 'Any', $opening.Protocol -and
                            ($_.LocalPort -contains 'Any' -or $_.LocalPort -contains "$($opening.Port)") })) {
                    return $false
                }
            }
            return $true
        }
        catch {
            Write-Warn "Could not read the Windows Firewall rules: $_"
            return $false
        }
    }

    # One line, shown to the user and run as is by the elevated helper. It must not contain a double quote.
    function Get-FirewallAllowCommand([string]$Program, [int]$Port) {
        $path = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($Program)
        $clear = "Get-NetFirewallApplicationFilter | Where-Object { `$_.Program -eq '$path' } | Get-NetFirewallRule | " +
        "Where-Object { `$_.Direction -eq 'Inbound' -and (`$_.Action -eq 'Block' -or `$_.Group -eq '$FirewallGroup') } | " +
        'Remove-NetFirewallRule'
        $allow = foreach ($opening in Get-LanOpening $Port) {
            "New-NetFirewallRule -DisplayName 'voice-for-terminal Receiver (same Wi-Fi, $($opening.Protocol) $($opening.Port))' -Group '$FirewallGroup' " +
            "-Direction Inbound -Action Allow -Program '$path' -Protocol $($opening.Protocol) -LocalPort $($opening.Port) " +
            '-Profile Private -RemoteAddress LocalSubnet'
        }
        return @($clear) + $allow -join '; '
    }

    function Get-FirewallRemoveCommand {
        $path = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($PythonDir)
        return "Get-NetFirewallApplicationFilter | Where-Object { `$_.Program -like '$path\*' } | " +
        'Get-NetFirewallRule | Remove-NetFirewallRule'
    }

    # The only elevated step: Windows asks for administrator approval once, for this one command.
    function Invoke-Elevated([string]$Command) {
        try {
            Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Verb RunAs -Wait `
                -WindowStyle Hidden -ArgumentList "-NoProfile -NonInteractive -Command `"$Command`""
        }
        catch {
            Write-Warn "Windows did not run the administrator step: $($_.Exception.Message)"
        }
    }

    # Returns whether phones on the same Wi-Fi get through. Never fatal.
    function Enable-SameWifi([string]$Program, [int]$Port) {
        if (Test-LanFirewallRule $Program $Port) {
            return $true
        }
        Write-Host ''
        Write-Info 'Windows Defender Firewall blocks your iPhone from reaching the Receiver on the same Wi-Fi.'
        Write-Info "Two inbound rules fix that: TCP port $Port for the connection, and UDP port 5353 for the name lookup (mDNS) your iPhone sends first."
        Write-Info "They allow only the Receiver's own program ($Program), only on Private networks and only from devices on your local network."
        Write-Info 'Adding both needs administrator approval once. Nothing else in this installer does.'
        try {
            $answer = Read-Host 'Ask Windows for approval and add both rules now? [y/N]'
        }
        catch {
            Write-Info 'There is no one to ask in this window, so the firewall was not changed.'
            return $false
        }
        if ($answer -notmatch '^\s*y(es)?\s*$') {
            Write-Info 'The firewall was not changed.'
            return $false
        }
        Invoke-Elevated (Get-FirewallAllowCommand $Program $Port)
        if (Test-LanFirewallRule $Program $Port) {
            Write-Info 'Added the two firewall rules for the same Wi-Fi.'
            return $true
        }
        Write-Warn 'The firewall rules were not added.'
        return $false
    }

    function Show-FirewallPromptWarning {
        Write-Host 'If Windows shows its own firewall prompt, do not click Allow without an administrator account:'
        Write-Host 'Windows then creates a rule that blocks the Receiver.'
    }

    # Offer a keyboard shortcut that sends the "speak now" notification. The choice is saved once in
    # config.toml as `start_dictation_shortcut` (empty means none) and kept on every later run.
    function Select-StartDictationShortcut([string]$NtfyTopicUrl) {
        if (Select-String -LiteralPath $ConfigFile -Pattern '^\s*start_dictation_shortcut\s*=' -Quiet) {
            Write-Info "Start-Dictation shortcut: keeping the choice saved in $ConfigFile."
            return
        }
        $choices = @(Invoke-Native $VenvPython @('-m', 'voice_for_terminal.hotkey', 'choices'))
        if ($LASTEXITCODE -ne 0 -or -not $choices) {
            Write-Warn "Could not list Start-Dictation shortcuts, so none is set. Set start_dictation_shortcut in $ConfigFile to add one."
            return
        }
        $values = @($choices | ForEach-Object { ($_ -split "`t")[0] })

        Write-Host ''
        Write-Info "Start a Dictation from this computer with a keyboard shortcut (it sends the 'speak now' notification)."
        $layoutName = ''
        try {
            Add-Type -AssemblyName System.Windows.Forms
            $layoutName = [Windows.Forms.InputLanguage]::CurrentInputLanguage.LayoutName
        }
        catch {
        }
        if ($layoutName) {
            Write-Info "Keyboard layout: $layoutName. These shortcuts type no character with AltGr on your installed layouts."
        }
        else {
            Write-Info 'These shortcuts type no character with AltGr on your installed layouts.'
        }
        for ($i = 0; $i -lt $choices.Count; $i++) {
            $mark = if ($i -eq 0) { '  (default)' } else { '' }
            Write-Host "  $($i + 1)) $(($choices[$i] -split "`t")[1])$mark"
        }
        Write-Host '  s) Skip - no shortcut'

        $chosen = $null
        # A few tries only, so an input that keeps answering nonsense cannot hold the installer.
        for ($try = 0; $try -lt 3 -and $null -eq $chosen; $try++) {
            try {
                $answer = "$(Read-Host 'Choose [Enter = default]')".Trim()
            }
            catch {
                Write-Info 'There is no one to ask in this window, so using the default.'
                break
            }
            $number = 0
            if ($answer -eq '') { $chosen = $values[0] }
            elseif ($answer -eq 's') { $chosen = '' }
            elseif ([int]::TryParse($answer, [ref]$number) -and $number -ge 1 -and $number -le $values.Count) {
                $chosen = $values[$number - 1]
            }
        }
        if ($null -eq $chosen) { $chosen = $values[0] }

        # .NET writes UTF-8 without a byte order mark, which TOML does not allow.
        [IO.File]::AppendAllText($ConfigFile, "`nstart_dictation_shortcut = `"$chosen`"`n")
        if (-not $chosen) {
            Write-Info "Start-Dictation shortcut: none. Set start_dictation_shortcut in $ConfigFile to add one."
            return
        }
        Write-Info "Start-Dictation shortcut: $chosen (saved in $ConfigFile)."
        if (-not $NtfyTopicUrl) {
            Write-Warn "The shortcut does nothing until you set ntfy_topic_url to your ntfy topic URL in $ConfigFile and restart the Receiver."
        }
    }

    # The PATH of this account as Windows stores it, with variables such as %USERPROFILE% left as they are.
    function Get-UserPath {
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($EnvironmentKey)
        "$($key.GetValue('Path', '', 'DoNotExpandEnvironmentNames'))" -split ';'
    }

    # One line, shown to the user or run as is. It keeps the rest of the PATH and its type as they are.
    # Removing a variable that is not there changes nothing, but tells Windows to use the new PATH. PowerShell
    # passes $null as empty text, which would make an empty variable in newer versions.
    function Get-PathAddCommand {
        $folder = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($BinDir)
        return "`$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('$EnvironmentKey'); " +
        "`$old = `"`$(`$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames'))`"; " +
        "`$kind = if (`$key.GetValueNames() -contains 'Path') { `$key.GetValueKind('Path') } else { 'ExpandString' }; " +
        "if ((`$old -split ';') -notcontains '$folder') { " +
        "`$key.SetValue('Path', ((@(`$old, '$folder') -ne '') -join ';'), `$kind) }; " +
        "[Environment]::SetEnvironmentVariable('voice-qr', [NullString]::Value, 'User')"
    }

    # Makes voice-qr, which shows the Pairing QR code again, and offers to put it on the PATH of this account.
    # A .cmd file works in PowerShell and in cmd, whatever the execution policy is.
    # Returns what to type for the code: voice-qr, or the long command. Never fatal.
    function Install-PairCommand {
        $long = "& '$PairExe'"
        try {
            $foreign = Get-Command voice-qr -All -ErrorAction SilentlyContinue |
                Where-Object { $_.Source -ne $QrCommand } | Select-Object -First 1
            if ($foreign) {
                $name = if ($foreign.Source) { $foreign.Source } else { "The $($foreign.CommandType) voice-qr".ToLower() }
                Write-Warn "$name is not from this installer, so it was left alone. To show the Pairing QR code again, run: $long"
                return $long
            }
            $null = New-Item -ItemType Directory -Force -Path $BinDir
            # The path starts at the file's own folder, so no character in the account name needs care.
            Set-Content -LiteralPath $QrCommand -Encoding Ascii -Value '@"%~dp0..\venv\Scripts\voice-for-terminal-pair.exe" %*'
            if (@(Get-UserPath) -contains $BinDir) {
                return 'voice-qr'
            }

            Write-Host ''
            Write-Info "The command voice-qr shows the Pairing QR code again. It is in $BinDir, where your terminal does not look yet."
            $answer = 'n'
            try {
                $answer = Read-Host 'Add this folder to the PATH of your account? [Y/n]'
            }
            catch {
                Write-Info 'There is no one to ask in this window, so the PATH was not changed.'
            }
            if ($answer -match '^\s*(y(es)?)?\s*$') {
                $null = & ([scriptblock]::Create((Get-PathAddCommand)))
                return 'voice-qr'
            }
            Write-Info 'To type voice-qr in any new terminal, run this line once in PowerShell:'
            Write-Host ''
            Write-Host "  $(Get-PathAddCommand)"
            Write-Host ''
        }
        catch {
            Write-Warn "Could not set up the command voice-qr: $($_.Exception.Message)"
        }
        return $long
    }

    # Takes only the folder of voice-qr out of the PATH of this account. Never fatal.
    function Remove-PairCommandPath {
        try {
            $folders = @(Get-UserPath)
            if ($folders -contains $BinDir) {
                $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($EnvironmentKey)
                $key.SetValue('Path', (($folders -ne $BinDir) -join ';'), $key.GetValueKind('Path'))
                [Environment]::SetEnvironmentVariable('voice-qr', [NullString]::Value, 'User')
            }
        }
        catch {
            Write-Warn "Could not take $BinDir out of the PATH of your account: $($_.Exception.Message)"
        }
    }

    function Register-ReceiverTask {
        $user = Get-CurrentSid
        $action = New-ScheduledTaskAction -Execute (Join-Path $VenvDir 'Scripts\pythonw.exe') -WorkingDirectory $AppDir `
            -Argument "-m voice_for_terminal.windows_task --log-file `"$LogFile`" --config `"$ConfigFile`"" -ErrorAction Stop
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user -ErrorAction Stop
        # Interactive: pasting needs the user's own desktop.
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited -ErrorAction Stop
        # Priority 5 is normal. The default, 7, is below normal and would slow transcription down.
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -Priority 5 -ErrorAction Stop
        $null = Register-ScheduledTask -TaskName $TaskName -Description 'Runs the /voice for terminal Receiver at logon.' `
            -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force -ErrorAction Stop
    }

    function Assert-PortsFree([int[]]$Ports) {
        $listener = Get-NetTCPConnection -State Listen -LocalPort $Ports -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($listener) {
            $name = (Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue).ProcessName
            throw "Port $($listener.LocalPort) is already used by another program ($name, process $($listener.OwningProcess)), maybe a stale Receiver. Stop it, then run this installer again."
        }
    }

    # An answer counts only when the Receiver's own program holds the port. The installer stopped every
    # process of that program before it started the task, so this one belongs to the task.
    function Test-Health([string]$Url, [int]$Port) {
        $owners = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
            ForEach-Object { Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue }
        if (-not ($owners | Where-Object { $_.Path -like "$PythonDir\*" })) {
            return $false
        }
        # The Receiver is on this computer, so never ask a proxy for it. Windows PowerShell has no
        # -NoProxy and connects to this computer directly by itself.
        $direct = @{}
        if ($PSVersionTable.PSVersion.Major -ge 6) { $direct['NoProxy'] = $true }
        try {
            return (Invoke-RestMethod -UseBasicParsing -TimeoutSec 2 -Uri "$Url/health" @direct).ok -eq $true
        }
        catch {
            return $false
        }
    }

    function Wait-Receiver([string]$Url, [int]$Port) {
        $timeout = if ($env:VOICE_FOR_TERMINAL_HEALTH_TIMEOUT) { [int]$env:VOICE_FOR_TERMINAL_HEALTH_TIMEOUT } else { 300 }
        Write-Info "Starting the Receiver and waiting for $Url/health (the first run downloads the speech model and may take a few minutes)..."
        $started = Get-Date
        $lastRunning = $started
        while ($true) {
            if ((Get-ReceiverTask).State -eq 'Running') {
                $lastRunning = Get-Date
                if (Test-Health $Url $Port) {
                    Write-Info 'The Receiver is running.'
                    return
                }
            }
            elseif (((Get-Date) - $lastRunning).TotalSeconds -ge 5) {
                if (Test-Path -LiteralPath $LogFile) {
                    Get-Content -LiteralPath $LogFile -Tail 20 | ForEach-Object { Write-Host "  $_" }
                }
                throw "The Receiver stopped before it was ready. Its log is $LogFile."
            }
            if (((Get-Date) - $started).TotalSeconds -ge $timeout) {
                throw "The Receiver was not ready after $timeout seconds. The speech model may still be downloading; check $LogFile. When it is up, pair your iPhone with: & '$PairExe'"
            }
            Start-Sleep -Seconds 1
        }
    }

    # After a failed or interrupted upgrade: brings the installed Receiver back if it still works. Never fatal.
    # It runs in `finally` after Ctrl+C, where output to the pipeline would end it: use only Write-Host here.
    function Restore-Receiver([bool]$Interrupted) {
        $what = if ($Interrupted) { 'The upgrade was interrupted' } else { 'The upgrade failed' }
        Write-Warn "$what. Trying to start the installed Receiver again..."
        try {
            Stop-Receiver  # The interruption may have come before everything from the private folder had stopped.
            $facts = Get-ReceiverFacts
            Assert-PortsFree @($facts.port, $facts.lan_port)
            Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
            Wait-Receiver $facts.url $facts.port
            if ($Interrupted) {
                Write-Warn "$what, but the installed Receiver is running again. Run this installer again to finish the upgrade."
                return
            }
            # It runs, so the next upgrade can keep its environment.
            Remove-Item -LiteralPath $UnfinishedMark -ErrorAction SilentlyContinue
            Write-Warn "$what, but the installed Receiver is running again."
        }
        catch {
            Write-Warn "The installed Receiver did not become ready: $($_.Exception.Message)"
            if ((Get-ReceiverTask).State -ne 'Running') {
                $next = if ($Interrupted) { 'Run this installer again to finish the upgrade.' } else { 'Running this installer again fixes it, once the error below is solved.' }
                Write-Warn "The Receiver is stopped. $next"
            }
        }
    }

    function Test-TailscaleRoute {
        $code = @'
import sys
from voice_for_terminal.config import load_config
from voice_for_terminal.pair import PairError, discover_tailscale_https_url
config = load_config(sys.argv[1])
try:
    discover_tailscale_https_url(host=config.host, port=config.port)
except PairError:
    sys.exit(1)
'@
        Invoke-Native $VenvPython @('-c', $code, $ConfigFile)
        return $LASTEXITCODE -eq 0
    }

    function Show-PrivateNetworkStep {
        Write-Host 'Windows must treat that Wi-Fi as a Private network (Settings > Network & internet > your Wi-Fi >'
        Write-Host 'Private network).'
    }

    function Show-Reachability([bool]$SameWifi, [bool]$Tailscale, $Facts, [string]$PairCommand) {
        if ($SameWifi) {
            Write-Host 'Dictate with your iPhone on the same Wi-Fi as this computer.'
            Show-PrivateNetworkStep
        }
        if ($Tailscale) {
            Write-Host 'Tailscale already routes to the Receiver and needs no firewall rule, so its address is in the'
            Write-Host 'Pairing QR code and dictation works wherever your iPhone is signed in to Tailscale.'
        }
        if (-not $SameWifi) {
            Write-Host ''
            Write-Warn 'Same Wi-Fi does not work yet: Windows Defender Firewall blocks it until an administrator approves two rules once.'
            Show-FirewallPromptWarning
            Write-Host "To allow the same Wi-Fi (TCP port $($Facts.lan_port) and UDP port 5353), run this line in PowerShell as administrator:"
            Write-Host ''
            Write-Host "  $(Get-FirewallAllowCommand $Facts.program $Facts.lan_port)"
            Write-Host ''
            Show-PrivateNetworkStep
            if (-not $Tailscale) {
                Write-Host ''
                Write-Host 'Or use Tailscale, which needs no firewall rule: install it here and on your iPhone, sign in, run this'
                Write-Host 'line in PowerShell as administrator:'
                Write-Host ''
                Write-Host "  tailscale serve --bg $($Facts.url)"
                Write-Host ''
                Write-Host "Then show the new Pairing QR code in a new, normal PowerShell window: $PairCommand"
            }
        }
        elseif (-not $Tailscale) {
            Write-Host 'Optional, to dictate away from this Wi-Fi: install Tailscale here and on your iPhone, sign in, run'
            Write-Host "'tailscale serve --bg $($Facts.url)' in PowerShell as administrator."
            Write-Host "Then show the new Pairing QR code in a new, normal PowerShell window: $PairCommand"
        }
    }

    function Test-Ise {
        $Host.Name -eq 'Windows PowerShell ISE Host'
    }

    function Show-PairingCode {
        # ISE reads what a program prints in the code page of its hidden console, but the QR code is UTF-8.
        $encoding = $null
        if (Test-Ise) {
            $encoding = [Console]::OutputEncoding
            [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
        }
        try {
            Invoke-Program 'Could not show the Pairing QR code. Check the error above.' $PairExe @('--config', $ConfigFile)
        }
        finally {
            if ($encoding) {
                [Console]::OutputEncoding = $encoding
            }
        }
    }

    function Install-Receiver {
        Assert-Platform
        Assert-OwnTask

        $useCuda = Test-NvidiaGpu
        if ($useCuda) {
            Write-Info 'NVIDIA GPU found. The first install downloads about 2.9 GB: 1.3 GB of CUDA libraries and a 1.6 GB speech model.'
            Write-Info 'If the GPU cannot be used, the Receiver runs on the processor instead.'
        }
        else {
            Write-Info 'No NVIDIA GPU found, so the Receiver runs on the processor. The first install downloads about 0.7 GB, most of it the speech model.'
        }

        # Before the running Receiver stops, so a failed download leaves it alone.
        Install-Uv
        $laptopDir = Get-ReceiverSource

        $isUpgrade = [bool](Get-ReceiverTask)
        $done = $false
        $failed = $false
        try {
            Stop-Receiver
            Install-ReceiverPackage $laptopDir $useCuda
            # Before the Receiver starts, so the installer and the Receiver never both create it.
            Invoke-Program 'Could not create the Receiver certificate. Check the output above and try again.' `
                $VenvPython @('-m', 'voice_for_terminal.tls', '--config', $ConfigFile)
            $facts = Get-ReceiverFacts
            Select-StartDictationShortcut $facts.ntfy_topic_url

            # Before the Receiver opens the port, so Windows has no reason to show its own firewall prompt.
            $sameWifi = Enable-SameWifi $facts.program $facts.lan_port
            if (-not $sameWifi) {
                Show-FirewallPromptWarning
            }
            $pairCommand = Install-PairCommand

            Register-ReceiverTask
            Assert-PortsFree @($facts.port, $facts.lan_port)
            Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
            $done = $true
        }
        catch {
            $failed = $true
            throw
        }
        finally {
            # Ctrl+C runs only this block, an error both.
            if ($isUpgrade -and -not $done) {
                # Ctrl+C can end the running program first, which looks like an error, and stop PowerShell a
                # moment later. Wait for that: the inner `finally` is then safe from it.
                $settled = $false
                try {
                    Start-Sleep -Seconds 1
                    $settled = $true
                }
                finally {
                    Restore-Receiver (-not ($failed -and $settled))
                }
            }
        }
        Wait-Receiver $facts.url $facts.port

        Write-Info 'Timing the sample Clip to estimate how long a Dictation takes to become a Transcript here...'
        Invoke-Native $VenvPython @('-m', 'voice_for_terminal.speed', '--config', $ConfigFile)
        if ($LASTEXITCODE -ne 0) {
            Write-Warn 'Could not measure the expected speed. Run this installer again to retry.'
        }

        Write-Host ''
        Show-PairingCode

        Write-Host ''
        Write-Host '/voice for terminal is ready. The Receiver starts by itself when you sign in to Windows.'
        Write-Host ''
        Write-Host "Config file : $ConfigFile"
        $note = if ($pairCommand -eq 'voice-qr' -and ($env:Path -split ';') -notcontains $BinDir) { '   (in a new terminal)' }
        Write-Host "Pair again  : $pairCommand$note"
        Write-Host "Manual token: $pairCommand --show-token"
        Write-Host "Log file    : $LogFile"
        Write-Host "Upgrade     : irm $ScriptUrl | iex"
        Write-Host "Uninstall   : & ([scriptblock]::Create((irm $ScriptUrl))) -Uninstall"
        Write-Host '              keeps the config, certificate and bearer token, so a reinstall needs no new Pairing'
        Write-Host "Remove all  : & ([scriptblock]::Create((irm $ScriptUrl))) -Uninstall -Purge"
        Write-Host '              also removes the speech models, config, certificate, bearer token, logs and firewall rules'
        Write-Host ''
        Show-Reachability $sameWifi (Test-TailscaleRoute) $facts $pairCommand
    }

    # Removes only a background Tailscale Serve root handler that still proxies to this Receiver, by the
    # rules of remove_tailscale_serve_route in install.sh. Returns $true when a check or removal failed. Never fatal.
    function Remove-TailscaleRoute {
        $tailscale = Get-Command tailscale -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $tailscale) {
            return $false
        }
        # No double quotes: Windows PowerShell does not pass them on to programs.
        $code = @'
import json, subprocess, sys, tempfile
from voice_for_terminal.config import load_config
from voice_for_terminal.pair import format_local_target

def tailscale(*arguments):
    # Files, not pipes: a child that outlives the time limit would hold a pipe open.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        code = subprocess.run([sys.argv[2], *arguments], stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=10).returncode
        out.seek(0)
        err.seek(0)
        if code != 0:
            raise RuntimeError(err.read().decode('utf-8', 'replace').strip() or f'tailscale failed (exit {code})')
        return out.read()

def has_root_to_receiver(scope):
    return any(
        host_port.endswith(':443') and web.get('Handlers', {}).get('/', {}).get('Proxy') == target
        for host_port, web in scope.get('Web', {}).items()
    )

verdict = 'unchecked'
try:
    if json.loads(tailscale('status', '--json')).get('BackendState') != 'Running':
        verdict = 'stopped'
    else:
        config = load_config(sys.argv[1])
        target = format_local_target(config.host, config.port)
        serve = json.loads(tailscale('serve', 'status', '--json')) or {}
        if has_root_to_receiver(serve):
            verdict = 'failed'
            tailscale('serve', '--https=443', '--set-path=/', 'off')
            verdict = 'removed'
        elif any(has_root_to_receiver(scope) for scope in serve.get('Foreground', {}).values()):
            verdict = 'foreground'
        else:
            verdict = 'none'
except Exception as exc:
    print(exc, file=sys.stderr)
print(verdict)
'@
        # Windows PowerShell can turn a program's error output into errors, which must not stop the uninstall.
        $ErrorActionPreference = 'Continue'
        $verdict = ''
        if (Test-Path -LiteralPath $VenvPython) {
            try {
                $verdict = & $VenvPython -c $code $ConfigFile $tailscale.Source
            }
            catch {
                Write-Warn "The Receiver's Python did not run: $($_.Exception.Message)"
            }
        }
        else {
            $verdict = 'no-python'
        }

        switch ("$verdict") {
            'removed' {
                Write-Info 'Removed the Tailscale Serve route to this Receiver (other paths and ports were kept).'
                return $false
            }
            'foreground' {
                Write-Warn 'The Tailscale Serve route to this Receiver runs in the foreground; stop the process that owns it. Nothing was changed.'
                return $false
            }
            'none' {
                Write-Info 'No Tailscale Serve root route points at this Receiver, so Tailscale was left alone.'
                return $false
            }
            'stopped' {
                Write-Info 'Tailscale is not running or signed in, so its Serve routes were left alone. If you set one up, see tailscale serve status.'
                return $false
            }
            'failed' {
                Write-Warn 'Could not remove the Tailscale Serve route. To remove it, run this line in PowerShell as administrator:'
            }
            'no-python' {
                Write-Info "The Receiver's Python is already gone, so its Tailscale Serve route was not checked. If tailscale serve status still shows a / route on port 443 to this Receiver, run this line in PowerShell as administrator:"
            }
            default {
                Write-Warn 'Could not check the Tailscale Serve route, so it was left alone. If tailscale serve status shows a / route on port 443 to this Receiver, run this line in PowerShell as administrator:'
            }
        }
        Write-Host ''
        Write-Host '  tailscale serve --https=443 --set-path=/ off'
        Write-Host ''
        return "$verdict" -ne 'no-python'
    }

    function Uninstall-Receiver {
        Assert-OwnTask
        if (Get-ReceiverTask) {
            try {
                Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
            }
            catch {
                throw "Could not remove the Receiver's logon task, so nothing was removed: $($_.Exception.Message) Run the same command from this account in PowerShell as administrator."
            }
        }
        Stop-Receiver
        # Before the files: the check needs the private Python and the config.
        $routeLeft = Remove-TailscaleRoute
        Remove-PairCommandPath
        Remove-Tree $AppDir
        if (-not $Purge) {
            Write-Info 'Removed the Receiver, its logon task and its private Python.'
            Write-Info "Kept the config, certificate and bearer token in $ConfigDir, so a reinstall needs no new Pairing."
            if (Test-ReceiverFirewallRule) {
                Write-Info "Kept the Receiver's Windows Firewall rules."
            }
            Write-Info "Kept the speech models and logs in $DataDir. To remove everything, run: & ([scriptblock]::Create((irm $ScriptUrl))) -Uninstall -Purge"
            return
        }

        Remove-Tree $DataDir
        Remove-Tree $ConfigDir
        $rulesLeft = Test-ReceiverFirewallRule
        if ($rulesLeft) {
            Write-Info "Removing the Receiver's Windows Firewall rules needs administrator approval once."
            Invoke-Elevated (Get-FirewallRemoveCommand)
            $rulesLeft = Test-ReceiverFirewallRule
        }
        $exception = ''
        if ($rulesLeft -ne $false) {
            $state, $exception = if ($rulesLeft) {
                'are still there', ' except those firewall rules'
            }
            else {
                'may still be there', ', but its firewall rules may be left'
            }
            Write-Warn "The Receiver's firewall rules $state. To remove them, run this line in PowerShell as administrator:"
            Write-Host ''
            Write-Host "  $(Get-FirewallRemoveCommand)"
            Write-Host ''
        }
        $routeNote = if ($routeLeft) { ' Its Tailscale Serve route may be left; see the command above.' }
        Write-Info "Removed the Receiver and everything it owned$exception.$routeNote Your GPU driver, other Python installs and shared caches were not touched."
    }

    if ($Help) {
        Show-Usage
        return
    }
    if ($Purge -and -not $Uninstall) {
        throw '-Purge only works together with -Uninstall.'
    }

    # Settings for the programs started below, put back afterwards because the session may be the user's own.
    $settings = @{
        PYTHONUTF8                 = '1'  # Lets the QR code print when the output goes to a file.
        PYTHONSAFEPATH             = '1'  # Python loads only installed modules, so any folder works the same.
        UV_PYTHON_INSTALL_DIR      = $PythonDir
        UV_PYTHON_INSTALL_REGISTRY = '0'
        UV_CACHE_DIR               = Join-Path $AppDir 'uv-cache'
        UV_NO_CONFIG               = '1'
    }
    # The programs run in the user's own folder, so relative paths from the caller's folder become full ones.
    foreach ($name in 'HF_HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR') {
        $path = [Environment]::ExpandEnvironmentVariables("$([Environment]::GetEnvironmentVariable($name))")
        if ($path -and $path -notmatch '^([a-z]:[\\/]|[\\/]{2})') {
            $settings[$name] = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($path)
        }
    }
    Push-Location -LiteralPath $env:USERPROFILE
    $previous = @{}
    foreach ($name in $settings.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, $settings[$name])
    }
    $previousProtocol = [Net.ServicePointManager]::SecurityProtocol
    try {
        # Older Windows 10 builds do not offer TLS 1.2 to PowerShell by default, and GitHub requires it.
        [Net.ServicePointManager]::SecurityProtocol = $previousProtocol -bor [Net.SecurityProtocolType]::Tls12
        if ($Uninstall) { Uninstall-Receiver } else { Install-Receiver }
    }
    finally {
        [Net.ServicePointManager]::SecurityProtocol = $previousProtocol
        foreach ($name in $previous.Keys) {
            # Not SetEnvironmentVariable: from PowerShell 7.5 on it leaves an empty variable instead of none.
            Set-Item -LiteralPath "Env:$name" -Value $previous[$name]
        }
        Pop-Location -ErrorAction SilentlyContinue  # An uninstall may have removed the caller's folder.
    }
}
