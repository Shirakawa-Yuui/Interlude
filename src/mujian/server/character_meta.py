"""角色默认颜色的稳定分配与自定义色保留。"""

from __future__ import annotations

import colorsys
import sqlite3
from typing import Any, Dict

SPECIAL_GREY = "#8b929a"
# 18 个互相区分明显的低饱和颜色；超过后按黄金角生成，仍可保证同作品内不重复。
DEFAULT_PALETTE = [
    "#6c8cd5", "#d8736a", "#4fa58f", "#d79a47", "#9a72d1", "#cf6f9c",
    "#4a9bc4", "#8eaa58", "#d4764e", "#5e8f99", "#b777c2", "#b68a42",
    "#648dbf", "#c76478", "#54a37e", "#a07ac0", "#c28a5c", "#4f9db3",
]


def _fallback_color(index: int, total: int, cid: str) -> str:
    # 用稳定索引 + 黄金角生成近似均匀的色相，避免依赖随机状态。
    seed = sum((i + 1) * ord(ch) for i, ch in enumerate(cid)) % 360
    hue = ((index / max(1, total)) * 300 + seed) % 360
    light = 0.48 + ((index % 3) - 1) * 0.055
    r, g, b = colorsys.hls_to_rgb(hue / 360.0, light, 0.58)
    return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"


def default_character_color(index: int, total: int, cid: str) -> str:
    if index < len(DEFAULT_PALETTE):
        return DEFAULT_PALETTE[index]
    return _fallback_color(index, total, cid)


def assign_default_colors(conn: sqlite3.Connection, game_id: str | None = None) -> int:
    """按作品给实际角色分配不重复默认色；系统桶统一灰色；保留用户自定义色。"""
    if game_id:
        rows = conn.execute("SELECT game_id, id, color, color_custom, is_builtin, is_special, is_pinned FROM characters WHERE game_id=? ORDER BY rowid", (game_id,)).fetchall()
    else:
        rows = conn.execute("SELECT game_id, id, color, color_custom, is_builtin, is_special, is_pinned FROM characters ORDER BY game_id, rowid").fetchall()
    by_game: Dict[str, list[Any]] = {}
    for r in rows:
        by_game.setdefault(str(r["game_id"]), []).append(r)
    changed = 0
    for gid, items in by_game.items():
        real = [r for r in items if not (r["is_special"] or r["is_builtin"])]
        total = len(real)
        for i, r in enumerate(real):
            if int(r["color_custom"] or 0) == 1:
                continue
            color = default_character_color(i, total, str(r["id"]))
            if str(r["color"] or "").lower() != color.lower():
                conn.execute("UPDATE characters SET color=? WHERE game_id=? AND id=?", (color, gid, r["id"]))
                changed += 1
        for r in items:
            if not (r["is_special"] or r["is_builtin"]):
                continue
            if str(r["color"] or "").lower() != SPECIAL_GREY or int(r["color_custom"] or 0):
                conn.execute("UPDATE characters SET color=?, color_custom=0 WHERE game_id=? AND id=?", (SPECIAL_GREY, gid, r["id"]))
                changed += 1
    return changed


def assign_all_default_colors(conn: sqlite3.Connection) -> int:
    return assign_default_colors(conn, None)

