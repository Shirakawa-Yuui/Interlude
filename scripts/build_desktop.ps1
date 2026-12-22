# Build Interlude desktop app: frontend -> backend exe -> Electron package -> release bundles.
# Prerequisites: Python 3.10+ with requirements.txt and PyInstaller; Node.js with npm.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$src = Join-Path $root 'src'
$env:PYTHONPATH = $src + $(if ($env:PYTHONPATH) { ';' + $env:PYTHONPATH } else { '' })
$build = Join-Path $root '.build'
$backendOut = Join-Path $root 'release\reader\backend'
$spec = Join-Path $build 'spec'
New-Item -ItemType Directory -Force -Path $backendOut,$spec | Out-Null

Push-Location (Join-Path $root 'frontend')
try {
  npm run build
  if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
} finally { Pop-Location }

python -m PyInstaller --noconfirm --clean --onefile --console --name mujian-reader-server `
  --paths $src --collect-data mujian --collect-submodules uvicorn --collect-submodules fastapi `
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto --hidden-import uvicorn.protocols.http.auto `
  --hidden-import uvicorn.protocols.websockets.auto --hidden-import uvicorn.lifespan.on `
  "--add-data=$root\assets\templates;assets\templates" `
  --distpath $backendOut --workpath (Join-Path $build 'reader-backend') --specpath $spec `
  (Join-Path $root 'scripts\entry_reader_server.py')
if ($LASTEXITCODE -ne 0) { throw 'Reader backend PyInstaller build failed' }

Push-Location (Join-Path $root 'desktop\reader')
try {
  npm run package
  if ($LASTEXITCODE -ne 0) { throw 'Electron packaging failed' }
} finally { Pop-Location }
Write-Host 'Interlude build complete: release\reader\Interlude-win32-x64'
