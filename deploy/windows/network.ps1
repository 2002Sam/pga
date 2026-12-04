param(
    [ValidateSet('Setup','Prepare','Check','Repair','Versions')]
    [string]$Mode = 'Setup',
    [ValidateSet('iroh','tailscale')]
    [string]$Transport = 'iroh',
    [ValidateSet('ask','create','join')]
    [string]$Role = 'ask',
    [ValidateSet('sync','mobile')]
    [string]$InviteRole = 'sync',
    [ValidatePattern('^[A-Za-z0-9_.-]{1,32}$')]
    [string]$Distro,
    [ValidateRange(1,65535)]
    [int]$Port = 8000,
    [string]$Checkout = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)
$ErrorActionPreference = 'Stop'

function Write-Status([string]$Name, [bool]$Ready) {
    Write-Host ("{0}={1}" -f $Name, $Ready.ToString().ToLowerInvariant())
}

function Write-UnavailableCheck {
    Write-Status 'WSL_PGA_PREPARED' $false
    Write-Status 'PGA_SERVICE_ACTIVE' $false
    Write-Status 'AGENT_RUNTIME_READY' $false
    Write-Status 'WINDOWS_STARTUP_TASK_RUNNING' $false
    Write-Status 'WINDOWS_LOCAL_HEALTH' $false
    Write-Status 'WINDOWS_MOBILE_ENDPOINTS' $false
    Write-Host 'PAIR_READY=unknown'
}

function Find-Tailscale {
    $command = Get-Command tailscale.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $candidate = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    return $null
}

function Find-Or-Install-Tailscale {
    $path = Find-Tailscale
    if ($path) { return $path }
    $winget = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $winget) { throw '请先从 tailscale.com/download 安装 Tailscale，或安装 Microsoft Store 应用安装程序后重新运行。' }
    & $winget.Source install --id Tailscale.Tailscale --exact --source winget --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw 'Tailscale 安装未完成，请完成安装后重试。' }
    $path = Find-Tailscale
    if (-not $path) { throw '请完成 Tailscale 安装后重新打开向导。' }
    return $path
}

function ConvertTo-WslPath([string]$WindowsPath) {
    $pathForWsl = $WindowsPath
    if ($pathForWsl -match '^(?<drive>[A-Za-z]):\\(?<rest>.*)$') {
        $pathForWsl = "$($Matches.drive):/$($Matches.rest -replace '\\', '/')"
    }
    $converted = & $wsl.Source -d $Distro --exec wslpath -a $pathForWsl
    if ($LASTEXITCODE -ne 0) { throw '无法把 Windows 路径映射到 WSL。' }
    $converted = ($converted | Out-String).Trim()
    if (-not $converted) { throw 'WSL 返回的路径为空。' }
    return $converted
}

function Get-HttpReady([string]$Path) {
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri ("http://127.0.0.1:{0}{1}" -f $Port, $Path) -TimeoutSec 5
            if ([int]$response.StatusCode -eq 200) { return $true }
        } catch {
            if ($attempt -eq 8) { return $false }
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Get-StartupTaskReady([bool]$Ensure) {
    $taskName = "PGA-WSL-$Distro"
    $taskArgs = "-d $Distro --exec /usr/bin/sleep infinity"
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $task -and $Ensure) {
        $owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $action = New-ScheduledTaskAction -Execute $wsl.Source -Argument $taskArgs
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $owner
        $principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
        $task = Get-ScheduledTask -TaskName $taskName
    }
    if (-not $task) { return $false }
    if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $wsl.Source -or $task.Actions[0].Arguments -ne $taskArgs) {
        throw "已有计划任务 $taskName 配置不同，未覆盖它。"
    }
    if ($Ensure -and $task.State -ne 'Running') {
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 2
        $task = Get-ScheduledTask -TaskName $taskName
    }
    return $task.State -eq 'Running'
}

