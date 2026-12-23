# 数据库 v2：按作品拆分的重数据

> 状态：自 v1.1.0 起数据库 v2 默认启用，v1.1.1 加入库内存储压缩，v1.1.2 加速章节删除，v1.1.3 改用 onedir 后端并加入轻量加载窗，v1.1.4 修复启动阅读点恢复与方向键滚动，v1.1.5 改用数据库全局最新阅读点恢复，v1.1.6 分开保存滚动锚点与单句高亮，v1.1.7 精简共享索引与压缩分析缓存，v1.1.8 支持可置顶项的自定义顺序与拖动排序，并以稀疏索引支持隐藏台词及其统计排除，v1.1.9 修复重新导入作品后旧阅读进度和隐藏记录残留，v1.1.10 更新检查增加 GitHub API 备用路径；当前应用版本为 v1.1.10。
> v2 默认启用：启动维护发现仍是旧共享布局且没有回退标记时，会自动迁移并切换。

## v1.1.7 存储整理

首次升级后由后台启动维护执行一次（`meta.storage_compact_v2 = 1` 后跳过）：

- 对共享库和历史遗留的空 `lines_fts` 执行 FTS5 `optimize`，清掉旧索引块。
- 对每个工作库执行 `lines_fts optimize`，清掉章节删除/重导留下的 FTS 段。
- 清空旧版 `v3` 分析缓存；`analysis_cache.payload` 使用 zlib 压缩（当前 `CACHE_VERSION = v5r`）。
- `line_directory` 改为 `WITHOUT ROWID`，删除 `idx_line_directory_game` 二级索引；
  按 `line_uid` 的行归属查询不变，按作品清理目录时扫描该表。
- 删除未使用的 `lines.created_at` 列（约每行 24 字节）；旧 v1 共享库迁移、工作库回退均兼容此差异。
- 每个工作库是单作品库，`idx_lines_game_gidx` / `idx_lines_speaker` / `idx_lines_review`
  去掉冗余的 `game_id` 前缀后重建。`scene`、`route` 索引保留。
- 最后对各工作库和共享库 `VACUUM`。维护只跑一次，期间可能占用磁盘和后台时间。

### 分析缓存 v5r 与逐章输入

- 结果缓存指纹使用 `games.content_revision` 校验台词内容，缓存命中不再对所选台词做全量 SUM 扫描；
  场景/角色/作品元数据仍参与指纹，内容写入路径负责递增 revision。
- 章节组合（`chapters`）的分析使用按需生成的 `analysis_chapter_inputs`：
  每章缓存 zlib 压缩的紧凑列 `id/speaker_id/char_count/gidx/line_uid/kind`，拼接后再算统计和峰值。
  行按 `(gidx,id)` 排序，与旧查询顺序一致；revision 变化时该章输入自动重建。
- 该表由分析请求懒创建/懒填充，不属于初始 schema，未做过章节分析时不会占用空间。
  在 v1.1.7 的 S 数据副本上，138 章全部生成约增加 4.2 MiB payload、总文件 4.36 MiB。

## 布局

```
<data>/mujian.sqlite3                共享库
<data>/library/<game_id>/work.sqlite3 每部作品的独立工作库
```

共享库保留：作品目录 `games`、轻量摘要 `game_catalog`、章节/路线/角色/别名、
收藏、阅读进度、自定义场景、台词修改、搜索历史、导入缓存指纹、以及
`line_directory(line_uid → game_id)` 行归属目录。

工作库只包含重数据（`WORK_DB_SCHEMA_VERSION = 3`；旧 v2 库在升级维护中自动迁移）：

- `line_rows`：真正的台词表，用 `*_code` 整数引用字典表
- `lines`：兼容旧 SQL 的视图；原列名/列顺序不变，`INSERT/UPDATE/DELETE`
  由 INSTEAD OF 触发器写回 `line_rows`
- `line_games / line_routes / line_scenes / line_speakers / line_kinds /
  line_source_rules / line_source_paths / line_chapter_titles / line_anchor_statuses`
  字典表（`code,value`）
- `line_rows` 上的 5 个索引和 `line_uid` 唯一索引
- `lines_fts`（FTS5 trigram；迁移时保持 rowid 与 `lines.id` 一致）
- `speaker_stats`
- `timeline_buckets`
- `analysis_cache`

工作库不创建 `games` 等共享表的空副本，也不声明跨库外键。打开工作库时把共享库
`ATTACH DATABASE ... AS shared`，SQLite 对未限定 schema 的表名会回落到附加库，
因此原有的 `lines JOIN characters/scenes/bookmarks` 等单作品查询几乎可以原样执行。

## 路由

`mujian.server.store.LibraryStore` 每次请求持有一个共享库连接，并延迟打开该
请求访问到的工作库连接：

