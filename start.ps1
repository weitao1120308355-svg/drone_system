<#
.SYNOPSIS
    无人机巡检系统唯一启动入口：算法服务（FastAPI）与后端服务（Flask）。

.DESCRIPTION
    不带参数            起两个服务（各开一个独立窗口），顺序 MediaMTX -> 算法 -> 后端
    -Algo               只起算法服务，占用当前窗口
    -Backend            只起后端服务，占用当前窗口
    -Check              配合 -Algo / -Backend：只打印加载到的配置，不启动
    -Status             只查当前状态（端口/进程/就绪接口），不启动
    -Stop               停掉算法与后端（按命令行精确匹配，不会误杀其它 python）
    -OpenBrowser        两个服务就绪后打开 http://127.0.0.1:8080
    -SkipAlgo           调度模式下不启动算法（算法已在别处跑着时用）
    -SkipBackend        调度模式下不启动后端

    环境变量不在本脚本里，改配置请改：
       algo_service\config.local.ps1       算法（模板 config.example.ps1）
       backend_service\config.local.ps1    后端（模板 config.example.ps1）
    两个 config.local.ps1 含现场密码，已被 .gitignore 忽略；找不到时自动回落到模板。

.EXAMPLE
    .\start.ps1
    一键起算法 + 后端。

.EXAMPLE
    .\start.ps1 -Backend
    只起后端（前台，Ctrl+C 停止）。

.EXAMPLE
    .\start.ps1 -Status
    只看现在哪些服务活着。

.EXAMPLE
    .\start.ps1 -Stop
    停掉算法和后端。
