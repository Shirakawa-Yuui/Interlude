"""版本化规则包（mujian.rulepack/1）的加载、约束校验与定位报错。

LLM 在外部按 docs/rulepack-spec.md 与本文件的校验规则产出 JSON 规则包；
清洗器只加载并执行通过校验的规则包。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from .profiles import Profile, validate_profile


RULEPACK_FORMAT = "mujian.rulepack"
RULEPACK_VERSION = 1
ACTIONS = {"set_speaker", "emit", "append_text", "drop", "mark_choice", "chapter", "extract_ruby", "replace"}
LAYOUTS = {"NAME_THEN_QUOTED", "INLINE_PREFIX", "TAGGED", "STRUCTURED", "PLAIN_NARRATION", "MIXED", "UNKNOWN"}
KINDS = {"dialogue", "narration", "choice", "system"}


@dataclass
class RuleIssue:
    path: str
    message: str
    expected: str = ""
    actual: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "message": self.message, "expected": self.expected, "actual": self.actual}


class RulepackError(ValueError):
    def __init__(self, message: str, issues: Optional[List[RuleIssue]] = None):
        super().__init__(message)
        self.issues = issues or []

    def to_dict(self) -> Dict[str, Any]:
        return {"message": str(self), "issues": [i.to_dict() for i in self.issues]}


def _fmt_path(base: str, key: str) -> str:
    return f"{base}.{key}" if base else key


def validate_rulepack_data(data: Any) -> List[RuleIssue]:
    issues: List[RuleIssue] = []

    def add(path: str, message: str, expected: str = "", actual: Any = None) -> None:
        issues.append(RuleIssue(path, message, expected, actual))

    if not isinstance(data, dict):
        return [RuleIssue("$", "规则包顶层必须是 JSON 对象", "object", type(data).__name__)]
    allowed_top = {"format", "format_version", "id", "name", "description", "layout", "encoding",
                   "encoding_overrides", "for_work", "detect", "game", "normalization", "steps"}
    for key in data:
        if key not in allowed_top:
            add(str(key), f"规则包不允许未知字段 {key}", " / ".join(sorted(allowed_top)), key)
    if data.get("format") != RULEPACK_FORMAT:
        add("format", "format 必须为 mujian.rulepack", RULEPACK_FORMAT, data.get("format"))
    if data.get("format_version") != RULEPACK_VERSION:
        add("format_version", "不支持的规则包版本", str(RULEPACK_VERSION), data.get("format_version"))
    for key in ("id", "name", "layout", "steps"):
        if key not in data:
            add(key, f"缺少必填字段 {key}", "", None)
    if not isinstance(data.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{2,80}", str(data.get("id", ""))):
        add("id", "id 应为 2–80 位字母、数字、下划线、点或连字符", "", data.get("id"))
    if not isinstance(data.get("name"), str) or not str(data.get("name", "")).strip():
        add("name", "name 必须是非空字符串", "", data.get("name"))
    if data.get("layout") not in LAYOUTS:
        add("layout", "layout 不在允许的布局枚举中", " / ".join(sorted(LAYOUTS)), data.get("layout"))
    if data.get("encoding") not in (None, "auto", "utf-8", "utf-8-sig", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be", "gb18030", "cp932", "euc_jp"):
        add("encoding", "encoding 须为 auto 或受支持的编码名", "auto / utf-8 / gb18030 / cp932 / euc_jp ...", data.get("encoding"))
    overrides = data.get("encoding_overrides")
    if overrides is not None and (not isinstance(overrides, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in overrides.items())):
        add("encoding_overrides", "encoding_overrides 必须是 {相对路径: 编码名} 的字符串映射", "object<string,string>", type(overrides).__name__)
    detect = data.get("detect")
    if detect is not None:
        if not isinstance(detect, dict):
            add("detect", "detect 必须是对象", "object", type(detect).__name__)
        else:
            for i, pat in enumerate(detect.get("probe_patterns") or []):
                try:
                    re.compile(str(pat))
                except re.error as exc:
                    add(f"detect.probe_patterns[{i}]", f"正则无效：{exc}", "valid regex", pat)
            for k in ("priority", "min_probe_ratio"):
                if k in detect and not isinstance(detect[k], (int, float)):
                    add(f"detect.{k}", "必须是数字", "number", detect[k])
    game = data.get("game")
    if game is not None and not isinstance(game, dict):
        add("game", "game 必须是对象", "object", type(game).__name__)
    elif isinstance(game, dict):
        sm = game.get("speaker_map")
        if sm is not None and (not isinstance(sm, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in sm.items())):
            add("game.speaker_map", "speaker_map 必须是 {原标签: 角色名或内置ID} 的字符串映射", "object<string,string>", sm)
        review = game.get("review")
        if review is not None:
            if not isinstance(review, dict):
                add("game.review", "review 必须是对象", "object", type(review).__name__)
            else:
                low = review.get("low_confidence_below")
                if low is not None and (not isinstance(low, (int, float)) or not 0 <= float(low) <= 1):
                    add("game.review.low_confidence_below", "置信阈值必须在 0–1 之间", "number in [0,1]", low)
                for i, item in enumerate(review.get("speaker_patterns") or []):
                    if not isinstance(item, dict) or "pattern" not in item:
                        add(f"game.review.speaker_patterns[{i}]", "每项必须含 pattern / reason", "{pattern,reason}", item)
                        continue
                    try:
                        re.compile(str(item["pattern"]))
                    except re.error as exc:
                        add(f"game.review.speaker_patterns[{i}].pattern", f"正则无效：{exc}", "valid regex", item.get("pattern"))
    norm = data.get("normalization")
    if norm is not None:
        if not isinstance(norm, dict):
            add("normalization", "normalization 必须是对象", "object", type(norm).__name__)
        else:
            for key in ("strip_patterns",):
                for i, pat in enumerate(norm.get(key) or []):
                    try:
                        re.compile(str(pat))
                    except re.error as exc:
                        add(f"normalization.{key}[{i}]", f"正则无效：{exc}", "valid regex", pat)
            for i, item in enumerate(norm.get("ruby_patterns") or []):
                pat = item.get("pattern") if isinstance(item, dict) else item
                try:
                    rx = re.compile(str(pat))
                except re.error as exc:
                    add(f"normalization.ruby_patterns[{i}]", f"正则无效：{exc}", "valid regex", pat)
                    continue
                if "base" not in rx.groupindex or "reading" not in rx.groupindex:
                    add(f"normalization.ruby_patterns[{i}]", "ruby 正则必须含具名捕获组 base 与 reading", "(?P<base>...)《(?P<reading>...)》", pat)
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        add("steps", "steps 必须是非空数组", "array", type(steps).__name__)
    else:
        if len(steps) > 60:
            add("steps", "规则步骤不得超过 60 条", "<=60", len(steps))
        seen = set()
        for i, step in enumerate(steps):
            base = f"steps[{i}]"
            if not isinstance(step, dict):
                add(base, "每条规则必须是对象", "object", type(step).__name__)
                continue
            allowed_step = {"id", "match", "action", "speaker", "confidence", "kind", "text", "joiner",
                            "chapter", "name", "replacement", "count", "review", "review_reason",
                            "review_reasons", "force_kind", "extract_index"}
            for extra_key in step:
                if extra_key not in allowed_step:
                    add(f"{base}.{extra_key}", f"规则步骤不允许未知字段 {extra_key}", " / ".join(sorted(allowed_step)), extra_key)
            rid = step.get("id")
            if not isinstance(rid, str) or not rid:
                add(base + ".id", "规则 id 必须是非空字符串", "string", rid)
            elif rid in seen:
                add(base + ".id", f"规则 id 重复：{rid}", "unique", rid)
            else:
                seen.add(rid)
            if not isinstance(step.get("match"), str) or not step.get("match"):
                add(base + ".match", "match 必须是非空正则字符串", "string", step.get("match"))
            else:
                try:
                    re.compile(step["match"])
                except re.error as exc:
                    add(base + ".match", f"正则无效：{exc}", "valid regex", step.get("match"))
            action = step.get("action")
            if action not in ACTIONS:
                add(base + ".action", "action 不在允许的动作表中", " / ".join(sorted(ACTIONS)), action)
            if "confidence" in step and (not isinstance(step["confidence"], (int, float)) or not 0 <= float(step["confidence"]) <= 1):
                add(base + ".confidence", "confidence 必须在 0–1 之间", "number in [0,1]", step.get("confidence"))
            if action == "set_speaker" and not isinstance(step.get("speaker"), str):
                add(base + ".speaker", "set_speaker 必须提供 speaker 字符串（可使用 {name} 等捕获组）", "string", step.get("speaker"))
            if "kind" in step and step.get("kind") not in KINDS:
                add(base + ".kind", "kind 不在允许的枚举中", " / ".join(sorted(KINDS)), step.get("kind"))
            if "text" in step and not isinstance(step["text"], str):
                add(base + ".text", "text 模板必须是字符串", "string", step.get("text"))
            if "review_reasons" in step and not (isinstance(step["review_reasons"], list) and all(isinstance(x, str) for x in step["review_reasons"])):
                add(base + ".review_reasons", "review_reasons 必须是字符串数组", "string[]", step.get("review_reasons"))
    return issues


def load_rulepack(path: Path | str) -> Profile:
    p = Path(path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise RulepackError(f"规则包不存在：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RulepackError(f"规则包 JSON 解析失败：{p.name} 第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}") from exc
    except UnicodeDecodeError as exc:
        raise RulepackError(f"规则包不是有效的 UTF-8：{exc}") from exc
    issues = validate_rulepack_data(data)
    if issues:
        first = issues[0]
        raise RulepackError(f"规则包校验失败：{p.name} 的 {first.path}：{first.message}（共 {len(issues)} 个问题）", issues)
    # 复用规则引擎现有的 Profile 形状（data 即 JSON 规则包本身）。
    try:
        validate_profile(data, str(p))
    except Exception as exc:
        raise RulepackError(f"规则包校验失败：{exc}") from exc
    return Profile(id=str(data["id"]), name=str(data["name"]), layout=str(data["layout"]), data=data, source_path=p)


def rulepack_example_data(base: Dict[str, Any], *, for_work: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "format": RULEPACK_FORMAT,
        "format_version": RULEPACK_VERSION,
        "id": base.get("id"),
        "name": base.get("name"),
        "description": base.get("description", ""),
        "layout": base.get("layout"),
        "encoding": base.get("encoding", "auto"),
    }
    if for_work:
        out["for_work"] = for_work
    for key in ("encoding_overrides", "detect", "game", "normalization", "steps"):
        if key in base:
            out[key] = base[key]
    return out
