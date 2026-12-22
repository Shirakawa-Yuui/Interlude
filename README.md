# 幕间 Interlude

### 幕间是什么

幕间是一个专门为了存储、阅读游戏（Galgame、RPG等）对话而生的工具。

本工具使用简单，只需简单几步就可以把“脏文本”转化为幕间识别的文本标准包。

不仅能阅读文本，还有简易的统计分析功能。包括：

- 能统计角色、章节、游戏内的总文本数。
- 能看某个角色在某章节、某游戏的占比等等。
- 能够建立自定义区域来分析其中的角色对话占比等等。

### 如何使用

1. 在`清洗`面板左上角， 点击`导出基础模板`。
2. 将脏文本的样本（指脏文本的一部分，例如某一章，给得越多越准确）与这份基础模板包给到LLM，让他生成合适的清洗包。
3. 点击`添加清洗包`将LLM给你的清洗包导入进去。
4. 点击你导入的`清洗包`，设置好你的脏文本目录，选择`清洗并导入`

如果出现清洗不彻底的情况，可以右键文本，使用`显示原句`功能进行纠正。

现在，你已经完成文本的导入了，开始阅读吧。

## 下载与运行

Windows 版可从本仓库的 Releases 页面下载。解压后运行 `Interlude.exe` 即可。

## 环境要求

- Windows 10/11 x64
- Python 3.10+
- Node.js 22.12+ 与 npm（Electron 45 与 @electron/packager 20 的要求）

## 本地开发

```powershell
python -m pip install -r requirements.txt pyinstaller
npm ci --prefix frontend
npm ci --prefix desktop/reader
```

构建前端：

```powershell
npm run build --prefix frontend
```

启动开发窗口（Electron 会自动启动本地后端服务）：

```powershell
npm start --prefix desktop/reader
```

## 打包

```powershell
.\scripts\build_desktop.ps1
```

打包完成后，运行文件位于 `release/reader/Interlude-win32-x64/Interlude.exe`。

## 文件格式

- **`.scc` 清洗包**：ZIP 单文件，内含 `rulepack.json` 与 `manifest.json`。
- **`.sct` 标准文本包**：ZIP 单文件，内含 `manifest.json`、`characters.json`、`scenes.json`、`textpack.jsonl`、`report.html` 等。
- 清洗包基础模板在 `assets/templates/cleaning-pack-base/`，其中 `make_scc.ps1` 可以把规则 JSON 打成 `.scc`。


## 开源协议

本项目采用 [MIT License](LICENSE) 开源。

Copyright (c) 2026 Shirakawa-Yuui

完整协议文本见 [LICENSE](LICENSE)。
