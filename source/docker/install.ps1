# 天启 V2.1 · Docker 一键安装/启动（Windows PowerShell）
# 用法：powershell -ExecutionPolicy Bypass -File docker\install.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host "未检测到 docker，请先安装 Docker Desktop：https://docs.docker.com/get-docker/" -ForegroundColor Red
  exit 1
}
try { docker compose version | Out-Null } catch {
  Write-Host "缺少 docker compose 插件，请升级 Docker Desktop" -ForegroundColor Red
  exit 1
}

# docker compose 会自动读取 源码/.env；这里仅做提示
$envFile = Join-Path (Get-Location) ".env"
$hasKey = [bool]$env:TIANQI_API_KEY
if (-not $hasKey -and (Test-Path $envFile)) {
  $line = Select-String -Path $envFile -Pattern '^\s*TIANQI_API_KEY\s*=\s*\S+' | Select-Object -First 1
  $hasKey = [bool]$line
}
if (-not $hasKey) {
  Write-Host "提示：未设置 TIANQI_API_KEY（网页能打开，但聊天需要 Key）。" -ForegroundColor Yellow
  Write-Host "  · 免费领取：https://tianqi-agent.com/register"
  Write-Host "  · 或复制 .env.example 为 .env 填入 TIANQI_API_KEY 后重新运行本脚本"
}

New-Item -ItemType Directory -Force -Path "workspace" | Out-Null
docker compose up -d --build
Write-Host ""
Write-Host "天启 V2.1 已启动：http://localhost:8765/" -ForegroundColor Green
Write-Host "  网页聊天：浏览器打开上面的地址"
Write-Host "  天启code：docker compose run --rm tianqi code --workdir /workspace"
Write-Host "  查看状态：docker compose ps   /   日志：docker compose logs -f tianqi"
