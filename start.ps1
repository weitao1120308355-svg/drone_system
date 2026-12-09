# 启动无人机巡检系统
#   .\start.ps1            起两个服务（各开一个窗口）
#   .\start.ps1 -Algo      只起算法
#   .\start.ps1 -Backend   只起后端
# 配置改这两个文件：algo_service\config.local.ps1、backend_service\config.local.ps1

param(
    [switch]$Algo,
    [switch]$Backend
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# 两个服务共用的 python 解释器
$python = "D:\anaconda3\envs\minimind\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

# 配置文件：优先 config.local.ps1，没有就用模板
$algoCfg = ".\algo_service\config.local.ps1"
if (-not (Test-Path $algoCfg)) { $algoCfg = ".\algo_service\config.example.ps1" }

$backendCfg = ".\backend_service\config.local.ps1"
if (-not (Test-Path $backendCfg)) { $backendCfg = ".\backend_service\config.example.ps1" }


# ---------------------------------------------------------------
# 只起算法
# ---------------------------------------------------------------
if ($Algo) {
    . $algoCfg                                         # 加载配置
    $env:RTSP_PUSH_BASE = $env:MEDIAMTX_RTSP           # 推流目标 = 流媒体地址

    Write-Host "算法服务: http://127.0.0.1:$($env:ALGO_PORT)    接口文档: /docs"
    Write-Host "按 Ctrl+C 停止"
    & $python -u algo_service\algo_main.py
    exit
}


# ---------------------------------------------------------------
# 只起后端
# ---------------------------------------------------------------
if ($Backend) {
    . $backendCfg
    $env:BE_MEDIAMTX_RTSP = $env:MEDIAMTX_RTSP

    Write-Host "后端服务: http://127.0.0.1:$($env:BE_PORT)"
    Write-Host "按 Ctrl+C 停止"
    & $python -u backend_service\backend_main.py
    exit
}


# ---------------------------------------------------------------
# 都不带：起两个（先起算法，等它能响应了再起后端）
# ---------------------------------------------------------------
. $algoCfg
. $backendCfg

$healthUrl = "http://127.0.0.1:$($env:ALGO_PORT)/v1/health"
$headers   = @{ "X-API-Key" = $env:ALGO_API_KEY }

Write-Host "启动算法服务..."
Start-Process powershell -ArgumentList @(
    "-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Algo"
)

Write-Host "等待算法就绪..."
for ($i = 0; $i -lt 90; $i++) {
    try {
        Invoke-WebRequest $healthUrl -Headers $headers -UseBasicParsing -TimeoutSec 2 | Out-Null
        Write-Host "算法已就绪"
        break
    }
    catch {
        Start-Sleep -Seconds 2
    }
}

Write-Host "启动后端服务..."
Start-Process powershell -ArgumentList @(
    "-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Backend"
)

Write-Host "等待后端就绪..."
$backendUrl = "http://127.0.0.1:$($env:BE_PORT)/api/events/summary"
for ($i = 0; $i -lt 45; $i++) {
    try {
        Invoke-WebRequest $backendUrl -UseBasicParsing -TimeoutSec 2 | Out-Null
        Write-Host "后端已就绪"
        break
    }
    catch {
        Start-Sleep -Seconds 2
    }
}

Write-Host ""
Write-Host "前端页面: http://127.0.0.1:$($env:BE_PORT)"
Write-Host "停服务：在各窗口按 Ctrl+C"
