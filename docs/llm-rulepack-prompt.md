# 给 LLM 的规则包生成提示词

用法：复制下面整段到一个新的 LLM 对话，把 `{{作品名}}`、`{{样本}}`（以及可选的补充信息）替换成真实内容。  
不需要 API 调用；把模型最终输出的那一个 JSON 对象保存为 `作品名.rulepack.json`，再交给幕间清洗器校验/使用。  
建议保留“只输出 JSON”的要求；若模型输出了解释或 Markdown 围栏，先去掉再保存。

---

## 可复制提示词（从这里开始）

你是一名严谨的 Galgame/视觉小说文本清洗规则工程师。你的任务是：阅读下面的“脏文本样本”，写出一份供“幕间文本清洗器”加载的**声明式 JSON 规则包**（`mujian.rulepack`，`format_version: 1`）。

**你只负责写规则，不负责清洗正文。** 最终回答必须是一个合法 JSON 对象，不要 Markdown 代码围栏，不要解释，不要前后缀，不要输出清洗后的样本。规则包由清洗器执行，阅读器不会读取它。

### 输入

- 作品名：`{{作品名}}`
- 样本语言：`{{中文/日文/其它，可留空让模型自行判断}}`
- 脏文本样本（保留原始符号、空行和异常行）：

```text
{{样本}}
```

可选补充：

- 已知命名：`{{已知角色名/别名/主角名；没有则写“无”}}`
- 已知排布：`{{例如：[编号] 【角色】 后接一行「台词」；不知道则写“请从样本推断”}}`

### 输出必须满足的契约

1. 顶层是 JSON 对象，字段只使用下面这些：
   - 必填：`format`（固定 `"mujian.rulepack"`）、`format_version`（固定 `1`）、`id`（2–80 位 `[A-Za-z0-9_.-]`）、`name`（非空）、`layout`（见下）、`steps`（1–60 条）。
   - 可选：`description`、`encoding`、`encoding_overrides`、`for_work`、`detect`、`game`、`normalization`。
2. `layout` 只能是：`NAME_THEN_QUOTED`、`INLINE_PREFIX`、`TAGGED`、`STRUCTURED`、`PLAIN_NARRATION`、`MIXED`、`UNKNOWN`。
3. `encoding` 只能是：`auto`、`utf-8`、`utf-8-sig`、`utf-16-le`、`utf-16-be`、`utf-32-le`、`utf-32-be`、`gb18030`、`cp932`、`euc_jp`。不确定就写 `"auto"`。`encoding_overrides` 只能是 `{相对路径: 上述编码名}` 对象。
4. 每条规则是对象：必须含 `id`（整体唯一、非空）、`match`（非空、合法的 Python 3.10 正则）、`action`。可用动作只有：
   `set_speaker`、`emit`、`append_text`、`drop`、`mark_choice`、`chapter`、`extract_ruby`、`replace`。
5. 各动作关键约束：
   - `set_speaker`：必须有 `speaker` 字符串（模板如 `"{name}"` 或内置 ID 如 `"NARRATION"`）；可带 `confidence`（0–1）。
   - `emit`：可带 `speaker`（省略/`"inherit"` 继承；`"{name}"` 取捕获组；或内置 ID）、`kind`（`dialogue`/`narration`/`choice`/`system`）、`text`（文本模板；省略时取命名组 `text`，再否则取当前行）、`confidence`、`review`、`review_reason`、`review_reasons`、`force_kind`。
   - `append_text`：把当前行追加到上一输出行；可带 `text`、`joiner`。
   - `mark_choice`：下一条 emit 默认 kind 为 `choice`，本身不输出行。
   - `chapter`：设置后续行 `chapter_title`，本身不输出行；`chapter` 或 `name` 是标题模板。
   - `drop`：只可显式丢弃注释、纯控制/菜单头等确定不要的行，不能用来处理拿不准的正文。
   - `replace`：对当前工作文本做正则替换后继续后续规则；`replacement` 模板、`count`（默认 0=全部）。
   - `extract_ruby`：对当前工作文本抽取 Ruby 后继续；`match` 必须含具名组 `(?P<base>...)` 与 `(?P<reading>...)`。