#>
[CmdletBinding()]
param(
    [switch]$Algo,
    [switch]$Backend,
    [switch]$Check,
    [switch]$Status,
    [switch]$Stop,
    [switch]$OpenBrowser,
    [switch]$SkipAlgo,
    [switch]$SkipBackend,
    [int]$AlgoTimeout = 180,
    [int]$BackendTimeout = 90,
    [string]$ApiKey = ''
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
Set-Location $Root

$Self         = $PSCommandPath
$AlgoCfgDir   = Join-Path $Root 'algo_service'
$BackendCfgDir = Join-Path $Root 'backend_service'
$LogDir       = Join-Path $Root 'logs'
$PidFile      = Join-Path $LogDir 'start.pids.json'

# =========================
# 配置文件定位 / 读取
# =========================
function Resolve-ConfigPath([string]$ServiceDir, [switch]$Quiet) {
    # config.local.ps1 含现场值（含密码），不进 Git；模板 config.example.ps1 进 Git。
    # 找不到本地的就回落到模板，保证"整个服务目录拷过去就能跑起来"，同时提醒补配置。
    $local = Join-Path $PSScriptRoot "$ServiceDir\config.local.ps1"
    if (Test-Path $local) { return $local }

    $example = Join-Path $PSScriptRoot "$ServiceDir\config.example.ps1"
    if (Test-Path $example) {
        if (-not $Quiet) {
            Write-Host "[WARN] 未找到 $ServiceDir\config.local.ps1，本次使用 config.example.ps1 的默认值" -ForegroundColor Yellow
            Write-Host "       补一份现场配置：Copy-Item `"$example`" `"$local`"" -ForegroundColor Yellow
        }
        return $example
    }
    return $null
}

function Get-ConfigValue([string]$Path, [string]$Name) {
    # 只抠值不执行脚本，避免把密码带进日志
    if (-not $Path -or -not (Test-Path $Path)) { return $null }
    $text = Get-Content -Raw -Encoding UTF8 $Path
    $m = [regex]::Match($text, [regex]::Escape("`$env:$Name") + '\s*=\s*"([^"]*)"')
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}

$AlgoCfgPath    = Resolve-ConfigPath 'algo_service' -Quiet
$BackendCfgPath = Resolve-ConfigPath 'backend_service' -Quiet

# 端口以配置文件为准，读不到才用默认值
$AlgoPortCfg    = Get-ConfigValue $AlgoCfgPath 'ALGO_PORT'
$BackendPortCfg = Get-ConfigValue $BackendCfgPath 'BE_PORT'
$AlgoPort    = if ($AlgoPortCfg)    { [int]$AlgoPortCfg }    else { 8000 }
$BackendPort = if ($BackendPortCfg) { [int]$BackendPortCfg } else { 8080 }

$MtxUrlCfg = Get-ConfigValue $BackendCfgPath 'MEDIAMTX_RTSP'
$MtxRtspPort = 8554
if ($MtxUrlCfg -match ':(\d+)/') { $MtxRtspPort = [int]$Matches[1] }
$MtxHlsCfg = Get-ConfigValue $BackendCfgPath 'BE_MEDIAMTX_HLS_PORT'
$MtxHlsPort = if ($MtxHlsCfg) { [int]$MtxHlsCfg } else { 8888 }

$AlgoUrl       = "http://127.0.0.1:$AlgoPort"
$BackendUrl    = "http://127.0.0.1:$BackendPort"
$AlgoHealth    = "$AlgoUrl/v1/health"
$BackendHealth = "$BackendUrl/api/events/summary"

# =========================
# 输出小工具
# =========================
function Write-Step([string]$Text)  { Write-Host "`n==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)    { Write-Host "  [OK]   $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text) { Write-Host "  [WARN] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text)  { Write-Host "  [FAIL] $Text" -ForegroundColor Red }
function Write-Info([string]$Text)  { Write-Host "  $Text" -ForegroundColor Gray }

function Show-LoadedConfig([string]$Path, [string[]]$Names) {
    Write-Host "配置文件: $Path" -ForegroundColor Cyan
    foreach ($name in $Names) {
        # 不用 Get-Item "env:..."：PS 5.1 的 Env provider 在存在同名不同大小写变量时会抛"已添加相同键"
        $value = [Environment]::GetEnvironmentVariable($name)
        if (-not $value) { $value = '(未设置)' }
        Write-Host ("  {0,-24} = {1}" -f $name, $value)
    }
}

# =========================
# 用指定解释器启动（前台，占用当前窗口）
# =========================
# 直接用 python.exe：conda 没 init 时 conda activate 会报
# "Run 'conda init' before 'conda activate'"，而 conda run 又要求 conda 在 PATH 里。
# 优先绝对路径，找不到才退回 conda run，保证两种启动方式都不会因为激活失败而卡住。
function Invoke-WithPython([string]$PyExe, [string]$CondaEnv, [string]$Script) {
    if (Test-Path $PyExe) {
        & $PyExe -u $Script
        return
    }
    if ($env:CONDA_DEFAULT_ENV -eq $CondaEnv) {
        python -u $Script
        return
    }
    conda run --no-capture-output -n $CondaEnv python -u $Script
}

# =========================
# 端口 / 进程 / HTTP 探测
# =========================
function Get-ListenPid([int]$Port) {
    # 返回正在监听该端口的 PID；没有则 0
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return 0
}

function Get-ServiceProcs {
    # 只认命令行里带 algo_main.py / backend_main.py 的 python，绝不误杀训练任务等其它进程
    $all = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue
    if (-not $all) { return @() }
    return @($all | Where-Object {
        $_.CommandLine -and
        ($_.CommandLine -like '*algo_main.py*' -or $_.CommandLine -like '*backend_main.py*')
    })
}

function Get-ChildPids([int[]]$ParentIds) {
    # 递归找出子进程（算法服务的 worker 就是 spawn 出来的子进程）
    $result = New-Object System.Collections.ArrayList
    $queue = New-Object System.Collections.ArrayList
    foreach ($id in $ParentIds) { [void]$queue.Add($id) }
    while ($queue.Count -gt 0) {
        $current = $queue[0]
        $queue.RemoveAt(0)
        $kids = Get-CimInstance Win32_Process -Filter "ParentProcessId = $current" -ErrorAction SilentlyContinue
        foreach ($kid in $kids) {
            if ($result -notcontains [int]$kid.ProcessId) {
                [void]$result.Add([int]$kid.ProcessId)
                [void]$queue.Add([int]$kid.ProcessId)
            }
        }
    }
    return $result.ToArray()
}

function Test-HttpReady([string]$Url, [hashtable]$Headers) {
    try {
        $params = @{
            Uri             = $Url
            UseBasicParsing = $true
            TimeoutSec      = 3
            ErrorAction     = 'Stop'
        }
        if ($Headers -and $Headers.Count -gt 0) { $params['Headers'] = $Headers }
        $resp = Invoke-WebRequest @params
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    }
    catch {
        return $false
    }
}

function Wait-HttpReady([string]$Url, [hashtable]$Headers, [int]$TimeoutSec, [string]$Label) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $started = Get-Date
    $tick = 0
    while ((Get-Date) -lt $deadline) {
        if (Test-HttpReady -Url $Url -Headers $Headers) {
            $used = [int]((Get-Date) - $started).TotalSeconds
            Write-Ok "$Label 已就绪（用时 ${used}s）: $Url"
            return $true
        }
        $tick++
        if ($tick % 5 -eq 0) {
            $used = [int]((Get-Date) - $started).TotalSeconds
            Write-Info "等待 $Label ... ${used}s / ${TimeoutSec}s"
        }
        Start-Sleep -Seconds 2
    }
    Write-Fail "$Label 在 ${TimeoutSec}s 内没有就绪: $Url"
    return $false
}

# =========================
# API Key：从算法配置里读
# =========================
function Get-ApiKey {
    if ($ApiKey) { return $ApiKey }
    $key = Get-ConfigValue $AlgoCfgPath 'ALGO_API_KEY'
    if ($key) { return $key }
    return 'devkey'
}

$Key = Get-ApiKey
$AlgoHeaders = @{ 'X-API-Key' = $Key }

# =========================
# 环境预检
# =========================
function Invoke-Preflight {
    Write-Step '环境预检'

    # 两个服务各自的配置文件
    foreach ($item in @(
            @{ Label = '算法配置'; Dir = $AlgoCfgDir; Path = $AlgoCfgPath }
            @{ Label = '后端配置'; Dir = $BackendCfgDir; Path = $BackendCfgPath }
        )) {
        $local = Join-Path $item.Dir 'config.local.ps1'
        if ($local -eq $item.Path) {
            Write-Ok "$($item.Label): $local"
        }
        elseif ($item.Path) {
            Write-Warn2 "$($item.Label): 只有模板 config.example.ps1，本次用默认值"
            Write-Info "  补现场配置：Copy-Item `"$($item.Path)`" `"$local`""
        }
        else {
            Write-Fail "$($item.Label) 缺失：$($item.Dir) 下找不到 config.local.ps1 或 config.example.ps1"
        }
    }

    # 跨服务契约：两边不一致会让推流地址、事件开关对不上
    foreach ($name in @('MEDIAMTX_RTSP', 'VP_LLM_ENABLE', 'VP_OLLAMA_MODEL', 'VP_DEFAULT_VIDEO')) {
        $a = Get-ConfigValue $AlgoCfgPath $name
        $b = Get-ConfigValue $BackendCfgPath $name
        if ($null -ne $a -and $null -ne $b -and $a -ne $b) {
            Write-Warn2 "跨服务配置不一致 $name : 算法=$a / 后端=$b（两侧需同步）"
        }
    }

    $py = 'D:\anaconda3\envs\minimind\python.exe'
    if (Test-Path $py) {
        Write-Ok "Python: $py"
    }
    else {
        Write-Warn2 "没找到 $py，会退回 conda run（以各自 config 的 `$AlgoPython / `$BackendPython 为准）"
    }

    # MediaMTX：后端配置里 VP_MEDIAMTX_AUTOSTART=1，端口被占会自动跳过
    $mtxPid = Get-ListenPid -Port $MtxRtspPort
    if ($mtxPid -gt 0) {
        $p = Get-Process -Id $mtxPid -ErrorAction SilentlyContinue
        Write-Ok "MediaMTX 已在运行 (PID $mtxPid, $($p.ProcessName))，不会重复起"
    }
    else {
        Write-Info "MediaMTX 未运行，将由后端启动时自动拉起"
    }

    $hlsPid = Get-ListenPid -Port $MtxHlsPort
    if ($hlsPid -eq 0) {
        Write-Warn2 "HLS 端口 $MtxHlsPort 没有监听：前端会收不到播放地址"
    }

    # GPU 情况：算法服务 503 NO_CAPACITY 多半是显存不够
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try {
            $gpu = nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader 2>$null
            if ($gpu) { Write-Info "GPU: $gpu" }
        }
        catch { }
    }

    # 端口冲突预判
    $algoPid = Get-ListenPid -Port $AlgoPort
    $backendPid = Get-ListenPid -Port $BackendPort
    if ($algoPid -gt 0) { Write-Warn2 "端口 $AlgoPort 已被 PID $algoPid 占用（算法可能已在运行）" }
    if ($backendPid -gt 0) { Write-Warn2 "端口 $BackendPort 已被 PID $backendPid 占用（后端可能已在运行）" }
}