- `store.shared`：共享库连接（轻量读、用户状态写入、全局搜索历史等）。
- `store.for_game(game_id)`：v2 布局返回工作库连接；共享布局或未启用 v2 时直接
  返回共享库连接（v1.0.7 行为不变）。
- `store.line_owner(line_uid)` / `line_connection(line_uid)`：先查共享
  `line_directory`，按行定位的接口（`/api/lines/{line_uid}`、台词编辑、审核、
  收藏）据此选择作品连接。
- `store.commit()` / `rollback()` / `close()`：统一管理本请求打开的所有连接。

已切换到路由层的接口/模块：阅读窗口与章节、阅读器内搜索、全局搜索（逐作品
FTS 后按 `game_id, gidx` 合并分页）、分析及缓存、角色与别名（同步刷新工作库
FTS 的 speaker_search）、审核/还原、正文编辑/恢复、收藏与标签、自定义场景与
场景栏、书签栏、作品详情/列表摘要、总览、导入/删除/章节删除与正文重导。

## 轻量作品摘要

`game_catalog` 新增 `dialogue_count`、`narration_count`、`review_count`、
`top_speakers`，由 `refresh_game_catalog()` 在导入、审核、改正文、删章节时更新。
v2 下 `/api/games` 与 `/api/overview` 直接批量读取 `game_catalog` 和共享库的
收藏/场景计数，不再逐部打开工作库。旧数据库升级时，`init_db` 补列并把目录行
标为 `exact=0`，由启动维护在后台重算；尚未精确的行仍安全回退到慢路径。

## 跨作品场景 / 收藏读模型

场景栏和收藏栏是跨作品查询：若为每条记录打开一次工作库，N 条记录就是 N 次
open + validate + ATTACH。v2.1 起在共享库维护两类派生索引（工作库 `lines` 仍是
唯一事实来源）：

- `games.content_revision`：作品内容版本。改正文、审核、重导、章节删除、
  场景锚点变化会递增版本。
- `custom_scene_index`：每个自定义场景的 `start_gidx/end_gidx`、场景边界、
  行/字数、top speakers 统计以及起始/结束台词快照；`rail_scenes`、场景公开
  模型、`cleanup_overlapping_scenes` 都从共享库读取。
- `bookmark_line_cache`：被收藏台词的共享快照（含 `line_json` 便于完整
  `line_public` 装配）；场景的 `bookmark_count` 也由它在共享库计算。

缓存按 `content_revision` 懒刷新：只有缺失/过期的作品才会打开一次工作库，
并且一次操作批量刷新该作品的所有场景或收藏。首次升级/首次读取会做一次性
回填（10,000 规模实测约 102 秒，发生在后台，不应计入热路径延迟）。
`rail_scenes` / `rail_bookmarks` 在缓存就绪后不再打开工作库；场景/收藏全量
接口增加 `limit`/`offset` 参数用于分页（收藏响应仍返回未分页的 `total`）。
`/api/overview` 只取最近 4 条收藏/场景的摘要与共享库计数，不再调用两个全量
详情函数。

## 库内存储压缩

标准包 JSONL 与 `raw_context` 都包含大量可去重内容，v2 下使用以下内部格式
（导出的 `.sct` 仍是标准明文包）：

- **JSONL gzip**：库内 `textpack.jsonl` / `line_uid_map.jsonl` 存为
  `.jsonl.gz`；`package_files.py` 提供透明读写，导入完成若处于 work 布局会
  直接压缩，改正文/删章节/校验/导出均自动识别。导出时先解压成明文再打 zip。
  压缩文件改变了大小/时间戳，因此压缩后会重算 `library_import_stamp`，避免
  下次启动被误判为内容变化而重导。
- **raw_context 规范化**：旧数据每句重复存 ±5 行窗口（约 63 MiB）。现在
  `lines.raw_context` 在 work 布局中保持 `'[]'`，原文按作品/源文件只存一份
  zlib 压缩的 `line_raw_context_files`（共享库，约 3 MiB）。普通台词窗口/
  搜索响应不再携带 `raw_context`；`/api/lines/{uid}` 详情按
  `source_line_start/end` 重建成原来的窗口（验证 81,913 句全部一致），失败时
  仍回退到包内原文或 `raw_text`。删除章节会同步重建该作品的原文表。
- **一次性迁移**：work-v2 启动维护用共享库 meta 标记
  `storage_package_gzip_v1` / `storage_raw_context_v1`；首次运行完成压缩、
  规范化与工作库 `VACUUM`，之后启动为无操作。新导入直接按新格式写入，不需要
  重导。停止使用旧 `MUJIAN_WORK_DB=0` 时保持旧存储语义。
