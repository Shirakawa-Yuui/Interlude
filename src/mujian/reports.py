"""生成单文件、可离线打开的 HTML 清洗质量报告。"""

from __future__ import annotations

from collections import Counter
from html import escape
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List


_REASON_LABELS = {
    "low_confidence": "置信度低于阈值",
    "possible_multi_speaker": "说话人含连接符，可能多人混合",
    "unidentified_speaker": "说话人身份未明",
    "unmatched_line": "未命中任何规则，已保底保留",
    "rule_flagged": "规则显式标记",
}


def _bar(ratio: float, color: str = "#2f6f65") -> str:
    width = max(0.0, min(1.0, ratio)) * 100
    return f'<div class="bar"><i style="width:{width:.1f}%;background:{color}"></i></div>'


def render_report(manifest: Dict[str, Any], lines: Iterable[Dict[str, Any]]) -> str:
    lines = list(lines)
    game = manifest.get("game", {})
    quality = manifest.get("quality", {})
    layout = manifest.get("layout", {})
    rebind = manifest.get("rebind", {})
    encodings = manifest.get("encodings", [])
    files = manifest.get("files", [])
    rules = quality.get("rule_hits", {})
    speaker_counts = quality.get("speaker_counts", [])
    title = str(game.get("display_name", "未命名作品"))
    profile_id = manifest.get("profile", {}).get("id", "")
    total = max(1, int(manifest.get("counts", {}).get("lines", len(lines))))
    max_rule = max([int(v) for v in rules.values()] + [1])
    max_speaker = max([int(x.get("line_count", 0)) for x in speaker_counts] + [1])
    coverage = float(quality.get("accounted_nonempty_ratio", 1.0))
    avg_conf = float(quality.get("average_confidence", 0.0))
    review_lines = [x for x in lines if x.get("needs_review")]

    rule_rows = []
    for rid, n in sorted(rules.items(), key=lambda x: (-int(x[1]), str(x[0]))):
        if int(n) <= 0:
            continue
        rule_rows.append(
            f"<tr><td><code>{escape(str(rid))}</code></td><td class='num'>{int(n):,}</td>"
            f"<td class='wide'>{_bar(int(n) / max_rule)}</td></tr>"
        )
    speaker_rows = []
    for item in speaker_counts:
        ratio = int(item.get("line_count", 0)) / max_speaker
        color = escape(str(item.get("color", "#2f6f65")))
        speaker_rows.append(
            f"<tr><td><span class='dot' style='background:{color}'></span>{escape(str(item.get('name', '')))}"
            f"{' <span class=tag>特殊桶</span>' if item.get('is_special') else ''}</td>"
            f"<td class='num'>{int(item.get('line_count', 0)):,}</td>"
            f"<td class='num'>{int(item.get('char_count', 0)):,}</td>"
            f"<td class='wide'>{_bar(ratio, color)}</td></tr>"
        )
    encoding_rows = []
    for enc in encodings:
        ambiguous = "是" if enc.get("ambiguous") else "否"
        cand = enc.get("candidates") or []
        alt = " / ".join(
            f"{escape(str(c.get('encoding')))} {float(c.get('score', 0)):.2f}"
            for c in cand[1:3]
            if isinstance(c, dict)
        ) or "—"
        enc_class = "warn" if enc.get("ambiguous") else "ok"
        encoding_rows.append(
            "<tr>"
            f"<td><code>{escape(str(enc.get('file', '')))}</code></td>"
            f"<td><span class='pill {enc_class}'>{escape(str(enc.get('encoding', '')))}</span></td>"
            f"<td class='num'>{float(enc.get('confidence', 0)):.3f}</td>"
            f"<td>{escape(str(enc.get('language', '')))}</td><td>{ambiguous}</td><td>{alt}</td></tr>"
        )
    file_rows = []
    for f in files:
        file_rows.append(
            f"<tr><td><code>{escape(str(f.get('path', '')))}</code></td>"
            f"<td class='num'>{int(f.get('nonempty_lines', 0)):,}</td>"
            f"<td class='num'>{int(f.get('lines', 0)):,}</td>"
            f"<td class='num'>{int(f.get('review_lines', 0)):,}</td></tr>"
        )
    feature_bars = []
    for name, val in sorted((layout.get("features") or {}).items(), key=lambda x: -float(x[1])):
        if float(val) <= 0:
            continue
        feature_bars.append(
            f"<div class='feature'><span>{escape(str(name))}</span>{_bar(float(val), '#bd8a3a')}"
            f"<b>{float(val) * 100:.1f}%</b></div>"
        )
    sample_rows = []
    for s in (layout.get("samples") or [])[:10]:
        sample_rows.append(
            f"<tr><td><code>{escape(str(s.get('file', '')))}:{int(s.get('line', 0) or 0)}</code></td>"
            f"<td>{escape(str(s.get('kind', 'sample')))}</td><td><code>{escape(str(s.get('text', '')))}</code></td></tr>"
        )
    review_rows = []
    for line in review_lines[:300]:
        reasons = "、".join(_REASON_LABELS.get(r, r) for r in line.get("review_reasons", []))
        review_rows.append(
            f"<tr><td><code>{escape(str(line.get('source_path', '')))}:{int(line.get('order_in_file', 0)) + 1}</code></td>"
            f"<td>{escape(str(line.get('raw_speaker') or '—'))}</td>"
            f"<td class='num'>{float(line.get('confidence', 0)):.2f}</td>"
            f"<td>{escape(reasons)}</td><td>{escape(str(line.get('text', ''))[:100])}</td></tr>"
        )
    if not review_rows:
        review_rows.append("<tr><td colspan='5' class='empty'>没有待复核行。</td></tr>")
    stage_labels = [
        ("matched_uid", "UID 完全匹配"),
        ("matched_order", "路径 + 序号（相似度护栏）"),
        ("matched_nearby", "路径 + 序号附近相似度"),
        ("matched_text", "文本哈希"),
        ("new", "新分配 UID"),
    ]
    rebind_rows = []
    for key, label in stage_labels:
        rebind_rows.append(
            f"<tr><td>{label}</td><td class='num'>{int((rebind.get('stages') or {}).get(key, 0)):,}</td></tr>"
        )
    warning_html = ""
    warnings = list(manifest.get("warnings", []))
    if warnings:
        warning_html = "<div class='notice'><b>需要留意</b><ul>" + "".join(
            f"<li>{escape(str(w))}</li>" for w in warnings
        ) + "</ul></div>"
    generated_at = escape(str(manifest.get("generated_at", "")))
    accounted = int(quality.get("accounted_nonempty_lines", manifest.get("counts", {}).get("physical_nonempty_lines", 0)))
    emitted = int(manifest.get("counts", {}).get("lines", len(lines)))
    dropped = int(quality.get("explicit_dropped_nonempty", 0))
    unknown_ratio = float(quality.get("unknown_ratio", 0.0))

    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>清洗质量报告 · {escape(title)}</title>