# =========================
# 状态（-Status）
# =========================
function Show-Status {
    Write-Step '当前状态'

    foreach ($item in @(
            @{ Name = 'MediaMTX'; Port = $MtxRtspPort }
            @{ Name = '算法服务'; Port = $AlgoPort }
            @{ Name = '后端服务'; Port = $BackendPort }
        )) {
        $pid_ = Get-ListenPid -Port $item.Port
        if ($pid_ -gt 0) {
            $p = Get-Process -Id $pid_ -ErrorAction SilentlyContinue
            Write-Ok "$($item.Name) 端口 $($item.Port) 监听中 (PID $pid_, $($p.ProcessName))"
        }
        else {
            Write-Info "$($item.Name) 端口 $($item.Port) 未监听"
        }
    }

    $procs = Get-ServiceProcs
    if ($procs.Count -gt 0) {
        Write-Info "找到 $($procs.Count) 个本项目服务进程:"
        foreach ($p in $procs) {
            $short = $p.CommandLine
            if ($short.Length -gt 110) { $short = $short.Substring(0, 110) + '...' }
            Write-Info "  PID $($p.ProcessId)  $short"
        }
    }
    else {
        Write-Info '没有 algo_main.py / backend_main.py 进程在跑'
    }

    $algoUp = Test-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders
    if ($algoUp) { Write-Ok "算法就绪接口通过: $AlgoHealth" }
    else { Write-Warn2 "算法就绪接口不通: $AlgoHealth" }

    $backendUp = Test-HttpReady -Url $BackendHealth -Headers @{}
    if ($backendUp) { Write-Ok "后端就绪接口通过: $BackendHealth" }
    else { Write-Warn2 "后端就绪接口不通: $BackendHealth" }

    if ($algoUp -and $backendUp) {
        Write-Host "`n全部就绪，浏览器打开: $BackendUrl" -ForegroundColor Green
    }
}

