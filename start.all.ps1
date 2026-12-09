<#
.SYNOPSIS
    一键启动算法服务 + 后端服务（两个独立 PowerShell 窗口）。

.DESCRIPTION
    启动顺序固定：MediaMTX(8554) -> 算法服务(8000) -> 后端服务(8080)。
    本脚本自己不设置环境变量，而是让两个窗口各自去跑 start.local.ps1 的
    -Algo / -Backend 分支，所以配置只有一份，改 start.local.ps1 就够了。

    每启动一个服务就轮询它的就绪接口，起来了才起下一个，
    避免"后端先起、算法还在加载模型"导致的起流失败。

.PARAMETER SkipAlgo
    不启动算法服务（算法已在别处跑着时用）。

.PARAMETER SkipBackend
    不启动后端服务（只想单独起算法时用）。

.PARAMETER OpenBrowser
    后端就绪后自动打开 http://127.0.0.1:8080

.PARAMETER CheckOnly
    只检查当前状态（端口/进程/就绪接口），不启动任何东西。

.PARAMETER Stop
    停掉算法与后端进程（按命令行精确匹配，不会误杀其它 python）。

.PARAMETER AlgoTimeout
    等算法服务就绪的秒数。首次冷启动要加载 YOLO + OCR，默认 180。

.PARAMETER BackendTimeout
    等后端服务就绪的秒数，默认 90。

.PARAMETER ApiKey
    算法服务的 X-API-Key。不填则从 start.local.ps1 里解析 ALGO_API_KEY。

.EXAMPLE
    .\start.all.ps1
    一键起算法 + 后端。

.EXAMPLE
    .\start.all.ps1 -OpenBrowser
    起完自动打开前端页面。

.EXAMPLE
    .\start.all.ps1 -CheckOnly
    只看现在哪些服务活着。

.EXAMPLE
    .\start.all.ps1 -Stop
    停掉算法和后端。