try {
    $wsl = Get-Command wsl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $wsl) {
        Write-Status 'WSL_AVAILABLE' $false
        if ($Mode -eq 'Check') { Write-UnavailableCheck; return }
        throw 'WSL 2 未安装。先运行 wsl --install -d Ubuntu-24.04，完成首次启动后重试。'
    }

    if (-not (Test-Path -LiteralPath $Checkout)) {
        Write-Status 'PGA_CHECKOUT_AVAILABLE' $false
        if ($Mode -eq 'Check') { Write-UnavailableCheck; return }
        throw "找不到 PGA 源码：$Checkout"
    }
    $checkoutPath = (Resolve-Path -LiteralPath $Checkout).Path
    if (-not (Test-Path -LiteralPath (Join-Path $checkoutPath 'pyproject.toml'))) {
        Write-Status 'PGA_CHECKOUT_AVAILABLE' $false
        if ($Mode -eq 'Check') { Write-UnavailableCheck; return }
        throw "找不到 PGA 源码：$checkoutPath"
    }

    $distros = & $wsl.Source --list --quiet | ForEach-Object { ($_ -replace "`0", '').Trim() } | Where-Object { $_ }
    $listExit = $LASTEXITCODE
    if ($listExit -ne 0) { $distros = @() }
    if (-not $Distro) {
        $Distro = @('Ubuntu-24.04','Ubuntu') | Where-Object { $_ -in $distros } | Select-Object -First 1
        if (-not $Distro -and $Mode -ne 'Check') {
            $Distro = 'Ubuntu-24.04'
            Start-Process -FilePath $wsl.Source -ArgumentList @('--install', '-d', $Distro) -Verb RunAs -Wait
            throw '请按 Windows 提示完成 Ubuntu 安装，按需重启并创建普通 Linux 用户，再重新运行 PGA 组网命令。'
        }
    }
    if (-not $Distro -or $Distro -notin $distros) {
        Write-Status 'WSL_DISTRO_AVAILABLE' $false
        if ($Mode -eq 'Check') { Write-UnavailableCheck; return }
        throw "未找到所需 WSL 发行版：$Distro。"
    }
    Write-Status 'WSL_DISTRO_AVAILABLE' $true

    $rows = & $wsl.Source --list --verbose | ForEach-Object { ($_ -replace "`0", '').Trim() }
    $row = $rows | Where-Object { $_ -match "^\*?\s*$([regex]::Escape($Distro))\s+.+\s+[12]\s*$" } | Select-Object -First 1
    $wsl2Ready = $row -and $row -match '\s2\s*$'
    Write-Status 'WSL2_READY' ([bool]$wsl2Ready)
    if (-not $wsl2Ready) {
        if ($Mode -eq 'Check') { Write-UnavailableCheck; return }
        throw "该发行版需要 WSL2。请在 PowerShell 中运行 wsl --set-version $Distro 2，再重新运行。"
    }

    $linuxCheckout = ConvertTo-WslPath $checkoutPath
    & $wsl.Source -d $Distro --cd $linuxCheckout --exec test -f deploy/windows/setup-wsl-node.sh
    $deployFilesReady = $LASTEXITCODE -eq 0
    Write-Status 'DEPLOY_FILES_READY' $deployFilesReady
    if (-not $deployFilesReady -and $Mode -ne 'Check') { throw '部署包缺少 WSL 节点助手，请重新解压完整的 PGA 部署包。' }

    $uid = (& $wsl.Source -d $Distro --exec id -u | Out-String).Trim()
    $userReady = $LASTEXITCODE -eq 0 -and $uid -match '^\d+$' -and [int]$uid -gt 0
    & $wsl.Source -d $Distro --exec systemctl --user show-environment *> $null
    $systemdReady = $LASTEXITCODE -eq 0
    Write-Status 'WSL_USER_READY' ([bool]$userReady)
    Write-Status 'WSL_SYSTEMD_READY' ([bool]$systemdReady)
    if (-not $userReady -or -not $systemdReady) {
        if ($Mode -eq 'Check') {
            Write-UnavailableCheck
            if ($tailscale = Find-Tailscale) {
                $connected = $false
                try {
                    $statusText = & $tailscale status --json 2>$null | Out-String
                    if ($LASTEXITCODE -eq 0) { $connected = ($statusText | ConvertFrom-Json).BackendState -eq 'Running' }
                } catch { $connected = $false }
                Write-Status 'TAILSCALE_CLIENT_AVAILABLE' $true
                Write-Status 'TAILSCALE_CONNECTED' ([bool]$connected)
            } else {
                Write-Status 'TAILSCALE_CLIENT_AVAILABLE' $false
                Write-Status 'TAILSCALE_CONNECTED' $false
            }
            return
        }
        throw '请在 Ubuntu 首次启动时创建普通 Linux 用户并启用 systemd，再重新运行。'
    }

    $tailscale = $null
    if ($Mode -eq 'Setup' -or $Mode -eq 'Check') { $tailscale = Find-Tailscale }
    if ($Mode -eq 'Setup' -and $Transport -eq 'tailscale') { $tailscale = Find-Or-Install-Tailscale }
    if ($Mode -eq 'Check') {
        $connected = $false
        if ($tailscale) {
            try {
                $statusText = & $tailscale status --json 2>$null | Out-String
                if ($LASTEXITCODE -eq 0) { $connected = ($statusText | ConvertFrom-Json).BackendState -eq 'Running' }
            } catch { $connected = $false }
        }
        Write-Status 'TAILSCALE_CLIENT_AVAILABLE' ([bool]$tailscale)
        Write-Status 'TAILSCALE_CONNECTED' ([bool]$connected)

        $startupReady = $false
        try { $startupReady = Get-StartupTaskReady $false } catch { $startupReady = $false }
        Write-Status 'WINDOWS_STARTUP_TASK_RUNNING' ([bool]$startupReady)
        $healthReady = Get-HttpReady '/healthz'
        $mobileReady = (Get-HttpReady '/mobile/') -and (Get-HttpReady '/mobile/mobile.webmanifest')
        Write-Status 'WINDOWS_LOCAL_HEALTH' $healthReady
        Write-Status 'WINDOWS_MOBILE_ENDPOINTS' $mobileReady
        $wslAction = 'check'
    } else {
        $wslAction = switch ($Mode) {
            'Setup' { 'setup' }
            'Prepare' { 'prepare' }
            'Repair' { 'repair' }
            'Versions' { 'versions' }
        }
    }

    $tailscaleLinux = '-'
    if ($Mode -eq 'Setup' -and $Transport -eq 'tailscale' -and $tailscale) { $tailscaleLinux = ConvertTo-WslPath $tailscale }
    & $wsl.Source -d $Distro --cd $linuxCheckout --exec bash deploy/windows/setup-wsl-node.sh $linuxCheckout $Port $tailscaleLinux $wslAction $Role $InviteRole
    $wslExit = $LASTEXITCODE
    if ($wslExit -ne 0) { throw "WSL action '$wslAction' did not complete (exit $wslExit)." }

    if ($Mode -eq 'Prepare' -or $Mode -eq 'Setup') {
        $startupReady = Get-StartupTaskReady $true
        Write-Status 'WINDOWS_STARTUP_TASK_RUNNING' ([bool]$startupReady)
        if (-not $startupReady) { Write-Warning 'PGA 已准备；无法确认 Windows 登录自启动任务。' }
        if ($Mode -eq 'Prepare') {
            & $wsl.Source -d $Distro --cd $linuxCheckout --exec bash deploy/windows/setup-wsl-node.sh $linuxCheckout $Port - check
            if ($LASTEXITCODE -ne 0) { Write-Warning '只读诊断未能完整运行。' }
        }
        $healthReady = Get-HttpReady '/healthz'
        $mobileReady = (Get-HttpReady '/mobile/') -and (Get-HttpReady '/mobile/mobile.webmanifest')
        Write-Status 'WINDOWS_LOCAL_HEALTH' $healthReady
        Write-Status 'WINDOWS_MOBILE_ENDPOINTS' $mobileReady
    }
    if ($Mode -eq 'Prepare') { Write-Host '本机 PGA 已准备。运行 Setup 即可使用 iroh 配对。' }
    elseif ($Mode -eq 'Setup') { Write-Host 'PGA 私网设置已完成。' }
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