# =========================
# 停止（-Stop）
# =========================
function Invoke-Stop {
    Write-Step '停止算法与后端'
    $procs = Get-ServiceProcs
    if ($procs.Count -eq 0) {
        Write-Info '没有 algo_main.py / backend_main.py 进程在跑，无需停止'
        return
    }

    $rootPids = @($procs | ForEach-Object { [int]$_.ProcessId })
    $childPids = @(Get-ChildPids -ParentIds $rootPids)
    $allPids = @($rootPids + $childPids | Sort-Object -Unique)

    Write-Info "主进程: $($rootPids -join ', ')"
    if ($childPids.Count -gt 0) { Write-Info "子进程: $($childPids -join ', ')" }

    foreach ($id in $allPids) {
        try {
            $p = Get-Process -Id $id -ErrorAction Stop
            Write-Info "停止 PID $id ($($p.ProcessName))"
            Stop-Process -Id $id -Force -Confirm:$false
        }
        catch {
            Write-Info "PID $id 已经不在了"
        }
    }

    Start-Sleep -Seconds 2
    $left = Get-ServiceProcs
    if ($left.Count -eq 0) {
        Write-Ok '已全部停止'
    }
    else {
        Write-Warn2 "仍有 $($left.Count) 个进程没退干净，PID: $(($left | ForEach-Object { $_.ProcessId }) -join ', ')"
    }

    if (Test-Path $PidFile) { Remove-Item $PidFile -Force -Confirm:$false }
}