#>
[CmdletBinding()]
param(
    [switch]$SkipAlgo,
    [switch]$SkipBackend,
    [switch]$OpenBrowser,
    [switch]$CheckOnly,
    [switch]$Stop,
    [int]$AlgoTimeout = 180,
    [int]$BackendTimeout = 90,
    [string]$ApiKey = ''
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
Set-Location $Root

# =========================
# 固定常量
# =========================
$LocalScript  = Join-Path $Root 'start.local.ps1'
$LogDir       = Join-Path $Root 'logs'
$PidFile      = Join-Path $LogDir 'start.all.pids.json'
$AlgoPort     = 8000
$BackendPort  = 8080
$MtxRtspPort  = 8554
$MtxHlsPort   = 8888
$AlgoUrl      = "http://127.0.0.1:$AlgoPort"
$BackendUrl   = "http://127.0.0.1:$BackendPort"
$AlgoHealth   = "$AlgoUrl/v1/health"
$BackendHealth = "$BackendUrl/api/events/summary"

# =========================
# 输出小工具
# =========================
function Write-Step([string]$Text) { Write-Host "`n==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "  [OK]   $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text) { Write-Host "  [WARN] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text) { Write-Host "  [FAIL] $Text" -ForegroundColor Red }
function Write-Info([string]$Text) { Write-Host "  $Text" -ForegroundColor Gray }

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
    # 返回 $true / $false；任何异常都当作没起来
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
# API Key：从 start.local.ps1 里读
# =========================
function Get-ApiKeyFromLocal {
    if ($ApiKey) { return $ApiKey }
    if (-not (Test-Path $LocalScript)) { return 'devkey' }
    $text = Get-Content -Raw -Encoding UTF8 $LocalScript
    $m = [regex]::Match($text, '\$env:ALGO_API_KEY\s*=\s*"([^"]+)"')
    if ($m.Success) { return $m.Groups[1].Value }
    return 'devkey'
}

$Key = Get-ApiKeyFromLocal
$AlgoHeaders = @{ 'X-API-Key' = $Key }

# =========================
# 环境预检
# =========================
function Invoke-Preflight {
    Write-Step '环境预检'

    if (-not (Test-Path $LocalScript)) {
        Write-Fail "找不到 start.local.ps1（期望路径: $LocalScript）"
        Write-Info 'start.local.ps1 在 .gitignore 里，换机器克隆后需要自己补一份。'
        exit 1
    }
    Write-Ok "start.local.ps1 存在"

    $py = 'D:\anaconda3\envs\minimind\python.exe'
    if (Test-Path $py) {
        Write-Ok "Python: $py"
    }
    else {
        Write-Warn2 "没找到 $py，start.local.ps1 会退回 conda run"
    }

    # MediaMTX：start.local.ps1 里 VP_MEDIAMTX_AUTOSTART=1，端口被占会自动跳过
    $mtxPid = Get-ListenPid -Port $MtxRtspPort
    if ($mtxPid -gt 0) {
        $p = Get-Process -Id $mtxPid -ErrorAction SilentlyContinue
        Write-Ok "MediaMTX 已在运行 (PID $mtxPid, $($p.ProcessName))，脚本不会重复起"
    }
    else {
        Write-Info 'MediaMTX 未运行，将由 start.local.ps1 自动拉起'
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
# 启动一个服务窗口
# =========================
function Start-ServiceWindow([string]$SwitchName, [string]$Title) {
    # 每个服务一个独立窗口，Ctrl+C 各自可控。
    # -NoExit：进程退出后窗口保留，方便看报错。
    # 用 -File 而不是 -Command：Start-Process 拼接参数时不会给含空格的元素加引号，
    # 所以路径这里自己加双引号。
    $argList = @(
        '-NoExit'
        '-ExecutionPolicy'
        'Bypass'
        '-File'
        ('"{0}"' -f $LocalScript)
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

# =========================
# 状态检查（-CheckOnly）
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
# 主流程
# =========================
if ($Stop) {
    Invoke-Stop
    exit 0
}

if ($CheckOnly) {
    Invoke-Preflight
    Show-Status
    exit 0
}

Invoke-Preflight

# 端口已被占用时直接跳过启动，只做状态确认
$windowPids = @()
$algoStarted = $false
$backendStarted = $false

if (-not $SkipAlgo) {
    Write-Step '启动算法服务'
    if (Test-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders) {
        Write-Ok "算法服务已在运行，跳过启动: $AlgoUrl"
    }
    else {
        $id = Start-ServiceWindow -SwitchName 'Algo' -Title 'drone-algo(8000)'
        if ($id -gt 0) {
            $windowPids += $id
            $algoStarted = $true
            $ok = Wait-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders `
                -TimeoutSec $AlgoTimeout -Label '算法服务'
            if (-not $ok) {
                Write-Warn2 '算法没有就绪，请看 algo 窗口里的报错（常见：显存不足 / 模型路径错 / 8000 被占）'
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
        $id = Start-ServiceWindow -SwitchName 'Backend' -Title 'drone-backend(8080)'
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

# =========================
# 收尾
# =========================
Write-Step '结果'
$algoUp = Test-HttpReady -Url $AlgoHealth -Headers $AlgoHeaders
$backendUp = Test-HttpReady -Url $BackendHealth -Headers @{}

if ($algoUp)   { Write-Ok "算法服务  $AlgoUrl   (接口文档 $AlgoUrl/docs)" }
else           { Write-Fail "算法服务未就绪  $AlgoUrl" }

if ($backendUp) { Write-Ok "后端服务  $BackendUrl" }
else            { Write-Fail "后端服务未就绪  $BackendUrl" }

if ($backendUp) {
    Write-Host "`n前端页面: $BackendUrl  （前端由后端进程托管，不用单独起）" -ForegroundColor Green
    if ($OpenBrowser) {
        Start-Process $BackendUrl | Out-Null
    }
}

Write-Host ''
Write-Info '日志文件: logs\algo-api.log / logs\backend.log'
Write-Info '查状态:   .\start.all.ps1 -CheckOnly'
Write-Info '全停掉:   .\start.all.ps1 -Stop'
Write-Host ''
