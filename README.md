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

启动本地服务：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -X utf8 -m mujian.reader_server --host 127.0.0.1 --port 8765
```

浏览器打开 `http://127.0.0.1:8765`。源码运行时的数据位于 `data/`（该目录不进入版本库）。

也可以启动 Electron 开发窗口：

```powershell
npm start --prefix desktop/reader
```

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

`release/reader/releases/stable/` 保存完整 ZIP、组件 ZIP 与 `latest.json` 清单。当前版本只生成供下个版本更新器使用的结构，客户端更新器尚未接入。

离线重建 Electron 时，可以设置 `ELECTRON_ZIP_DIR` 指向本地 `electron-v33.4.11-win32-x64.zip` 缓存目录。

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

部分样例测试可通过 `MUJIAN_SAMPLE_DIR` 指定外部脏文本目录；没有样例时会自动跳过，仓库不附带样例作品文本。