- **删除章节**：`filter_jsonl_by_scene()` 按行字节流过滤 `textpack` 并保留其余
  原始 JSON 字节（不再逐行 JSON 解码/重编码整份 60 MB 文本包）；只删除受影响
  的 `line_directory` 行，不重建整个行目录；原文上下文表保持不变，仅清理不再
  被引用的源文件条目。5,474 行章节的删除在测试副本上从约 5.1 秒降到 1.5 秒。

按本机 3 部实际作品副本验证：reader-data 从 355.73 MiB 降到 141.97 MiB；
81,913 句的 raw_context 重建全部一致。

后端采用 PyInstaller **onedir** 打包：`resources/backend/` 内含
`mujian-reader-server.exe` 与 `_internal/` 运行库，每次启动不再解压约 27.3 MiB
的 `_MEI*`。Electron 启动后端时仍为每次运行创建
`InterludeData/tmp/backend-<pid>-*` 作为该后端的 TEMP，退出时结束进程树后清理。
旧版本留下的 `_MEI*` 目录仍需手动清理一次。

## 切换与回退

实现在 `mujian/server/work_database.py`：

- `migrate_all_work_databases(db, library)`：逐部生成并校验工作库，不删除旧库。
- `activate_work_databases(db, library)`：
  1. 旧共享布局下从共享库强制重迁每部作品（因此回退后再次激活也会取回最新数据）；
  2. 逐表校验行数（lines / FTS / speaker_stats / timeline_buckets /
     analysis_cache）、FTS rowid 关联与完整性、quick_check；
  3. 回填 `line_directory`，在同一共享库事务里清空共享重表并写入
     `meta.storage_layout = work-v2`；
  4. 任意一步失败都会回滚，不写布局标记，旧共享库保持原样。
- `rollback_work_databases(db, library)`：把工作库里的最新重数据合并回共享库
  （保留审核、正文修改、统计与缓存；共享 `lines.id` 会重新分配，`line_uid`
  不变，FTS 按共享库当前数据重建），写回 `storage_layout = shared-v1`。
  回退后工作库文件保留但不被路由使用，下次激活时从共享库重迁覆盖。
- `remove_work_database(library_root, game_id)`：删除单部作品的工作库及 WAL/SHM。

### 启停方式

默认（`MUJIAN_WORK_DB` 未设置或为 `auto`）：启动维护自动检查共享库
`meta.storage_layout`。若是旧共享布局且没有回退标记，就自动迁移全部作品并
激活 v2；已是 `work-v2` 则为空操作。首次升级后的启动会完成这次一次性迁移。

可用环境变量覆盖：

| 值 | 行为 |
| --- | --- |
| 未设置 / `auto` | 默认；未启用则自动迁移并启用 |
| `1` / `activate` / `v2` / `on` / `force` | 强制迁移并启用（可越过回退标记） |
| `rollback` / `legacy` | 回退到共享布局，并写入持久回退标记 |
| `0` / `off` / `shared` / `disable` | 本次启动不自动切换（不回退已有 v2） |

布局写入共享库 `meta.storage_layout`，之后不带开关重启仍保持当前布局。
**回退过的库不会被默认启动再次自动迁移**：回退会写入
`meta.work_db_auto_disabled=1`，需要再次启用时用 `MUJIAN_WORK_DB=1` 强制激活
（激活成功会清除该标记）。

桌面版默认延迟启动，因此首次自动迁移发生在后台线程、窗口已可交互之后。
`SwitchGate` 保证并发安全：普通 API 请求在迁移/回退期间等待（先等待已进入
的请求完成，再独占迁移），`/api/health` 与 `/api/startup-status` 绕过闸门，
窗口与就绪检查不被长迁移卡住；迁移完成后的请求直接读取新布局，不会把
迁移过程中的编辑写进随后清空的旧共享重表。迁移后的启动维护与 v1.0.7 一样
在后台进行，不阻塞普通数据请求。手动 `activate` / `rollback` 仍建议停止
应用后用维护脚本或在启动开关中进行。

2. 应用停止时使用运维脚本（`reader-data` 一般位于
   `InterludeData/reader-data`）：

   ```powershell
   python -X utf8 scripts/work_database_admin.py status   --data-dir <reader-data>
   python -X utf8 scripts/work_database_admin.py migrate  --data-dir <reader-data>
   python -X utf8 scripts/work_database_admin.py activate --data-dir <reader-data>
   python -X utf8 scripts/work_database_admin.py rollback --data-dir <reader-data>
   ```

   运行中的应用不要在外部直接执行 activate / rollback；用启动开关或先停应用。

### 导入 / 删除同步

- v2 下导入新作品会先 `create_empty_work_database`，再在作品连接上执行
  `import_textpack`；共享库的 `games` 等通过附加库同一连接写入。
- 启动重导（缓存指纹变化）、审核还原、章节删除都会更新当前工作库的
  `lines`/FTS/统计/缓存，并同步 `line_directory`、`game_catalog`。
