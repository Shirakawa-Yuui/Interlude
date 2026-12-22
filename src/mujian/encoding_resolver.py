"""逐文件编码检测。

策略有意保持确定性：先看 BOM，再用 UTF-8 严格解码，最后在中文优先的
GB18030 与日文优先的 CP932 / EUC-JP 之间按解码后的文本质量打分。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple


class EncodingResolutionError(RuntimeError):
    pass


_BOMS: List[Tuple[bytes, str, str]] = [
    (b"\xff\xfe\x00\x00", "utf-32-le", "utf-32-le"),
    (b"\x00\x00\xfe\xff", "utf-32-be", "utf-32-be"),
    (b"\xef\xbb\xbf", "utf-8-sig", "utf-8"),
    (b"\xff\xfe", "utf-16-le", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be", "utf-16-be"),
]

_OVERRIDE_ALIASES = {
    "utf8": "utf-8",
    "utf-8bom": "utf-8-sig",
    "utf-16le": "utf-16-le",
    "utf-16be": "utf-16-be",
    "utf32le": "utf-32-le",
    "utf32be": "utf-32-be",
    "gbk": "gb18030",
    "gb2312": "gb18030",
    "gb18030": "gb18030",
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "cp932": "cp932",
    "windows-31j": "cp932",
    "eucjp": "euc_jp",
    "euc-jp": "euc_jp",
    "euc_jp": "euc_jp",
}

# 高频字集合用于区分“像正常中文”与“乱码恰好在 Unicode 内”。不追求覆盖全部。
_COMMON_HANZI = set(
    "的一是不了人我在有他这为之大来以个中上们到说国和地也子时道出而要于就下得可你年生"
    "自会那后能对着事其里所去行过家十用发天如然作方成者多日都三小军二无同么经法当起与好"
    "看学进种将还分此心前面又定见只主没公从知全两问但身些与高意把被让给水向体别处己再请"
    "啊呢吧呀哦嗯嘛么什怎样为因所以但是如果虽然然后于是对从把被给跟和与或而且就还也都很"
    "天海风云星火光明暗夜梦风景线路故事世界时间现在过去未来自己大家那个这个哪里为什么"
    "真的好像似乎可能应该觉得知道明白看见听见走来去回开起坐站飞跑说笑道问回答想希望"
)
_KANA = set("あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをんがぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽっゃゅょー")
_KATAKANA = set("アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲンガギグゲゴザジズゼゾダヂヅデドバビブベボパピプペポッャュョー")
_MOJIBAKE = ("锟斤拷", "烫烫烫", "屯屯屯", "Ã", "Â", "â€", "ï¿½", "Ð", "Ñ")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class CandidateScore:
    encoding: str
    score: float
    language: str
    valid: bool = True
    reason: str = ""


@dataclass
class EncodingResult:
    encoding: str
    confidence: float
    ambiguous: bool
    language: str
    has_bom: bool = False
    override: bool = False
    candidates: List[Dict[str, object]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _normalise_override(override: str) -> str:
    key = override.strip().lower().replace("_", "-")
    if key in _OVERRIDE_ALIASES:
        return _OVERRIDE_ALIASES[key]
    return override.strip()


def _language(text: str) -> str:
    han = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    kana = sum(1 for c in text if c in _KANA or c in _KATAKANA)
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    if han + kana == 0:
        return "en" if latin else "unknown"
    if kana >= 4 and kana / max(1, han + kana) >= 0.08:
        return "ja"
    if han >= max(1, latin * 0.3):
        return "zh"
    return "mixed"


def _score_text(text: str) -> Tuple[float, str]:
    """Return a 0..1 plausibility score and a short reason."""
    if not text:
        return 0.0, "empty"
    sample = text[:20000]
    total = max(1, len(sample))
    controls = len(_CONTROL.findall(sample))
    nul = sample.count("\x00")
    replacement = sample.count("\ufffd")
    han = [c for c in sample if "\u4e00" <= c <= "\u9fff"]
    kana = sum(1 for c in sample if c in _KANA)
    katakana = sum(1 for c in sample if c in _KATAKANA)
    half_kana = sum(1 for c in sample if "\uff61" <= c <= "\uff9f")
    latin = sum(1 for c in sample if c.isascii() and (c.isalnum() or c in " .,!?'\"-:;()"))
    printable = sum(1 for c in sample if c.isprintable() or c in "\r\n\t")
    common = sum(1 for c in han if c in _COMMON_HANZI)
    cjk_total = max(1, len(han) + kana + katakana)
    common_ratio = common / cjk_total
    kana_ratio = (kana + katakana) / cjk_total
    ascii_ratio = latin / total
    junk_ratio = sum(sample.count(x) for x in _MOJIBAKE) * 3 / total
    weird_symbols = sum(
        1
        for c in sample
        if not (c.isprintable() or c in "\r\n\t")
        or ("\ue000" <= c <= "\uf8ff")
    ) / total

    score = (
        0.36 * common_ratio
        + 0.18 * kana_ratio
        + 0.20 * min(1.0, ascii_ratio * 1.5)
        + 0.26 * (printable / total)
    )
    score -= min(0.7, controls / total * 10 + nul / total * 10 + replacement / total * 10)
    score -= min(0.35, junk_ratio)
    score -= min(0.3, weird_symbols * 4)
    # 大段半角片假名通常是 CP932 误解码中文或二进制文本。
    if half_kana > 6 and half_kana / max(1, cjk_total) > 0.35:
        score -= 0.28
    # 平假名是日文的强证据；片假名单独出现（专名/拟声）权重略低。
    if kana >= 4 and kana / max(1, cjk_total) > 0.08:
        score += 0.08
    if len(han) < 2 and (kana + katakana) < 2 and ascii_ratio < 0.5:
        score -= 0.15
    return max(0.0, min(1.0, score)), f"common={common_ratio:.2f}, kana={kana_ratio:.2f}"


def _score_candidate(codec: str, data: bytes) -> Optional[Tuple[str, CandidateScore]]:
    try:
        text = data.decode(codec, errors="strict")
    except (UnicodeDecodeError, LookupError) as exc:
        return None
    score, reason = _score_text(text)
    cand = CandidateScore(
        encoding=codec,
        score=round(score, 4),
        language=_language(text),
        valid=True,
        reason=reason,
    )
    return text, cand


def detect_bytes(data: bytes, override: Optional[str] = None) -> Tuple[EncodingResult, str]:
    """Detect encoding and return both the report and decoded text."""
    if override and override.strip().lower() not in ("auto", ""):
        codec = _normalise_override(override)
        warnings: List[str] = []
        try:
            text = data.decode(codec)
            warnings.append("manual override applied")
        except (UnicodeDecodeError, LookupError) as exc:
            warnings.append(f"manual override could not decode cleanly: {exc}")
            try:
                text = data.decode(codec, errors="replace")
            except LookupError:
                raise EncodingResolutionError(f"未知编码：{override}") from exc
        text = text.lstrip("\ufeff")
        return (
            EncodingResult(
                encoding=codec,
                confidence=1.0 if not warnings or warnings[0] == "manual override applied" else 0.4,
                ambiguous=False,
                language=_language(text),
                has_bom=False,
                override=True,
                warnings=warnings,
            ),
            text,
        )

    for bom, codec, canonical in _BOMS:
        if data.startswith(bom):
            try:
                text = data.decode(codec)
            except UnicodeDecodeError as exc:
                raise EncodingResolutionError(f"BOM 指向 {codec}，但解码失败：{exc}") from exc
            text = text.lstrip("\ufeff")
            return (
                EncodingResult(
                    encoding=canonical,
                    confidence=1.0,
                    ambiguous=False,
                    language=_language(text),
                    has_bom=True,
                    candidates=[{"encoding": canonical, "score": 1.0, "valid": True}],
                ),
                text,
            )

    # UTF-8 is checked separately: valid multi-byte UTF-8 is an extremely strong signal.
    try:
        text = data.decode("utf-8")
        score, reason = _score_text(text)
        has_multibyte = any(b >= 0x80 for b in data[:20000])
        if has_multibyte:
            return (
                EncodingResult(
                    encoding="utf-8",
                    confidence=0.99,
                    ambiguous=False,
                    language=_language(text),
                    candidates=[
                        {"encoding": "utf-8", "score": 0.99, "language": _language(text), "valid": True, "reason": reason}
                    ],
                ),
                text,
            )
        # Pure ASCII also decodes as everything else; keep the usual local default.
        return (
            EncodingResult(
                encoding="utf-8",
                confidence=0.82,
                ambiguous=False,
                language=_language(text) if _language(text) != "unknown" else "ascii",
                candidates=[{"encoding": "utf-8", "score": 0.82, "valid": True, "reason": "ascii"}],
                warnings=["ASCII-only input; encoding is not distinguishable"],
            ),
            text,
        )
    except UnicodeDecodeError:
        pass

    # 中文优先：先 GB18030；日文优先：CP932，再 EUC-JP。除 Python 标准 codec 外不改写字节。
    candidates: List[CandidateScore] = []
    decoded: Dict[str, str] = {}
    for codec in ("gb18030", "cp932", "euc_jp"):
        result = _score_candidate(codec, data)
        if result is not None:
            text, cand = result
            decoded[codec] = text
            candidates.append(cand)

    if not candidates:
        raise EncodingResolutionError("无法用 UTF-8、GB18030、CP932 或 EUC-JP 解码该文件")

    # 中文与日文先验相等；质量分决定。极小的并列时遵守中文优先（GB18030 排在前面）。
    candidates.sort(key=lambda c: (c.score, 1 if c.encoding == "gb18030" else 0), reverse=True)
    best = candidates[0]
    runner_up = candidates[1].score if len(candidates) > 1 else 0.0
    margin = best.score - runner_up
    ambiguous = margin < 0.06 or best.score < 0.42
    confidence = max(0.05, min(0.98, best.score * 0.65 + min(0.34, margin * 2.5 + 0.08)))
    warnings: List[str] = []
    if ambiguous:
        warnings.append(
            f"编码存在歧义：{best.encoding} ({best.score:.3f}) vs "
            + ", ".join(f"{c.encoding} ({c.score:.3f})" for c in candidates[1:])
        )
    return (
        EncodingResult(
            encoding=best.encoding,
            confidence=round(confidence, 3),
            ambiguous=ambiguous,
            language=best.language,
            has_bom=False,
            candidates=[asdict(c) for c in candidates],
            warnings=warnings,
        ),
        decoded[best.encoding],
    )


def resolve_file_encoding(path: Path | str, override: Optional[str] = None) -> Tuple[EncodingResult, str]:
    p = Path(path)
    return detect_bytes(p.read_bytes(), override=override)