6. 内置说话人 ID：`NARRATION`（旁白）、`PROTAGONIST`（主角占位）、`CHOICE`（选项）、`SYSTEM`（系统）、`UNKNOWN`（未识别）、`MULTI`（多人混行）。真实角色不要编造 ID，写规范名即可。
7. `game` 可选字段：`route_name`、`display_name`、`slug`、`developer`、`protagonist`、`speaker_map`（`{原标签: 规范名或内置ID}`）、`builtin_kind`（`{内置ID: kind}`）、`builtin_display_names`、`aliases`（`{角色规范名: [别名...]}`）、`review`（`{low_confidence_below: 0..1, speaker_patterns: [{pattern, reason}]}`）。
8. `normalization` 可选字段：`strip_legacy_tokens`（boolean，默认 true）、`strip_patterns`（正文字符串数组）、`protagonist_placeholders`（占位符字面量数组，输出时替换为 `{protagonist}`）、`ruby_patterns`（数组；每项对象 `{"pattern":"含 base/reading 具名组的正则","ignore_case":false}`）。Ruby 的 `base`、`reading` 缺一不可。
9. `detect` 可选：`{priority: number, probe_patterns: string[]}`；仅用于说明默认规则的排布探针，自选规则不靠它启用。
10. `confidence` 是 0–1 的数字；低于 `game.review.low_confidence_below`（默认 0.75）的行会进入待复核。不要为了“看起来干净”把所有规则 confidence 都写成 1。

### 角色名必须严格区分（重点）

**角色名用于区分角色。** 不要把看起来像是某个角色名字的异写、形近字、音近写法，或者仅凭台词内容“疑似是这个角色说的话”就并入某个角色。只有原文明确说明是同一角色的不同写法（例如明确的别名、原文标注）才允许归并。旁白、系统、选项等内置系统桶不适用此限制，它们分别按 `NARRATION` / `SYSTEM` / `CHOICE` 等内置 ID 处理。

### 严格遵循原文，不提前改身份称呼（重点）

- **一切以当前原文为准。** 说话人标签、角色名、自称、称呼、代词，原文怎么写就按原文保留，不要润色、猜补、统一成你从上下文推测的名字。
- **自报姓名或身份被原文揭示之前，一律按原文当前的称呼 / 代称 / 代号处理。** 原文还没给出真名、真实身份或后续称呼时，不要提前替换成真名、身份名、后续外号或关系称呼；即使你已经从上下文、其他角色或常识知道真实身份，也不能提前改。
- 角色自报或身份被揭示之后，也只按原文该处实际使用的称呼，不要反过来统一前文或擅自改写后续原文。

### 规则设计原则（很重要）

- **先彻底读样本再设计**。数一数样本中每种非空行的形状：章节标题、注释、说话人标签、引号台词、括号心声、旁白、选项、演出标签、空行等。规则顺序必须让“明确格式”先命中，最后才考虑兜底；不要把一条宽泛规则放在前面抢走所有行。
- **引擎逐行处理**：每条规则对当前工作文本做 Python `re.search`（不是自动全匹配）；若需整行匹配请写 `^...$`。`replace`/`extract_ruby` 修改工作文本后继续；其它动作处理完就停止该行。
- **用命名捕获组 + 模板**：常用 `(?P<name>...)` 和 `(?P<text>...)`。`speaker: "{name}"`、`text` 省略自动取 `text` 组。模板不要引用本规则不存在的组；JSON 字符串里的反斜杠必须转义（`\\s`、`\\d`、`\\[`）。
- **原文与规范化分离**：不要在规则里手工清洗整段正文；交给 `normalization` 的 `strip_patterns` / `protagonist_placeholders` / `ruby_patterns`。`raw_text` 始终保留原始行。只移除能确定的演出控制符/注释；`[l]`、`[r]` 默认已移除。
- **不要用 catch-all 掩盖不确定内容**：如果最后需要兜底，优先输出 NARRATION 旁白并给相对保守的 confidence；完全无法判断的行可以省略兜底，让清洗器保留为 UNKNOWN 低置信度待复核。绝不能让正文静默消失。
- **`drop` 必须谨慎**：只用于确认是元数据/注释/演出的整行；不能丢弃任何可能是台词、旁白或选项的行。
- **说话人归属**：只把样本明确给出的标签映射为角色；`speaker_map` 仅用于明确等价关系（如共同称呼/原文标签）。对“多人/混行”用 `MULTI`，并用 `review.speaker_patterns` 标出可能的多说话人标签（如 `角色A·角色B`、`一同`），不要擅自拆给单一角色。
- **内心独白**：用括号等独立格式表达、但有明确说话人的行可按 `dialogue` 输出，并把 confidence 降到阈值以下或加 `review:true` 以进入复核；不要让它们变成旁白丢失说话人。
- **Ruby**：只有样本确实出现注音格式时写 `ruby_patterns`；正则要包含具名组 `base`、`reading`，并用 `｜` 等原样标记。没有出现就省略或写空数组，不要发明。
- **主角占位符**：只有样本里出现 `[名字]`、`%name%` 等稳定占位符时，才放入 `protagonist_placeholders`；不要猜测替换正文中的普通方括号。
- **编码**：样本若可能 GBK/CP932 等，将 `encoding` 写 `"auto"` 即可；只有明确知道整部作品/某文件编码时才写具体值或 `encoding_overrides`。
- **安全**：只输出声明式 JSON。不要输出脚本、命令、HTML、外部 URL、文件系统路径或额外顶层包装。不要使用灾难性回溯正则（如 `(a+)+`）；用明确字符类与锚点。非贪婪 `.+?` 可以使用。
- **控制规模**：规则一般 3–15 条足够，上限 60；不要为每一条样例行写一条规则。

