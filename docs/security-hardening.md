# 1.0.7 安全加固（V-01 / V-02 / V-04 / V-05 / V-06）

> 本地开发分支加固；未改版本号、未推送、未发版。审查来源与原始 PoC 见
> `Interlude-review-20261222/report` 与 `evidence`（该报告针对 1.0.1）。

## V-01 分析 tooltip 存储型 DOM XSS

- `frontend/src/components/workspace/AnalysisPane.vue` 的三处 tooltip `formatter`
  改为纯文本，基础 tooltip 设置 `renderMode: 'richText'`，ECharts 用 canvas 绘制，
  不再把角色名等动态内容拼进 HTML。
- `frontend/vite.config.ts` 在生产构建注入 CSP meta；后端
  `src/mujian/server/app.py` 给 SPA/静态响应加
  `Content-Security-Policy`、`X-Content-Type-Options: nosniff`、`Referrer-Policy`。
  开发模式由 Vite 提供页面，不加生产 CSP，保留 HMR。
- 回归：读取 `AnalysisPane.vue` 的 `<script setup>` 断言使用 richText 且无 HTML
  拼接；请求 `/` 断言 CSP/nosniff 头。

## V-02 恶意 `.sct` 读取包外文件

- `importer.import_textpack` 不再写入 manifest 的 `game.dir_path`，`dir_path` 固定为
  服务端解析到的实际库副本目录 `str(p)`。
- `app.py` 新增 `_safe_source_context()`：读取根固定为 `library/<game_id>`，拒绝
  绝对路径、盘符、UNC、冒号/ADS、NUL、`..`、重解析点越界，`resolve()` 后再确认
  仍在作品目录内；单文件上限 8 MB、上下文最多 80 行。旧数据库里残留的恶意
  `dir_path/source_path` 也无法再越界。
- 回归：绝对路径 / 跨目录相对路径 / 盘符 / 共享路径 / ADS / NUL / `..` 均返回空，
  合法包内相对路径仍能读取并受限；通过启动导入构造恶意 manifest，确认数据库
  `dir_path` 为库副本路径且 `/api/lines/{uid}` 不泄露 canary。

## V-04 清洗 slug 逃逸与输出覆盖

- `server/cleaning.py`：`clean_and_load` 的客户端 `slug` 必须经 `slugify()`，不再直接
  作为目录名；`mode=clean` 拒绝输出父目录不存在或已存在的目标（避免覆盖）。
- `pipeline.clean_directory()` 在服务端再次 `slugify()` 并校验 `out_dir` 位于
  `out_root` 内（defense in depth）。
- `server/containers.write_directory_zip()` 默认拒绝覆盖既有目标，并用随机 `.tmp`
  临时文件名替代固定 `.tmp`；所有现有调用方本来就选择不存在的路径。
- 回归：恶意绝对 `slug` 不再在暂存目录外产生文件且 `clean_and_load` 正常；对已有
  `.sct` 的 clean 返回 422 且原内容不变；直接 `write_directory_zip` 拒绝覆盖。

## V-05 Electron 运行时与导航 / IPC

- `desktop/reader/launcher/InterludeLauncher.cs` 移除固定参数 `--no-sandbox`。
- `desktop/reader/package.json` + lock：Electron `33.4.11` → `45.8.2`；
  `@electron/packager` `18.4.4` → `20.3.1`（按 v20 改为命名导出 `packager`）。
  `package.mjs` 已同步。Node 要求升为 `>=22.12.0`，CI `node-version` 与 README 更新。
- `desktop/reader/main.cjs`：
  - `will-navigate` / `will-redirect` 只允许当前本地后端 origin；
  - `setWindowOpenHandler` 仅允许 `https://github.com` 外链并交给系统浏览器；
  - `will-attach-webview` 拒绝；
  - 权限请求/检查默认拒绝，只放行同源主窗口的 `clipboard-sanitized-write`
    （复制台词按钮），不放行 clipboard-read/media 等；
  - 所有 `ipcMain.handle` 经 `handleTrusted` 校验 `event.sender === mainWindow.webContents`
    与 `event.senderFrame.url` 同源；
  - 打包版忽略 `MUJIAN_UPDATE_MANIFEST_URL` 环境变量覆盖（开发版仍可联调）。
- 纯 Node 模块 `desktop/reader/security.cjs` 做 URL / 权限判定，测试
  `tests/desktop-security.test.cjs`。Python 测试静态断言启动器无 `--no-sandbox`、
  主进程有导航/IPC/权限校验、依赖版本与 CI Node 版本。

**验证限制**：本机已用 Node 22 安装 `electron@45.8.2`、`@electron/packager@20.3.1`
并校验模块导入与 JS 语法；此自动化环境（Windows 10 19045 受限会话）中沙箱
Electron 启动在本窗口前退出（0x80000003），无法完成打包版 GUI 拖拽/复制/权限
冒烟；需要在普通桌面 Windows 环境打包后补跑。

## V-06 包内 report.html 同源活动 HTML

- 删除 `/api/games/{game_id}/report` 端点（前端未使用该入口）；请求现在落入 API
  404，不再同源返回包内 `report.html`。
- 回归：导入带 `<script>` 的 `report.html` 后请求该路径返回 404 且响应不含脚本。

## 未包含在本轮（仍开放）

V-07 ReDoS、V-08 解压/请求体资源上限、V-10 导出公式注入、V-11 本地 API token /
健康接口路径暴露 / 明文数据、V-12 发布 CI 其余供应链加固。
