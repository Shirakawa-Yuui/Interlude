"""把「每句一份的原始上下文窗口」规范化为「每个原文文件一份原文行」。

旧数据把 ±5 行原文窗口重复写进每一条 ``lines.raw_context``，85k 行约 63 MiB，
但真正不同的原文行只有约 8 MiB。现在把它压缩存成共享库里的
``line_raw_context_files``：按作品/原文路径一行记录（zlib + JSON）。
读取单句详情时再按 source_line_start/end 重建原来的窗口，普通台词列表不再
携带 raw_context。
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .db import utcnow

RAW_CONTEXT_TABLE = "line_raw_context_files"


def _get(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _context_items(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            line_no = int(item.get("line_no"))
        except (TypeError, ValueError):
            continue
        text = item.get("text")
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        out.append({"line_no": line_no, "text": text})
    return out


def build_context_sources(lines: Iterable[Any]) -> Dict[str, Dict[int, str]]:
    """从带 raw_context 的行集合中提取每个原文文件的（行号 → 原文）表。"""
    sources: Dict[str, Dict[int, str]] = {}
    for line in lines:
        source_path = str(_get(line, "source_path", "") or "")
        items = _context_items(_get(line, "raw_context", None))
        if not items:
            continue
        target = sources.setdefault(source_path, {})
        for item in items:
            target[int(item["line_no"])] = item["text"]
    return sources


def save_context_sources(conn: sqlite3.Connection, game_id: str, lines: Iterable[Any]) -> int:
    """用给定行集合替换该作品的规范化原文上下文；返回保存的源文件数。"""
    sources = build_context_sources(lines)
    conn.execute("DELETE FROM line_raw_context_files WHERE game_id=?", (game_id,))
    now = utcnow()
    saved = 0
    for source_path, mapping in sources.items():
        if not mapping:
            continue
        line_max = max(mapping)
        # 用字符串键的 JSON 保存，空行/未解析的行按缺失处理（读取时补空字符串）。
        blob = zlib.compress(
            json.dumps({str(k): mapping[k] for k in sorted(mapping)}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            6,
        )
        conn.execute(
            """
            INSERT INTO line_raw_context_files
              (game_id, source_path, line_max, lines_blob, updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(game_id, source_path) DO UPDATE SET
              line_max=excluded.line_max, lines_blob=excluded.lines_blob, updated_at=excluded.updated_at
            """,
            (game_id, source_path, int(line_max), sqlite3.Binary(blob), now),
        )
        saved += 1
    return saved


def _reconstruct(mapping: Mapping[str, Any], line_max: int, start_line: Any, end_line: Any) -> List[Dict[str, Any]]:
    try:
        start = int(start_line or 1)
    except (TypeError, ValueError):
        start = 1
    try:
        end = int(end_line or start)
    except (TypeError, ValueError):
        end = start
    start = max(1, start)
    end = max(start, end)
    first = max(1, start - 5)
    last = min(int(line_max), end + 5)
    if last < first:
        return []
    return [
        {"line_no": line_no, "text": str(mapping.get(str(line_no)) or mapping.get(line_no) or "")}
        for line_no in range(first, last + 1)
    ]


def load_context(
    conn: sqlite3.Connection, game_id: str, source_path: Any, start_line: Any, end_line: Any
) -> Optional[List[Dict[str, Any]]]:
    """重建某个源文件位置原本存进 ``raw_context`` 的 ±5 行窗口。"""
    try:
        row = conn.execute(
            "SELECT line_max, lines_blob FROM line_raw_context_files WHERE game_id=? AND source_path=?",
            (str(game_id), str(source_path or "")),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        blob = row[1]
        if isinstance(blob, memoryview):
            blob = blob.tobytes()
        mapping = json.loads(zlib.decompress(blob).decode("utf-8"))
        return _reconstruct(mapping, int(row[0]), start_line, end_line)
    except (TypeError, ValueError, zlib.error):
        return None


def context_from_sources(
    sources: Mapping[str, Mapping[int, str]], source_path: str, start_line: Any, end_line: Any
) -> List[Dict[str, Any]]:
    """调试/测试辅助：直接从 build_context_sources 的结果重建窗口。"""
    mapping = sources.get(str(source_path or "")) or {}
    if not mapping:
        return []
    return _reconstruct(mapping, max(mapping), start_line, end_line)
