# 幕间 Interlude

幕间是一个本地运行的中文文本工作台：把脏文本清洗为 `.sct` 标准文本包，再进行阅读、角色查看与分析。

- **清洗**：选择 `.scc` 清洗包 → 选择脏文本目录 → 生成 `.sct` 或直接载入。
- **阅读**：对白、章节、搜索、收藏、场景、原句对照、字号与主题。
- **角色与分析**：人物名录、别名、出场统计、时间轴与角色排行。
- 不接任何 LLM API，不内置任何作品文本，也不自带默认规则。

## 环境要求

- Windows 10/11 x64
- Python 3.10+
- Node.js 20+ 与 npm
- 打包启动器需要 Windows 自带的 .NET Framework 4 `csc.exe`

## 开发环境

```powershell
python -m pip install -r requirements.txt pyinstaller
npm ci --prefix frontend
npm ci --prefix desktop/reader
```

构建前端（输出到 `src/mujian/web_dist`）：

```powershell
npm run build --prefix frontend
```

启动开发窗口（唯一开发入口，Electron 会自动拉起本地后端服务，无需单独启动服务器）：

```powershell
npm start --prefix desktop/reader
```

源码运行时的数据位于 `data/`（该目录不进入版本库）。

## 打包

```powershell
.\scripts\build_desktop.ps1
```

脚本依次执行前端构建、PyInstaller 后端打包、Electron 打包、启动器编译和发行包结构生成。输出位于：

```text
release/reader/Interlude-win32-x64/
  Interlude.exe              # 带图标的用户入口（无 CMD 窗口）
  InterludeCore.exe          # Electron 主体
  resources/backend/         # mujian-reader-server.exe
  resources/web/             # 前端静态资源
  resources/templates/       # 清洗包基础模板
  resources/app/             # Electron 外壳
  resources/components.json  # 本地组件哈希
```

`release/reader/releases/stable/` 保存完整 ZIP、组件 ZIP 与 `latest.json` 清单。

离线重建 Electron 时，可以设置 `ELECTRON_ZIP_DIR` 指向本地 `electron-v33.4.11-win32-x64.zip` 缓存目录。

## 发布与更新流程（GitHub Releases）

更新源设在本仓库的 GitHub Releases：

```text
https://github.com/Shirakawa-Yuui/Interlude/releases/latest/download/latest.json
```

`version.json` 里的 `update` 配置记录了 provider、repository、tag 前缀与清单资产名。打包时会生成 `release/reader/github-release/v<version>/`，里面是适合直接上传到 GitHub Release 的平铺资产：

- `latest.json`：清单中的组件与完整包 URL 已改写为 GitHub Release 绝对地址
- `web-<version>-win-x64.zip`
- `shell-<version>-win-x64.zip`
- `templates-<version>-win-x64.zip`
- `backend-<version>-win-x64.zip`
- `Interlude-<version>-win-x64-full.zip`

发布步骤：

1. 修改 `version.json` 的 `version`。
2. 提交并推送。
3. 推送与版本一致的 tag，例如 `v1.0.1`。
4. GitHub Actions 的 `Release Interlude` 工作流会在 `windows-latest` 上构建，并调用 `gh release create` 把上述资产上传到本仓库的 GitHub Release；`latest.json` 同时作为 Release 资产上传。
5. Release 必须作为正常正式版发布（不能是 draft / pre-release），`releases/latest/download/latest.json` 才会指向它。

GitHub Actions 工作流位于 `.github/workflows/release.yml`。私有仓库阶段的 Release 资产需要登录才能读取；更新器要匿名检查更新，需要在验证完成后将本仓库公开（当前仓库仍为 Private）。

## 客户端更新器（V1.0.1）

设置 → 更新：

1. **检查更新**：读取 `releases/latest/download/latest.json`，比较版本和 `resources/components.json` 的组件哈希。
2. **下载更新**：只下载哈希变化的组件 ZIP，核对大小和 SHA-256，保存到用户目录的 `updates/<version>/`。
3. **重启并安装**：退出主进程后由 `apply-update.cjs` 助手备份受影响路径、解压替换组件、写入新的 `components.json` 并重新启动应用。
4. **回滚**：更新失败或新版本 30 秒内未确认启动时自动恢复备份并重启旧版本；更新成功后设置里保留「回滚到上一版本」按钮，可手动恢复。

更新助手、核心逻辑分别在 `desktop/reader/apply-update.cjs`、`desktop/reader/updater-core.cjs`；IPC 由 `main.cjs` / `preload.cjs` 暴露。组件包只替换 `resources/app`、`Interlude.exe`、`resources/update-config.json`、`resources/web`、`resources/templates`、`resources/backend/mujian-reader-server.exe` 中发生变化的部分，不触碰用户库与配置。

## 文件格式

- **`.scc` 清洗包**：ZIP 单文件，内含 `rulepack.json` 与 `manifest.json`；不兼容旧的 `.rulepack.json`。
- **`.sct` 标准文本包**：ZIP 单文件，内含 `manifest.json`、`characters.json`、`scenes.json`、`textpack.jsonl`、`report.html` 等。
- 清洗包基础模板在 `assets/templates/cleaning-pack-base/`，其中 `make_scc.ps1` 可以把规则 JSON 打成 `.scc`。

## 版本与图标

- 版本号、名称和发布通道统一记录在根目录 `version.json`。
- 图标原图在 `desktop/reader/assets/icon-256.png`，运行 `python scripts/make_icon.py` 生成多尺寸 `icon.ico`。
- 启动器源码在 `desktop/reader/launcher/InterludeLauncher.cs`，由打包脚本编译为 `Interlude.exe`。

## 用户数据

以下内容仅在本机产生，已在 `.gitignore` 中排除，不应提交：

- `data/`：作品库、SQLite 数据库、配置、用户清洗包
- `release/`、`artifacts/`、`.build/`、`.tmp/`、`.tools/`：构建和 QA 产物
- `src/mujian/web_dist/`、`node_modules/`：可重新生成的依赖或构建结果

打包版的便携数据位于 `InterludeData/`。V1.0 首次启动会把旧的 `MujianReaderData/` 迁移到新目录。

## 测试

```powershell
$env:PYTHONPATH = "$PWD\src"
python -X utf8 -m unittest discover -s tests -q
```

仓库不附带样例作品文本；样例相关的历史测试不在本仓库。
