// @electron/packager 20 改为纯 ESM 命名导出，不再有 default export。
import { packager } from '@electron/packager'
import fs from 'node:fs'
import path from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const appRoot = path.resolve(here, '..')
const projectRoot = path.resolve(appRoot, '..', '..')
const releaseRoot = path.join(projectRoot, 'release', 'reader')
const backendExe = path.join(releaseRoot, 'backend', 'mujian-reader-server.exe')
const versionInfo = JSON.parse(fs.readFileSync(path.join(projectRoot, 'version.json'), 'utf8'))
const appName = versionInfo.name_en || 'Interlude'
const appIcon = path.join(appRoot, 'assets', 'icon.ico')
if (!fs.existsSync(appIcon)) {
  console.error('缺少应用图标：' + appIcon)
  process.exit(1)
}

if (!fs.existsSync(backendExe)) {
  console.error('缺少阅读器后端可执行文件：' + backendExe)
  console.error('请先运行 scripts/build_desktop.ps1（或 scripts/build_reader_backend.ps1）。')
  process.exit(1)
}
const appPaths = await packager({
  dir: appRoot,
  name: appName,
  executableName: `${appName}Core`,
  platform: 'win32',
  arch: 'x64',
  out: releaseRoot,
  overwrite: true,
  asar: false,
  icon: appIcon,
  // 离线重建时可显式指定包含对应 Electron 版本 win32-x64 zip 的目录，避免网络不可达时下载失败。
  ...(process.env.ELECTRON_ZIP_DIR ? { electronZipDir: process.env.ELECTRON_ZIP_DIR } : {}),
  prune: true,
  ignore: [/^\/release($|\/)/, /^\/scripts($|\/)/, /^\/launcher($|\/)/, /^\/node_modules($|\/)/, /^\/package-lock\.json$/],
  appVersion: versionInfo.version,
  win32metadata: {
    CompanyName: 'Interlude',
    FileDescription: '幕间',
    ProductName: '幕间',
    OriginalFilename: `${appName}Core.exe`,
  },
})

function buildLauncher() {
  const launcherDir = path.join(releaseRoot, 'launcher')
  const launcherOutput = path.join(launcherDir, `${appName}.exe`)
  const launcherSource = path.join(appRoot, 'launcher', 'InterludeLauncher.cs')
  const cscCandidates = [
    path.join(process.env.WINDIR || 'C:\\Windows', 'Microsoft.NET', 'Framework64', 'v4.0.30319', 'csc.exe'),
    path.join(process.env.WINDIR || 'C:\\Windows', 'Microsoft.NET', 'Framework', 'v4.0.30319', 'csc.exe'),
  ]
  const csc = cscCandidates.find((p) => fs.existsSync(p))
  if (!csc) {
    console.error('找不到 .NET Framework 4 的 csc.exe，无法构建启动器。')
    process.exit(1)
  }
  fs.mkdirSync(launcherDir, { recursive: true })
  const numbers = String(versionInfo.version).split('.').map((n) => parseInt(n, 10) || 0)
  const assemblyVersion = `${numbers[0]}.${numbers[1]}.${numbers[2]}.0`
  const versionSource = path.join(launcherDir, 'LauncherVersion.g.cs')
  fs.writeFileSync(versionSource, [
    'using System.Reflection;',
    '[assembly: AssemblyTitle("幕间")]',
    '[assembly: AssemblyProduct("幕间")]',
    '[assembly: AssemblyDescription("Interlude Launcher")]',
    `[assembly: AssemblyFileVersion("${assemblyVersion}")]`,
    `[assembly: AssemblyInformationalVersion("${versionInfo.version}")]`,
    `[assembly: AssemblyVersion("${assemblyVersion}")]`,
    '',
  ].join('\n'), 'utf8')
  const result = spawnSync(csc, [
    '/nologo', '/target:winexe', '/optimize+', '/codepage:65001',
    `/out:${launcherOutput}`, `/win32icon:${appIcon}`,
    '/reference:System.Windows.Forms.dll', versionSource, launcherSource,
  ], { stdio: 'inherit' })
  if (result.status !== 0) process.exit(result.status || 1)
  console.log('Launcher:', launcherOutput)
  return launcherOutput
}

const launcherExe = buildLauncher()
for (const out of appPaths) {
  const res = path.join(out, 'resources')
  fs.cpSync(path.join(releaseRoot, 'backend'), path.join(res, 'backend'), { recursive: true })
  fs.cpSync(path.join(projectRoot, 'src', 'mujian', 'web_dist'), path.join(res, 'web'), { recursive: true })
  fs.cpSync(path.join(projectRoot, 'assets', 'templates'), path.join(res, 'templates'), { recursive: true })
  fs.writeFileSync(path.join(res, 'update-config.json'), JSON.stringify({
    ...(versionInfo.update || {}),
    channel: versionInfo.channel || 'stable',
  }, null, 2) + '\n', 'utf8')
  // 用户入口：无控制台窗口的启动器 EXE（带图标），内部负责清理环境并启动 InterludeCore.exe。
  fs.copyFileSync(launcherExe, path.join(out, `${appName}.exe`))
  console.log('Packaged:', out)
}

const bundleScript = path.join(projectRoot, 'scripts', 'make_update_bundle.py')
if (fs.existsSync(bundleScript)) {
  const py = process.env.MUJIAN_PYTHON || 'python'
  const result = spawnSync(py, ['-X', 'utf8', bundleScript, '--app-dir', appPaths[0], '--project-root', projectRoot, '--output-root', path.join(releaseRoot, 'releases')], { stdio: 'inherit' })
  if (result.status !== 0) process.exit(result.status || 1)
}
