"""布局识别：抽样前 200 条非空行，给出特征、置信度与命中样本。"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .profiles import Profile, discover_profiles


@dataclass
class LayoutDetection:
    layout: str
    confidence: float
    profile_id: Optional[str]
    features: Dict[str, float]
    sampled_lines: int
    hits: Dict[str, int]
    samples: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_RE_INDEX = re.compile(r"^\[\d+\]\s*(?:【[^】]+】)?\s*$")
_RE_INDEX_SPEAKER = re.compile(r"^\[(?P<index>\d+)\]\s*【(?P<name>[^】]+)】\s*$")
_RE_SPEAKER = re.compile(r"^【(?P<name>[^】]+)】\s*$")
_RE_QUOTE = re.compile(r"^「.+」\s*(?:<[^>]+>)*$")
_RE_PAREN = re.compile(r"^（.+）\s*$")
_RE_INLINE = re.compile(r"^(?P<name>[^「」【】:：\[\]<>]{1,14})\s*[「:：]\s*\S")
_RE_TAGGED = re.compile(r"^(?:<(?P<a>[^<>]+)>|\[(?P<b>[^\[\]]+)\])\s*[「:：]?\s*\S")


def _read_samples(texts: Sequence[str], limit: int = 200) -> List[Tuple[int, int, str]]:
    """Return (file_index, line_no, text) for non-empty lines, max `limit`."""
    out: List[Tuple[int, int, str]] = []
    for fi, text in enumerate(texts):
        for li, raw in enumerate(text.splitlines(), 1):
            s = raw.strip()
            if not s:
                continue
            out.append((fi, li, s))
            if len(out) >= limit:
                return out
    return out


def detect_layout(
    texts: Sequence[str],
    file_names: Optional[Sequence[str]] = None,
    profiles: Optional[Sequence[Profile]] = None,
    extra_dir: Optional[Path | str] = None,
) -> LayoutDetection:
    names = list(file_names or [f"file{i}" for i in range(len(texts))])
    sample = _read_samples(texts, 200)
    n = max(1, len(sample))
    hits: Counter[str] = Counter()
    content_samples: List[Tuple[int, int, str]] = []
    for fi, li, s in sample:
        if s.startswith("#"):
            hits["comment"] += 1
            continue
        content_samples.append((fi, li, s))
        if _RE_INDEX_SPEAKER.match(s):
            hits["index_with_speaker"] += 1
            hits["speaker_header"] += 1
        elif re.match(r"^\[\d+\]\s*$", s):
            hits["index_only"] += 1
            hits["speaker_header"] += 1
        elif _RE_SPEAKER.match(s):
            hits["speaker_line"] += 1
            hits["speaker_header"] += 1
        elif _RE_QUOTE.match(s):
            hits["quoted"] += 1
        elif _RE_PAREN.match(s):
            hits["parenthetical"] += 1
        elif _RE_INLINE.match(s) and not _RE_TAGGED.match(s):
            hits["inline_prefix"] += 1
        elif _RE_TAGGED.match(s) and not _RE_INDEX.match(s):
            hits["tagged"] += 1
        elif any(x in s for x in ("「", "」", "『", "』")):
            hits["quoted_other"] += 1
        else:
            hits["plain"] += 1

    # speaker_header 是派生的汇总计数，不能与 index_* / speaker_line 相加。
    non_comment = max(1, len(content_samples))
    features = {
        "index_header": round((hits["index_with_speaker"] + hits["index_only"]) / non_comment, 4),
        "speaker_header": round(hits["speaker_header"] / non_comment, 4),
        "quoted": round(hits["quoted"] / non_comment, 4),
        "parenthetical": round(hits["parenthetical"] / non_comment, 4),
        "inline_prefix": round(hits["inline_prefix"] / non_comment, 4),
        "tagged": round(hits["tagged"] / non_comment, 4),
        "plain": round(hits["plain"] / non_comment, 4),
    }
    structured_ext = any(Path(name).suffix.lower() in {".json", ".jsonl", ".csv", ".tsv"} for name in names)

    # 先看应用层的 probe：哪个 Profile 能解释最多真实排布。
    probe_scores: Dict[str, float] = {}
    if not structured_ext and content_samples:
        for profile in profiles or discover_profiles(extra_dir):
            detect = profile.data.get("detect") or {}
            patterns = detect.get("probe_patterns") or []
            compiled = []
            for pattern in patterns:
                try:
                    compiled.append(re.compile(pattern))
                except re.error:
                    continue
            if not compiled:
                continue
            matched = sum(1 for _, _, s in content_samples if any(p.search(s) for p in compiled))
            ratio = matched / len(content_samples)
            probe_scores[profile.id] = round(ratio, 4)

    if structured_ext:
        layout = "STRUCTURED"
        confidence = 0.99
        profile_id = next((p.id for p in discover_profiles(extra_dir) if p.layout == "STRUCTURED"), None)
        samples = [
            {"file": names[fi], "line": li, "text": s[:120]}
            for fi, li, s in content_samples[:5]
        ]
        return LayoutDetection(
            layout=layout,
            confidence=confidence,
            profile_id=profile_id,
            features=features,
            sampled_lines=len(sample),
            hits=dict(hits),
            samples=samples,
            warnings=[] if profile_id else ["识别为结构化文件，但尚无对应 Profile；请配置解析器。"],
        )

    layout_candidates: List[Tuple[str, float]] = []
    if features["index_header"] >= 0.22 and features["quoted"] >= 0.20:
        layout_candidates.append(("NAME_THEN_QUOTED", min(0.99, 0.72 + features["quoted"] * 0.25)))
    elif features["speaker_header"] >= 0.15 and features["quoted"] >= 0.15:
        layout_candidates.append(("NAME_THEN_QUOTED", min(0.97, 0.65 + features["quoted"] * 0.3)))
    elif features["inline_prefix"] >= 0.18:
        layout_candidates.append(("INLINE_PREFIX", min(0.95, 0.68 + features["inline_prefix"] * 0.25)))
    elif features["tagged"] >= 0.18:
        layout_candidates.append(("TAGGED", min(0.94, 0.65 + features["tagged"] * 0.25)))
    if features["quoted"] >= 0.35 and features["speaker_header"] < 0.06 and features["inline_prefix"] < 0.08:
        layout_candidates.append(("MIXED", 0.58))
    if features["plain"] >= 0.82 and features["quoted"] < 0.12:
        layout_candidates.append(("PLAIN_NARRATION", min(0.96, 0.7 + features["plain"] * 0.22)))
    if not layout_candidates:
        layout_candidates.append(("UNKNOWN", 0.3))
    layout_candidates.sort(key=lambda x: x[1], reverse=True)
    layout, confidence = layout_candidates[0]

    best_profile: Optional[Profile] = None
    best_probe = 0.0
    for profile in profiles or discover_profiles(extra_dir):
        if profile.layout != layout:
            continue
        pscore = probe_scores.get(profile.id, 0.0)
        priority = float((profile.data.get("detect") or {}).get("priority", 0))
        key = pscore + priority / 1_000_000
        if pscore >= 0.55 and key > best_probe:
            best_probe = key
            best_profile = profile
    warnings: List[str] = []
    if layout == "UNKNOWN":
        warnings.append("未能可靠匹配任何布局；请提供 Profile，清洗不会强行套用规则。")
    if best_profile is None:
        warnings.append("布局已识别，但尚无合适的内置 Profile；请通过 --profile 指定 YAML。")
        confidence = min(confidence, 0.55)

    interesting = []
    seen = set()
    for fi, li, s in content_samples:
        tag = next(
            (
                t
                for t, rx in (
                    ("speaker", _RE_INDEX_SPEAKER),
                    ("narration", re.compile(r"^\[\d+\]\s*$")),
                    ("quoted", _RE_QUOTE),
                    ("parenthetical", _RE_PAREN),
                )
                if rx.match(s)
            ),
            None,
        )
        if tag and tag not in seen:
            seen.add(tag)
            interesting.append({"kind": tag, "file": names[fi], "line": li, "text": s[:120]})
        if len(interesting) >= 7:
            break
    return LayoutDetection(
        layout=layout,
        confidence=round(confidence, 3),
        profile_id=best_profile.id if best_profile else None,
        features=features,
        sampled_lines=len(sample),
        hits=dict(hits),
        samples=interesting or [{"file": names[fi], "line": li, "text": s[:120]} for fi, li, s in content_samples[:5]],
        warnings=warnings,
    )
