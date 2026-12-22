"""文本规范化、Ruby 抽取与计数口径。"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DEFAULT_STRIP_TOKENS = (r"\[l\]", r"\[r\]")
_SENTENCE_BREAK = re.compile(r"[。！？!?]+")


def nfc(text: str) -> str:
    # 有意只做 NFC；不做 NFKC，保留全角字母、全角数字与全角空格。
    return unicodedata.normalize("NFC", text)


def strip_controls(text: str) -> str:
    return _CONTROL_CHARS.sub("", text)


def normalize_text(text: str, normalization: Optional[Dict[str, Any]] = None) -> Tuple[str, List[str]]:
    """Normalize an already-captured emission.

    Returns the normalized text and a list of tokens removed for traceability.
    Raw source text is never overwritten by this function.
    """
    cfg = normalization or {}
    removed: List[str] = []
    out = nfc(text)
    out = strip_controls(out)
    patterns: Sequence[str] = list(cfg.get("strip_patterns") or [])
    if cfg.get("strip_legacy_tokens", True):
        patterns = list(_DEFAULT_STRIP_TOKENS) + patterns
    for pattern in patterns:
        try:
            rx = re.compile(pattern)
        except re.error:
            continue
        def _rm(m: re.Match[str]) -> str:
            removed.append(m.group(0))
            return ""
        out = rx.sub(_rm, out)
    for token in cfg.get("protagonist_placeholders") or []:
        if token and token in out:
            out = out.replace(token, "{protagonist}")
            removed.append(token)
    # 全角空格是原文节奏的一部分，只去掉普通首尾空白（含换行），不折叠正文中的空白。
    out = out.strip(" \t\r\n")
    return out, removed


def extract_ruby(text: str, patterns: Optional[Sequence[Any]] = None) -> Tuple[str, List[Dict[str, Any]]]:
    """Extract configured ruby patterns.

    Each pattern must expose named groups ``base`` and ``reading``. The matched
    spelling (including any annotation marker) is replaced by ``base`` and the
    ruby's start offset is recorded in the resulting plain text.
    """
    working = text
    all_rubies: List[Dict[str, Any]] = []
    for raw in patterns or []:
        if isinstance(raw, str):
            pattern, flags = raw, 0
        else:
            pattern = raw.get("pattern", "")
            flags = re.IGNORECASE if raw.get("ignore_case") else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error:
            continue
        if "base" not in rx.groupindex or "reading" not in rx.groupindex:
            continue
        chunks: List[str] = []
        new_rubies: List[Dict[str, Any]] = []
        cursor = 0
        for m in rx.finditer(working):
            chunks.append(working[cursor:m.start()])
            base = m.group("base")
            # 暂用 reading 定位；下面统一重定位到明文中的 base。
            new_rubies.append({"base": base, "reading": m.group("reading"), "start": m.start()})
            chunks.append(base)
            cursor = m.end()
        if new_rubies:
            chunks.append(working[cursor:])
            working = "".join(chunks)
            all_rubies.extend(new_rubies)
    # 多个规则串行时偏移会移动；最后统一按 base 在明文中的顺序位置重定位。
    return working, _relocate_rubies(working, all_rubies)


def _relocate_rubies(text: str, rubies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cursor = 0
    for r in sorted(rubies, key=lambda x: x["start"]):
        idx = text.find(r["base"], cursor)
        if idx < 0:
            continue
        out.append({**r, "start": idx, "end": idx + len(r["base"])})
        cursor = idx + len(r["base"])
    return out


def count_chars(text: str) -> int:
    """可见字符数：去除空白后计字符，标点与全角字符各计 1。"""
    return sum(1 for c in text if not c.isspace())


def count_sentences(text: str) -> int:
    """按 。！？!? 的连续终止符切句；无终止符的非空行计 1 句。"""
    if not text.strip():
        return 0
    breaks = len(_SENTENCE_BREAK.findall(text))
    return max(1, breaks)


def text_prefix(text: str, length: int = 80) -> str:
    return text[:length]