- 删除作品会在关闭缓存连接后删除工作库与标准包副本；导出标准包时排除
  `work.sqlite3*`。

### 已知限制

- 回退是“工作库 → 共享库”的合并，会重排共享 `lines.id`（`line_uid` 不变）。
- 激活/回退需要独占写入窗口；不要在应用运行中交替切换。
- 没有 `game_id` 的全局搜索必须逐部作品查询各自的 FTS，作品数量极大时仍有
  开库开销（功能正确性已覆盖；未做大库搜索性能承诺）。
- v1 原型阶段生成、复制了整份 SCHEMA 的旧 `work.sqlite3` 会被 `is_work_database`
  判定为无效并在激活时强制重迁，不会遮蔽共享表。

## 验证

```powershell
$env:PYTHONPATH = "$PWD\src"
python -X utf8 -m unittest discover -s tests -p "test_*.py"
```

覆盖：旧迁移用例、激活行数校验/失败保护、v1 与 v2 下 34 个读接口快照逐字段
等价、跨作品全局搜索分页/标签/自定义场景过滤、收藏/场景栏、角色与别名、
审核批量与还原、正文改写与回退合并、v2 下导入新作品/删除章节/删除作品、
启动开关与 v2 重导、导出不含工作库。

10,000 部作品目录基准（Windows、Python 3.10.6、SQLite 3.37.2，TestClient）：

```powershell
python -X utf8 scripts/benchmark_work_database.py
```

一次实测（合成 10,000 部空作品 + 各自有效工作库，默认启用与请求闸门就位后）：
create_app 约 181 ms；`/api/health` 约 17 ms；`/api/library/tree` 约 471 ms；
`/api/library/rail/scenes` 约 57 ms；补齐轻量目录后 `/api/games` 约 1,105 ms、
`/api/overview` 约 1,086 ms（此前逐部开工作库约 202 秒）。

### 等量场景 / 收藏规模基准

```powershell
python -X utf8 scripts/benchmark_work_scale.py --works 10000 --points 10000 --repeats 3
```

固定两档：1,000 部和 10,000 部作品，每部 3 句台词、每部一个自定义场景和一个
收藏；索引回填完成后取 3 次中位数。同一 Windows/Python 3.10.6/SQLite 3.37.2
环境实测（ms）：

| 接口 | 1,000 档 | 10,000 档 | 优化前 1,000 档 | 优化前 10,000 档 |
|---|---:|---:|---:|---:|
| `/api/library/rail/scenes?limit=40` | 103.9 | 423.9 | 10,271 | 176,822 |
| `/api/library/rail/bookmarks?limit=40` | 39.7 | 215.1 | 9,876 | 184,709 |
| `/api/overview` | 165.6 | 1,410.1 | 57,886 | 683,522 |
| `/api/custom-scenes`（无 limit） | 569.5 | 9,937.9 | 33,091 | 未完成 |
| `/api/custom-scenes?limit=100` | 129.6 | 156.3 | — | — |
| `/api/bookmarks`（无 limit） | 354.9 | 3,127.4 | 13,939 | 未完成 |
| `/api/bookmarks?limit=100` | 95.8 | 216.2 | — | — |

同一次运行的其余基准：`/api/health` 7.8 / 13.8 ms，`/api/library/tree` 60.3 / 468.5 ms，
`/api/games` 146.0 / 1,300.5 ms。

索引首次回填耗时：1,000 档 5.5 秒、10,000 档 101.7 秒（一次性、后台）。
不带 `limit` 的全量详情接口仍然受 17 MB / 12.8 MB 响应装配与序列化限制；
UI 热路径（场景栏/书签栏/overview）已不再逐作品开库。

### 合成数据磁盘占用

每部作品 3 句台词、1 个角色、1 个内置章节，等量自定义场景与书签（收藏）：

| 类别 | 1,000 档 | 10,000 档 |
|---|---:|---:|
| data 目录实际总占用 | 81.70 MB | 814.71 MB |
| 工作库合计（`library/<gid>/work.sqlite3`） | 78.12 MB | 781.25 MB |
| 单部工作库平均 | 80.0 KB | 80.0 KB |
| 共享库实测（含 WAL/SHM） | 3.57 MB | 33.46 MB |
| 其中：游戏目录/角色/章节/行目录 | 1.12 MB | 9.19 MB |
| 其中：自定义场景（表 + 索引缓存） | 1.23 MB | 12.07 MB |
| 其中：书签/收藏（表 + 台词快照） | 1.20 MB | 11.68 MB |

共享库拆分是用删除对应表并 `VACUUM` 后的紧凑页大小差值估算；游戏目录项包含
`games/game_catalog/characters/scenes/line_directory` 等共享元数据，不含工作库。
本项目的“书签”和“收藏”共用 `bookmarks` 表，不重复计费。