# =========================
# 开一个独立窗口，跑本脚本的单服务分支
# =========================
function Start-ServiceWindow([string]$SwitchName, [string]$Title) {
    # 每个服务一个独立窗口，Ctrl+C 各自可控；-NoExit 让窗口在进程退出后保留，方便看报错。
    # 用 -File 而不是 -Command：Start-Process 拼接参数时不会给含空格的元素加引号，所以路径自己加引号。
    $argList = @(
        '-NoExit'
        '-ExecutionPolicy'
        'Bypass'
        '-File'
        ('"{0}"' -f $Self)
        "-$SwitchName"
    )
    $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList $argList `
        -WorkingDirectory $Root -PassThru
    if ($proc) {
        Write-Ok "$Title 窗口已打开 (PID $($proc.Id))"
        return [int]$proc.Id
    }
    Write-Fail "$Title 窗口启动失败"
    return 0
}

function Save-Pids([int[]]$Pids) {
    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }
    $obj = [ordered]@{
        started_at = (Get-Date).ToString('s')
        windows    = $Pids
    }
    $obj | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8
}


# =========================================================
# 主流程
# =========================================================

# ---------- 模式一：单服务前台启动（-Algo / -Backend） ----------
if ($Algo -and $Backend) {
    Write-Fail '-Algo 与 -Backend 不能同时用；要一起起就去掉参数直接运行 .\start.ps1'
    exit 1
}

if ($Algo) {
    $cfg = Resolve-ConfigPath 'algo_service'
    . $cfg

    # 派生：推流地址 = 流媒体地址，代码再拼 /{stream_key}
    $env:RTSP_PUSH_BASE = $env:MEDIAMTX_RTSP

    if ($Check) {
        Show-LoadedConfig $cfg @(
            'ALGO_HOST', 'ALGO_PORT', 'ALGO_API_KEY',
            'VP_DETECT_MODEL', 'VP_SEG_MODEL', 'DETECT_CONF',
            'VP_RENDER_BACKEND', 'VP_RTSP_BACKEND', 'VP_WORKER_PROCS',
            'MEDIAMTX_RTSP', 'RTSP_PUSH_BASE', 'VP_LLM_ENABLE',
            'VP_OLLAMA_MODEL', 'VP_DEFAULT_VIDEO', 'VP_LOG_LEVEL'
        )
        Write-Host "解释器: $AlgoPython (conda env $AlgoCondaEnv)" -ForegroundColor Cyan
        exit 0
    }

    Write-Host "Starting algorithm service..." -ForegroundColor Green
    Write-Host "Config:    algo_service\config.local.ps1"
    Write-Host "API:       http://127.0.0.1:$($env:ALGO_PORT)"
    Write-Host "Docs:      http://127.0.0.1:$($env:ALGO_PORT)/docs"
    Write-Host "API key:   $($env:ALGO_API_KEY)   (请求头 X-API-Key)"
    Write-Host "Push base: $($env:RTSP_PUSH_BASE)  sink=$($env:VP_STREAM_SINK)"
    Write-Host "Workers:   $($env:VP_WORKER_PROCS)  (1 = 进程内联)"
    Write-Host "Model:     $($env:VP_DETECT_MODEL)"
    Write-Host "Stop with Ctrl+C"
    Invoke-WithPython -PyExe $AlgoPython -CondaEnv $AlgoCondaEnv -Script "algo_service\algo_main.py"
    exit
}

if ($Backend) {
    $cfg = Resolve-ConfigPath 'backend_service'
    . $cfg

    # 派生：后端既要用它拉流/录像（BE_MEDIAMTX_RTSP），也用它探测 MediaMTX 是否在跑（MEDIAMTX_RTSP）
    $env:BE_MEDIAMTX_RTSP = $env:MEDIAMTX_RTSP

    if ($Check) {
        Show-LoadedConfig $cfg @(
            'BE_HOST', 'BE_PORT', 'BE_ALGO_URL', 'BE_ALGO_API_KEY',
            'BE_DB_PATH', 'BE_SNAPSHOT_DIR', 'BE_VIDEO_DIR',
            'MEDIAMTX_RTSP', 'BE_MEDIAMTX_RTSP', 'BE_MEDIAMTX_HLS_PORT',
            'VP_MEDIAMTX_AUTOSTART', 'VP_MEDIAMTX_BIN',
            'VP_LLM_ENABLE', 'VP_OLLAMA_MODEL', 'VP_DEFAULT_VIDEO',
            'BE_VIDEO_TRANSFER_ENABLE', 'VP_LOG_LEVEL'
        )
        Write-Host "解释器: $BackendPython (conda env $BackendCondaEnv)" -ForegroundColor Cyan
        exit 0
    }

    Write-Host "Starting backend service..." -ForegroundColor Green
    Write-Host "Config:    backend_service\config.local.ps1"
    Write-Host "Web:       http://127.0.0.1:$($env:BE_PORT)"
    Write-Host "Algo:      $($env:BE_ALGO_URL)  (X-API-Key=$($env:BE_ALGO_API_KEY))"
    Write-Host "MediaMTX:  $($env:BE_MEDIAMTX_RTSP)  HLS port $($env:BE_MEDIAMTX_HLS_PORT)"
    Write-Host "DB:        $($env:BE_DB_PATH)   Snapshots: $($env:BE_SNAPSHOT_DIR)"
    Write-Host "LLM:       $($env:VP_LLM_ENABLE)  (false = 不判事件)"
    Write-Host "Start order: MediaMTX -> -Algo -> -Backend"
    Write-Host "Stop with Ctrl+C"
    Invoke-WithPython -PyExe $BackendPython -CondaEnv $BackendCondaEnv -Script "backend_service\backend_main.py"
    exit
}

if ($Check) {
    Write-Fail '-Check 需要配合 -Algo 或 -Backend 使用，例如：.\start.ps1 -Backend -Check'
    exit 1
}

# ---------- 模式二：-Stop ----------
if ($Stop) {
    Invoke-Stop
    exit 0
}

# ---------- 模式三：-Status ----------
if ($Status) {
    Invoke-Preflight
    Show-Status
    exit 0
}

# ---------- 模式四：调度，起两个服务（默认行为） ----------
Invoke-Preflight

$windowPids = @()
$algoStarted = $false
$backendStarted = $false

if (-not $SkipAlgo) {
    Write-Step '启动算法服务'
    if (Test-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders) {
        Write-Ok "算法服务已在运行，跳过启动: $AlgoUrl"
    }
    else {
        $id = Start-ServiceWindow -SwitchName 'Algo' -Title 'drone-algo'
        if ($id -gt 0) {
            $windowPids += $id
            $algoStarted = $true
            $ok = Wait-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders `
                -TimeoutSec $AlgoTimeout -Label '算法服务'
            if (-not $ok) {
                Write-Warn2 '算法没有就绪，请看 algo 窗口里的报错（常见：显存不足 / 模型路径错 / 端口被占）'
                Write-Warn2 '后端仍会继续启动，但起流会失败；修好算法后重跑本脚本即可'
            }
        }
    }
}
else {
    Write-Step '跳过算法服务（-SkipAlgo）'
}