<style>
:root{{--paper:#f4f0e6;--surface:#fbf9f4;--ink:#202b28;--muted:#6f7a74;--line:#e0dbcf;--accent:#b95338;--pine:#2f6f65;--gold:#b58a3e}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--paper);color:var(--ink);font:14px/1.65 "Microsoft YaHei UI","PingFang SC",sans-serif}}
.wrap{{max-width:1180px;margin:0 auto;padding:42px 36px 70px}}
.eyebrow{{font-size:11px;letter-spacing:.2em;color:var(--accent);font-weight:700;text-transform:uppercase}}
h1,h2{{font-family:"Noto Serif SC","Source Han Serif SC","SimSun",serif;font-weight:700;letter-spacing:.01em}}
h1{{font-size:36px;margin:8px 0 6px}} h2{{font-size:21px;margin:0 0 18px}} p{{margin:0}}
.sub{{color:var(--muted)}} .head{{display:flex;justify-content:space-between;gap:30px;align-items:flex-end;border-bottom:1px solid var(--line);padding-bottom:26px;margin-bottom:26px}}
.brand{{display:flex;align-items:center;gap:10px;font-family:"Noto Serif SC","SimSun",serif;font-size:17px;font-weight:700;white-space:nowrap}}
.brandmark{{width:28px;height:28px;border-radius:8px;background:var(--ink);color:#f5efe1;display:grid;place-items:center;font-size:15px}}
.chips{{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}} .chip,.pill,.tag{{display:inline-block;border-radius:999px;padding:3px 10px;font-size:12px}}
.chip{{background:#e8e2d5;color:#4a554f}} .pill.ok{{background:#dfeee7;color:#1f5e53}} .pill.warn{{background:#f6e3d5;color:#8e3e28}}
.tag{{background:#eee5d5;color:#78623e;padding:1px 7px;font-size:10px}}
.cards{{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin:22px 0 32px}}
.card{{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:18px 18px 16px;min-height:122px;display:flex;flex-direction:column;justify-content:space-between}}
.card .v{{font-family:"Noto Serif SC","SimSun",serif;font-size:31px;line-height:1.1;font-weight:700}} .card .l{{color:var(--muted);font-size:12px}}
.card .hint{{font-size:11px;color:var(--muted)}} .card.em .v{{color:var(--accent)}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:20px}} .panel{{background:var(--surface);border:1px solid var(--line);border-radius:18px;padding:24px;margin-bottom:20px;overflow:hidden}}
table{{width:100%;border-collapse:collapse}} td,th{{text-align:left;padding:9px 8px;border-bottom:1px solid #ece7db;vertical-align:middle}} th{{font-size:11px;color:var(--muted);font-weight:600;letter-spacing:.05em}} tr:last-child td{{border-bottom:0}} .num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}} .wide{{width:40%}} code{{font-family:"Cascadia Code",Consolas,"Microsoft YaHei UI",monospace;font-size:12px;overflow-wrap:anywhere}}
.bar{{height:7px;border-radius:99px;background:#e9e4d8;overflow:hidden;min-width:70px}} .bar i{{display:block;height:100%;border-radius:99px}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px}}
.feature{{display:grid;grid-template-columns:120px 1fr 46px;gap:10px;align-items:center;margin:9px 0;font-size:12px}} .feature b{{text-align:right;color:var(--muted);font-weight:500}}
.notice{{background:#fbf0df;border:1px solid #ead6b5;color:#765426;border-radius:14px;padding:14px 18px;margin-bottom:20px}} .notice ul{{margin:5px 0 0 18px}}
.empty{{color:var(--muted);text-align:center;padding:25px}} .foot{{color:var(--muted);font-size:12px;margin-top:28px;display:flex;justify-content:space-between;gap:20px;border-top:1px solid var(--line);padding-top:18px}}
.full{{grid-column:1/-1}} .scroll{{overflow-x:auto}}
@media(max-width:900px){{.cards{{grid-template-columns:repeat(2,1fr)}} .grid{{grid-template-columns:1fr}} .head{{display:block}} .brand{{margin-bottom:20px}}}}
@media print{{body{{background:#fff}} .panel,.card{{break-inside:avoid}}}}
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div>
      <div class="eyebrow">MUJIAN · CLEANING REPORT</div>
      <h1>{escape(title)}</h1>
      <p class="sub">清洗质量报告 · Profile <code>{escape(profile_id)}</code> · {generated_at}</p>
      <div class="chips"><span class="chip">物理非空行 {int(manifest.get('counts', {}).get('physical_nonempty_lines', 0)):,}</span>
      <span class="chip">标准化行 {emitted:,}</span><span class="chip">待复核 {len(review_lines):,}</span>
      <span class="chip">布局 {escape(str(layout.get('layout', 'UNKNOWN')))} · {float(layout.get('confidence', 0)) * 100:.1f}%</span></div>
    </div>
    <div class="brand"><span class="brandmark">间</span><span>幕间<span style="font-weight:400;font-size:12px;color:var(--muted);margin-left:8px">文本工作台</span></span></div>
  </div>
  {warning_html}
  <div class="cards">
    <div class="card"><span class="l">原文账本 · 非空行</span><span class="v">{int(manifest.get('counts', {}).get('physical_nonempty_lines', 0)):,}</span><span class="hint">账本覆盖 {coverage * 100:.1f}% · 显式丢弃 {dropped:,}</span></div>
    <div class="card"><span class="l">标准化台词 / 旁白行</span><span class="v">{emitted:,}</span><span class="hint">{accounted:,} 行原文已入账</span></div>
    <div class="card em"><span class="l">待复核</span><span class="v">{len(review_lines):,}</span><span class="hint">全部保留，不静默丢弃</span></div>
    <div class="card"><span class="l">平均归属置信度</span><span class="v">{avg_conf * 100:.1f}%</span><span class="hint">UNKNOWN 占比 {unknown_ratio * 100:.2f}%</span></div>
    <div class="card"><span class="l">说话人覆盖</span><span class="v">{float(quality.get('speaker_coverage', 0)) * 100:.1f}%</span><span class="hint">含旁白与内置桶</span></div>
  </div>

  <div class="grid">
    <section class="panel">
      <h2>布局识别</h2>
      <p style="margin-bottom:16px"><strong style="font-family:Consolas,monospace;font-size:16px">{escape(str(layout.get('layout')))}</strong>
      <span class="pill ok" style="margin-left:8px">置信度 {float(layout.get('confidence', 0)) * 100:.1f}%</span></p>
      {''.join(feature_bars) or '<p class="sub">无特征命中。</p>'}
      <p class="sub" style="font-size:12px;margin-top:16px">抽样 {int(layout.get('sampled_lines', 0))} 条非空行；Profile 选择：<code>{escape(str(layout.get('profile_id') or '—'))}</code></p>
    </section>
    <section class="panel">
      <h2>规则命中榜</h2>
      <div class="scroll"><table><tbody>{''.join(rule_rows) or "<tr><td class='empty'>没有命中记录。</td></tr>"}</tbody></table></div>
    </section>
  </div>

  <section class="panel">
    <h2>编码分辨</h2>
    <div class="scroll"><table><thead><tr><th>文件</th><th>判定</th><th class="num">置信度</th><th>语言</th><th>歧义</th><th>候选对照</th></tr></thead>
    <tbody>{''.join(encoding_rows)}</tbody></table></div>
  </section>

  <section class="panel">
    <h2>文件账本</h2>
    <div class="scroll"><table><thead><tr><th>源文件</th><th class="num">非空物理行</th><th class="num">标准化行</th><th class="num">待复核</th></tr></thead>
    <tbody>{''.join(file_rows) or "<tr><td colspan='4' class='empty'>无文件。</td></tr>"}</tbody></table></div>
  </section>

  <div class="grid">
    <section class="panel">
      <h2>说话人分布</h2>
      <div class="scroll"><table><thead><tr><th>角色</th><th class="num">行数</th><th class="num">字数</th><th>占比</th></tr></thead>
      <tbody>{''.join(speaker_rows)}</tbody></table></div>
    </section>
    <section class="panel">
      <h2>锚点恢复（rebind）</h2>
      <table><tbody>{''.join(rebind_rows)}</tbody></table>
      <p class="sub" style="font-size:12px;margin-top:12px">旧映射 {int(rebind.get('old_total', 0)):,} 条 · 待确认旧锚点 {int(rebind.get('old_missing', 0)):,} 条。收藏与自定义场景使用独立持久 UID，重跑不会删除。</p>
    </section>
  </div>

  <section class="panel">
    <h2>低置信度 / 待复核队列</h2>
    <div class="scroll"><table><thead><tr><th>位置</th><th>原始说话人</th><th class="num">置信度</th><th>原因</th><th>清洗后文本</th></tr></thead>
    <tbody>{''.join(review_rows)}</tbody></table></div>
    {f"<p class='sub' style='font-size:12px;margin-top:12px'>仅展示前 300 条，共 {len(review_lines)} 条。</p>" if len(review_lines) > 300 else ""}
  </section>

  <section class="panel">
    <h2>布局命中样本</h2>
    <div class="scroll"><table><thead><tr><th>位置</th><th>类型</th><th>原文</th></tr></thead><tbody>{''.join(sample_rows)}</tbody></table></div>
  </section>

  <div class="foot">
    <span>口径：char_count = 去空白后的字符数（含标点）；sentence_count 以 。！？!? 切句；未命中的非空行一律保留为 UNKNOWN 并进入复核队列。</span>
    <span>mujian textpack v1</span>
  </div>
</div>
</body>
</html>
"""
    return html


def write_report(out_dir: Path | str, manifest: Dict[str, Any], lines: Iterable[Dict[str, Any]]) -> Path:
    p = Path(out_dir) / "report.html"
    p.write_text(render_report(manifest, lines), encoding="utf-8", newline="\n")
    return p
