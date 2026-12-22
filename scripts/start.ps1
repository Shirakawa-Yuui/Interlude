# 幕间 · 启动本地 Web 工作台
# 用法：.\scripts\start.ps1                （默认 http://127.0.0.1:8765）
#       .\scripts\start.ps1 --port 9000
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = (Join-Path $root 'src') + $(if ($env:PYTHONPATH) { ';' + $env:PYTHONPATH } else { '' })
Set-Location $root
python -X utf8 -m mujian serve @args

