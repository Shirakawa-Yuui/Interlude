"""配置驱动的逐行规则引擎。

主程序只认识动作与状态机，不认识某部作品的排布。每条规则都记录命中数，
每一条没有命中的非空原文都会被保留为 UNKNOWN / 低置信度行，而不是被丢弃。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .characters import BUILTIN_CHARACTERS, character_id_for
from .normalization import (
    count_chars,
    count_sentences,
    extract_ruby,
    normalize_text,
)
from .profiles import Profile


@dataclass
class SourceDocument:
    rel_path: str
    text: str
    episode_index: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class _State:
    speaker: Optional[str] = None
    speaker_confidence: float = 0.5
    speaker_rule: Optional[str] = None
    pending_kind: Optional[str] = None
    chapter: Optional[str] = None
    pending_rubies: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class EngineResult:
    lines: List[Dict[str, Any]]
    rule_hits: Dict[str, int]
    rule_errors: List[str]
    stats: Dict[str, Any]
    warnings: List[str] = field(default_factory=list)


def _safe_format(template: Optional[str], match: Optional[re.Match[str]], fallback: str = "") -> str:
    if template is None:
        return fallback
    values: Dict[str, Any] = {}
    if match is not None:
        values.update({k: (v if v is not None else "") for k, v in match.groupdict().items()})
        values["0"] = match.group(0)
        for i, value in enumerate(match.groups(), 1):
            values[str(i)] = value if value is not None else ""
    try:
        return str(template).format_map(values)
    except (KeyError, IndexError, ValueError):
        return str(template)


def _relocate_pending_rubies(text: str, rubies: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cursor = 0
    for r in rubies:
        base = str(r.get("base", ""))
        if not base:
            continue
        idx = text.find(base, cursor)
        if idx < 0:
            idx = text.find(base)
        if idx < 0:
            continue
        out.append({"base": base, "reading": str(r.get("reading", "")), "start": idx, "end": idx + len(base)})
        cursor = idx + len(base)
    return out


def _speaker_id(raw: Optional[str], speaker_map: Dict[str, str]) -> Tuple[str, Optional[str]]:
    """Return (character_id, raw_speaker_to_store)."""
    if raw is None:
        return "NARRATION", None
    raw = raw.strip()
    if not raw:
        return "NARRATION", None
    if raw in BUILTIN_CHARACTERS:
        return raw, None
    mapped = str(speaker_map.get(raw, raw))
    if mapped in BUILTIN_CHARACTERS:
        return mapped, raw
    return character_id_for(mapped), raw


def parse_documents(
    documents: Sequence[SourceDocument],
    profile: Profile,
    game_id: str,
    route_id: str,
    route_name: str,
) -> EngineResult:
    cfg = profile.data
    normalization = cfg.get("normalization") or {}
    game_cfg = cfg.get("game") or {}
    speaker_map: Dict[str, str] = {str(k): str(v) for k, v in (game_cfg.get("speaker_map") or {}).items()}
    builtin_kind: Dict[str, str] = {str(k): str(v) for k, v in (game_cfg.get("builtin_kind") or {}).items()}
    review_cfg = game_cfg.get("review") or {}
    low_confidence_below = float(review_cfg.get("low_confidence_below", 0.75))
    speaker_patterns: List[Tuple[re.Pattern[str], str]] = []
    for item in review_cfg.get("speaker_patterns") or []:
        try:
            speaker_patterns.append((re.compile(str(item["pattern"])), str(item.get("reason", "speaker_pattern"))))
        except (KeyError, re.error):
            continue

    steps: List[Tuple[Dict[str, Any], Optional[re.Pattern[str]]]] = []
    rule_errors: List[str] = []
    for step in profile.steps:
        try:
            rx = re.compile(str(step.get("match", "")))
        except re.error as exc:
            rule_errors.append(f"{step.get('id')}: {exc}")
            rx = None
        steps.append((step, rx))
    rule_hits: Counter[str] = Counter({str(s.get("id")): 0 for s in profile.steps})
    lines: List[Dict[str, Any]] = []
    dropped_nonempty = 0
    blank_lines = 0
    physical_nonempty = 0
    unmatched_nonempty = 0
    files_summary: List[Dict[str, Any]] = []

    for doc_index, doc in enumerate(documents):
        state = _State()
        order_in_file = 0
        scene_id = f"{game_id}:scene:{doc.episode_index + 1:03d}"
        scene_start_line = len(lines)
        allocated_before = len(lines)
        doc_nonempty = 0
        for line_no, raw in enumerate(doc.text.splitlines(), 1):
            stripped = raw.strip()
            if not stripped:
                blank_lines += 1
                continue
            physical_nonempty += 1
            doc_nonempty += 1
            working = stripped
            removed_tags: List[str] = []
            handled = False
            for step, rx in steps:
                if rx is None:
                    continue
                match = rx.search(working)
                if not match:
                    continue
                rid = str(step.get("id"))
                rule_hits[rid] += 1
                action = step.get("action")
                if action == "replace":
                    replacement = str(step.get("replacement", ""))
                    count = int(step.get("count", 0))
                    working = rx.sub(lambda _m, r=replacement: _safe_format(r, _m), working, count=count)
                    # 为可追溯性只记录被替换掉的非空片段；完整 raw 仍在 raw_text。
                    removed_tags.extend(m.group(0) for m in rx.finditer(stripped) if m.group(0))
                    continue
                if action == "extract_ruby":
                    def _ruby(m: re.Match[str]) -> str:
                        groups = m.groupdict()
                        if groups.get("base") is not None:
                            state.pending_rubies.append(
                                {"base": groups.get("base", ""), "reading": groups.get("reading", "")}
                            )
                            return groups.get("base", "")
                        return m.group(0)
                    working = rx.sub(_ruby, working)
                    continue
                if action == "drop":
                    dropped_nonempty += 1
                    handled = True
                    break
                if action == "set_speaker":
                    value = _safe_format(str(step.get("speaker", "{name}")), match).strip()
                    state.speaker = value
                    state.speaker_confidence = float(step.get("confidence", state.speaker_confidence))
                    state.speaker_rule = rid
                    state.pending_kind = step.get("kind", state.pending_kind)
                    if step.get("extract_index") and match.groupdict().get("index"):
                        pass  # index 仅用于报告；gidx 由排序后的行重新计算。
                    handled = True
                    break
                if action == "chapter":
                    state.chapter = _safe_format(
                        str(step.get("chapter") or step.get("name") or "{title}"), match
                    ).strip()
                    handled = True
                    break
                if action == "mark_choice":
                    state.pending_kind = "choice"
                    handled = True
                    break
                if action == "append_text":
                    captured = _safe_format(
                        step.get("text"), match, fallback=(match.groupdict().get("text") or working)
                    )
                    addition, removed = normalize_text(captured, normalization)
                    removed_tags.extend(removed)
                    joiner = str(step.get("joiner", ""))
                    if lines and lines[-1]["scene_id"] == scene_id:
                        target = lines[-1]
                        target["text"] = target["text"] + joiner + addition
                        target["raw_text"] = target["raw_text"] + "\n" + stripped
                        target["source_line_end"] = line_no
                        target["char_count"] = count_chars(target["text"])
                        target["sentence_count"] = count_sentences(target["text"])
                        target["removed_tags"] = sorted(set(target.get("removed_tags", []) + removed_tags))
                        handled = True
                        break
                    # 没有可追加的前一行：按普通 emit 处理，保证不丢原文。
                    action = "emit"
                if action == "emit":
                    if match.groupdict().get("tags"):
                        removed_tags.append(str(match.groupdict()["tags"]).strip())
                    captured = _safe_format(
                        step.get("text"), match, fallback=(match.groupdict().get("text") or working)
                    )
                    norm, removed = normalize_text(captured, normalization)
                    removed_tags.extend(removed)
                    ruby_cfg = normalization.get("ruby_patterns") or []
                    norm, auto_rubies = extract_ruby(norm, ruby_cfg)
                    pending = list(state.pending_rubies)
                    state.pending_rubies.clear()
                    rubies = _relocate_pending_rubies(norm, pending) + auto_rubies
                    speaker_spec = step.get("speaker", "inherit")
                    explicit_builtin: Optional[str] = None
                    if speaker_spec == "inherit":
                        raw_speaker = state.speaker
                    else:
                        resolved = _safe_format(str(speaker_spec), match).strip()
                        if resolved in BUILTIN_CHARACTERS:
                            explicit_builtin = resolved
                            raw_speaker = None
                        elif resolved:
                            raw_speaker = resolved
                        else:
                            raw_speaker = state.speaker
                    if explicit_builtin:
                        speaker_id = explicit_builtin
                        stored_raw = None
                    elif raw_speaker is not None:
                        speaker_id, stored_raw = _speaker_id(raw_speaker, speaker_map)
                    else:
                        # 没有已记录的说话人。成文旁白是可接受的，其它情况落到 UNKNOWN。
                        if step.get("kind") == "narration" or state.pending_kind == "narration":
                            speaker_id, stored_raw = "NARRATION", None
                        else:
                            speaker_id, stored_raw = "UNKNOWN", raw_speaker
                    kind = step.get("kind") or state.pending_kind
                    if not kind:
                        kind = "narration" if speaker_id == "NARRATION" else (
                            "dialogue" if speaker_id not in ("UNKNOWN",) else "narration"
                        )
                    if speaker_id in builtin_kind and step.get("force_kind") is not True:
                        kind = builtin_kind[speaker_id]
                    confidence = float(step.get("confidence", state.speaker_confidence))
                    if speaker_id == "UNKNOWN":
                        confidence = min(confidence, 0.3)
                    reasons: List[str] = []
                    if confidence < low_confidence_below:
                        reasons.append("low_confidence")
                    raw_for_review = stored_raw or raw_speaker or ""
                    for pattern, reason in speaker_patterns:
                        if raw_for_review and pattern.search(raw_for_review):
                            reasons.append(reason)
                    if step.get("review") is True:
                        reasons.append(str(step.get("review_reason") or "rule_flagged"))
                    for extra in step.get("review_reasons") or []:
                        reasons.append(str(extra))
                    if speaker_id == "UNKNOWN":
                        reasons.append("unidentified_speaker")
                    reasons = list(dict.fromkeys(reasons))
                    record: Dict[str, Any] = {
                        "game_id": game_id,
                        "route_id": route_id,
                        "scene_id": scene_id,
                        "order_in_scene": order_in_file,
                        "order_in_file": order_in_file,
                        "gidx": len(lines),
                        "speaker_id": speaker_id,
                        "raw_speaker": stored_raw if stored_raw is not None else (raw_speaker if speaker_id in ("NARRATION",) else raw_speaker),
                        "text": norm,
                        "raw_text": stripped,
                        "ruby": rubies,
                        "char_count": count_chars(norm),
                        "sentence_count": count_sentences(norm),
                        "kind": kind,
                        "confidence": round(confidence, 3),
                        "source_rule": rid,
                        "source_path": doc.rel_path,
                        "episode_index": doc.episode_index,
                        "order_in_scene": order_in_file,
                        "order_in_file": order_in_file,
                        "source_line_start": line_no,
                        "source_line_end": line_no,
                        "needs_review": bool(reasons),
                        "review_reasons": reasons,
                        "removed_tags": sorted(set(removed_tags)),
                        "chapter_title": state.chapter,
                    }
                    lines.append(record)
                    order_in_file += 1
                    state.pending_kind = None
                    handled = True
                    break
            if handled:
                continue
            # 没有任何规则命中：绝不静默丢弃。
            unmatched_nonempty += 1
            norm, removed = normalize_text(working, normalization)
            norm, auto_rubies = extract_ruby(norm, normalization.get("ruby_patterns") or [])
            if state.speaker:
                speaker_id, stored_raw = _speaker_id(state.speaker, speaker_map)
                raw_speaker = stored_raw if stored_raw is not None else state.speaker
            else:
                speaker_id, stored_raw = "UNKNOWN", None
                raw_speaker = None
            reasons = ["unmatched_line", "low_confidence"]
            if speaker_id == "UNKNOWN":
                reasons.append("unidentified_speaker")
            lines.append(
                {
                    "game_id": game_id,
                    "route_id": route_id,
                    "scene_id": scene_id,
                    "order_in_scene": order_in_file,
                    "order_in_file": order_in_file,
                    "gidx": len(lines),
                    "speaker_id": speaker_id,
                    "raw_speaker": raw_speaker,
                    "text": norm,
                    "raw_text": stripped,
                    "ruby": auto_rubies,
                    "char_count": count_chars(norm),
                    "sentence_count": count_sentences(norm),
                    "kind": state.pending_kind or "narration",
                    "confidence": 0.2,
                    "source_rule": "__unmatched__",
                    "source_path": doc.rel_path,
                    "episode_index": doc.episode_index,
                    "source_line_start": line_no,
                    "source_line_end": line_no,
                    "needs_review": True,
                    "review_reasons": reasons,
                    "removed_tags": sorted(set(removed + removed_tags)),
                    "chapter_title": state.chapter,
                }
            )
            order_in_file += 1
            state.pending_kind = None
        files_summary.append(
            {
                "source_path": doc.rel_path,
                "scene_id": scene_id,
                "episode_index": doc.episode_index,
                "nonempty_lines": doc_nonempty,
                "emitted_lines": len(lines) - allocated_before,
                "first_gidx": lines[allocated_before]["gidx"] if len(lines) > allocated_before else None,
            }
        )

    by_rule = Counter(line["source_rule"] for line in lines)
    stats = {
        "physical_nonempty_lines": physical_nonempty,
        "blank_lines": blank_lines,
        "lines": len(lines),
        "dropped_nonempty": dropped_nonempty,
        "unmatched_nonempty": unmatched_nonempty,
        "needs_review": sum(1 for line in lines if line["needs_review"]),
        "rule_emits": dict(by_rule),
    }
    return EngineResult(
        lines=lines,
        rule_hits=dict(rule_hits),
        rule_errors=rule_errors,
        stats=stats,
        warnings=rule_errors,
    )