if (-not $SkipBackend) {
    Write-Step '启动后端服务'
    if (Test-HttpReady -Url $BackendHealth -Headers @{}) {
        Write-Ok "后端服务已在运行，跳过启动: $BackendUrl"
    }
    else {
        $id = Start-ServiceWindow -SwitchName 'Backend' -Title 'drone-backend'
        if ($id -gt 0) {
            $windowPids += $id
            $backendStarted = $true
            $ok = Wait-HttpReady -Url $BackendHealth -Headers @{} `
                -TimeoutSec $BackendTimeout -Label '后端服务'
            if (-not $ok) {
                Write-Fail '后端没有就绪，请看 backend 窗口里的报错'
                Write-Info "最常见原因：BE_ALGO_API_KEY 未设置（进程会 exit(2)）"
            }
        }
    }
}
else {
    Write-Step '跳过后端服务（-SkipBackend）'
}

if ($windowPids.Count -gt 0) {
    Save-Pids -Pids $windowPids
    Write-Info "窗口 PID 已记录到: $PidFile"
}

# ---------- 收尾 ----------
Write-Step '结果'
$algoUp = Test-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders
$backendUp = Test-HttpReady -Url $BackendHealth -Headers @{}

if ($SkipAlgo -and -not $algoUp) { Write-Info "算法服务  已跳过（-SkipAlgo）" }
elseif ($algoUp)                 { Write-Ok "算法服务  $AlgoUrl   (接口文档 $AlgoUrl/docs)" }
else                             { Write-Fail "算法服务未就绪  $AlgoUrl" }

if ($SkipBackend -and -not $backendUp) { Write-Info "后端服务  已跳过（-SkipBackend）" }
elseif ($backendUp)                    { Write-Ok "后端服务  $BackendUrl" }
else                                   { Write-Fail "后端服务未就绪  $BackendUrl" }

if ($backendUp) {
    Write-Host "`n前端页面: $BackendUrl  （前端由后端进程托管，不用单独起）" -ForegroundColor Green
    if ($OpenBrowser) {
        Start-Process $BackendUrl | Out-Null
    }
}

Write-Host ''
Write-Info '日志文件: algo_service\logs\algo-api.log / backend_service\logs\backend.log'
Write-Info '看配置:   .\start.ps1 -Algo -Check     .\start.ps1 -Backend -Check'
Write-Info '查状态:   .\start.ps1 -Status'
Write-Host ''