### 可参考的结构骨架（请按实际样本改写，不要照抄内容）

```json
{
  "format": "mujian.rulepack",
  "format_version": 1,
  "id": "your_work_rulepack",
  "name": "作品名 · 规则说明",
  "description": "",
  "layout": "NAME_THEN_QUOTED",
  "encoding": "auto",
  "for_work": "{{作品名}}",
  "detect": {
    "priority": 100,
    "probe_patterns": ["^【[^】]+】\\s*$", "^「.+」\\s*$"]
  },
  "game": {
    "route_name": "本篇",
    "review": {"low_confidence_below": 0.8}
  },
  "normalization": {"strip_legacy_tokens": true},
  "steps": [
    {"id": "drop_comment", "match": "^#.*$", "action": "drop"},
    {"id": "speaker_header", "match": "^【(?P<name>[^】]+)】\\s*$", "action": "set_speaker", "speaker": "{name}", "confidence": 0.95},
    {"id": "quoted_dialogue", "match": "^「(?P<text>.+)」\\s*$", "action": "emit", "speaker": "inherit", "kind": "dialogue", "confidence": 0.95},
    {"id": "narration", "match": "^(?P<text>.+)$", "action": "emit", "speaker": "NARRATION", "kind": "narration", "confidence": 0.82}
  ]
}
```

### 输出前逐项检查

- `format`、`format_version` 正确，顶层是单个 JSON 对象。
- `id` 和每条规则的 `id` 非空且各自唯一；`steps` 1–60 条。
- 每条规则有 `id`、`match`、`action`；所有正则符合 Python `re` 且含所需具名组。
- 所有 `confidence` 在 0–1；没有拼错的 `kind`/`action`/`layout`/`encoding` 名。
- Ruby、占位符、编码覆盖只在样本有依据时出现；`encoding_overrides` 是 `{相对路径: 编码名}`。
- 模板只引用匹配组；JSON 字符串转义正确，最终可被 `json.loads` 直接解析。
- 没有丢弃可能是正文的行；不确定的行会低置信度进入待复核。
- 严格遵循原文：角色未自报姓名或身份尚未被揭示时，保留原文当时的称呼 / 代称，没有提前套用真名、身份名或后续称呼。
- 最终回答**只包含 JSON 本身**，不含解释或 Markdown 围栏。

## 可复制提示词（到这里结束）

---

## 使用者后续步骤

1. 把模型输出（只保留 `{` 到 `}` 的 JSON）保存为 UTF-8 文件，例如 `my-work.json`。
2. 在基础模板文件夹运行 `powershell -ExecutionPolicy Bypass -File .\make_scc.ps1 .\my-work.json`，生成同名 `.scc` 清洗包（ZIP 单文件）。
3. 在幕间左侧清洗面板点击「添加清洗包」，选择该 `.scc` 文件。若校验或执行失败，根据错误里的 `path` 修改规则 JSON 后重新打包；阅读器不会悄悄退回默认规则。
4. 执行「单清洗」生成 `.sct` 标准文本包，或「清洗并载入」直接入库。在幕间查看/导出报告，特别检查“待复核队列”；若很多正常行落入 UNKNOWN，补规则或调整顺序后重跑。
