"""Scope 抽象、预聚合与按需统计。

所有图表都消费同一份 ``analysis_payload``；内置整部、路线、章节读取
speaker_stats / timeline_buckets，自定义场景则实时计算、不写预聚合表。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .db import utcnow
from .line_visibility import not_hidden


class ScopeError(ValueError):
    """Scope 不存在，或其自定义场景锚点已失效。"""


@dataclass
class Scope:
    type: str
    id: str
    game_id: str
    name: str
    lines: List[Dict[str, Any]]
    custom_scene: Optional[Dict[str, Any]] = None


def _rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _line_scope_query(
    conn: sqlite3.Connection, where: str, params: Sequence[Any], columns: str = "*", *, include_hidden: bool = False
) -> List[Dict[str, Any]]:
    hidden_filter = "" if include_hidden else f" AND {not_hidden('lines')}"
    return _rows(
        conn,
        f"SELECT {columns} FROM lines WHERE " + where + hidden_filter + " ORDER BY gidx ASC, id ASC",
        params,
    )


def resolve_scope(
    conn: sqlite3.Connection,
    game_id: str,
    scope_type: str,
    scope_id: Optional[str] = None,
    columns: str = "*",
    feature_cache_revision: Optional[int] = None,
    include_hidden: bool = False,
) -> Scope:
    scope_type = (scope_type or "game").lower()
    game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if not game:
        raise ScopeError(f"作品不存在：{game_id}")
    if scope_type == "game":
        lines = _line_scope_query(conn, "game_id=?", (game_id,), columns, include_hidden=include_hidden)
        return Scope("game", game_id, game_id, str(game["display_name"]), lines)
    if scope_type == "route":
        rid = scope_id or ""
        row = conn.execute("SELECT * FROM routes WHERE id=? AND game_id=?", (rid, game_id)).fetchone()
        if not row:
            raise ScopeError(f"路线不存在：{rid}")
        lines = _line_scope_query(conn, "game_id=? AND route_id=?", (game_id, rid), columns, include_hidden=include_hidden)
        return Scope("route", rid, game_id, str(row["name"]), lines)
    if scope_type == "scene":
        sid = scope_id or ""
        row = conn.execute("SELECT * FROM scenes WHERE id=? AND game_id=?", (sid, game_id)).fetchone()
        if not row:
            raise ScopeError(f"章节不存在：{sid}")
        lines = _line_scope_query(conn, "game_id=? AND scene_id=?", (game_id, sid), columns, include_hidden=include_hidden)
        return Scope("scene", sid, game_id, str(row["name"]), lines)
    if scope_type == "chapters":
        ids = list(dict.fromkeys(x for x in (scope_id or "").split(",") if x))
        if not ids:
            raise ScopeError("没有选择要分析的章节")
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(f"SELECT * FROM scenes WHERE game_id=? AND id IN ({marks})", [game_id, *ids]).fetchall()
        if len(rows) != len(ids):
            raise ScopeError("所选章节中有不存在于当前作品的章节")
        ordered = sorted(rows, key=lambda r: (int(r["ord"]), str(r["id"])))
        oids = [str(r["id"]) for r in ordered]
        marks = ",".join("?" for _ in oids)
        if feature_cache_revision is not None and not include_hidden:
            from .analysis_inputs import load_chapter_lines
            lines = load_chapter_lines(conn, game_id, oids, feature_cache_revision)
        else:
            lines = _line_scope_query(
                conn, f"game_id=? AND scene_id IN ({marks})", [game_id, *oids], columns,
                include_hidden=include_hidden,
            )
        names = [str(r["name"]) for r in ordered]
        title = f"已选 {len(oids)} 章：" + "、".join(names[:4]) + ("…" if len(names) > 4 else "")
        return Scope("chapters", ",".join(oids), game_id, title, lines)
    if scope_type in ("custom_scene", "custom_scene_range"):
        sid = scope_id or ""
        row = conn.execute("SELECT * FROM custom_scenes WHERE id=? AND game_id=?", (sid, game_id)).fetchone()
        if not row:
            raise ScopeError(f"自定义场景不存在：{sid}")
        scene = dict(row)
        start = conn.execute(
            "SELECT * FROM lines WHERE line_uid=? AND game_id=?", (scene["start_line_uid"], game_id)
        ).fetchone()
        if not start:
            raise ScopeError("自定义场景起点锚点失效，定义仍保留在场景簿中，请重新设定起点。")
        start = dict(start)
        if scene.get("end_line_uid"):
            end = conn.execute(
                "SELECT * FROM lines WHERE line_uid=? AND game_id=?", (scene["end_line_uid"], game_id)
            ).fetchone()
            if not end:
                raise ScopeError("自定义场景终点锚点失效，定义仍保留在场景簿中，请重新设定终点。")
            end = dict(end)
            if int(end["gidx"]) <= int(start["gidx"]):
                raise ScopeError("自定义场景终点必须晚于起点（半开区间终点不含）。")
            lines = _line_scope_query(
                conn,
                "game_id=? AND gidx>=? AND gidx<?",
                (game_id, int(start["gidx"]), int(end["gidx"])),
                columns,
                include_hidden=include_hidden,
            )
        elif str(scene.get("end_scope") or "scene") == "game":
            lines = _line_scope_query(
                conn, "game_id=? AND gidx>=?", (game_id, int(start["gidx"])), columns,
                include_hidden=include_hidden,
            )
        else:
            # 默认到起点所在章节末尾。
            lines = _line_scope_query(
                conn,
                "game_id=? AND scene_id=? AND gidx>=?",
                (game_id, start["scene_id"], int(start["gidx"])),
                columns,
                include_hidden=include_hidden,
            )
        return Scope("custom_scene", sid, game_id, str(scene["name"]), lines, scene)
    raise ScopeError(f"未知的 Scope 类型：{scope_type}")


def compute_speaker_stats(lines: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Per-character line/char/turn stats from an ordered line sequence.

    turn_count counts maximal contiguous runs by speaker over the scope's full
    sequence (narration and system lines break someone's speech turn).
    """
    stats: Dict[str, Dict[str, Any]] = {}
    last_speaker: Optional[str] = None
    for idx, line in enumerate(lines):
        sid = str(line["speaker_id"])
        item = stats.get(sid)
        if item is None:
            item = {
                "line_count": 0,
                "char_count": 0,
                "turn_count": 0,
                "first_line_uid": line["line_uid"],
                "last_line_uid": line["line_uid"],
                "first_gidx": int(line["gidx"]),
                "last_gidx": int(line["gidx"]),
                "first_index": idx,
                "last_index": idx,
            }
            stats[sid] = item
        item["line_count"] += 1
        item["char_count"] += int(line.get("char_count") or 0)
        item["last_line_uid"] = line["line_uid"]
        item["last_gidx"] = int(line["gidx"])
        item["last_index"] = idx
        if sid != last_speaker:
            item["turn_count"] += 1
        last_speaker = sid
    return stats


def _store_speaker_stats(
    conn: sqlite3.Connection,
    game_id: str,
    scope_type: str,
    scope_id: str,
    stats: Dict[str, Dict[str, Any]],
) -> None:
    conn.executemany(
        """
        INSERT INTO speaker_stats
          (game_id, scope_type, scope_id, character_id, line_count, char_count, turn_count,
           first_line_uid, last_line_uid, first_gidx, last_gidx)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            (
                game_id, scope_type, scope_id, cid, int(s["line_count"]), int(s["char_count"]),
                int(s["turn_count"]), s["first_line_uid"], s["last_line_uid"],
                int(s["first_gidx"]), int(s["last_gidx"]),
            )
            for cid, s in stats.items()
        ],
    )


def _bucket_and_sliding(
    lines: Sequence[Dict[str, Any]], requested_buckets: int
) -> Tuple[int, Dict[str, Any]]:
    """Return effective bucket count and full pre-aggregation-friendly timeline."""
    n = len(lines)
    if n == 0:
        return 0, {"buckets": [], "points": []}
    wanted = max(1, int(requested_buckets or 10))
    effective = min(wanted, n)
    buckets: List[Dict[str, Any]] = []
    # Precompute each bucket's index range once; the old code rebuilt a full
    # index list once per bucket (O(effective * n)).
    for bi in range(effective):
        first_idx = (bi * n + effective - 1) // effective
        last_idx = ((bi + 1) * n + effective - 1) // effective - 1
        buckets.append(
            {
                "index": bi,
                "from_percent": round(bi / effective * 100, 4),
                "to_percent": round((bi + 1) / effective * 100, 4),
                "start_index": first_idx,
                "end_index": last_idx,
                "start_gidx": int(lines[first_idx]["gidx"]),
                "end_gidx": int(lines[last_idx]["gidx"]),
                "start_line_uid": lines[first_idx]["line_uid"],
                "end_line_uid": lines[last_idx]["line_uid"],
                "line_count": 0,
                "char_count": 0,
                "by_character": {},
            }
        )
    for i, line in enumerate(lines):
        bi = min(effective - 1, i * effective // n)
        bucket = buckets[bi]
        sid = str(line["speaker_id"])
        by_char = bucket["by_character"]
        c = by_char.get(sid)
        if c is None:
            c = {
                "line_count": 0, "char_count": 0, "first_line_uid": line["line_uid"],
                "last_line_uid": line["line_uid"], "first_index": i, "last_index": i,
            }
            by_char[sid] = c
        c["line_count"] += 1
        c["char_count"] += int(line.get("char_count") or 0)
        c["last_line_uid"] = line["line_uid"]
        c["last_index"] = i
        bucket["line_count"] += 1
        bucket["char_count"] += int(line.get("char_count") or 0)

    # 滑动窗口：约 20 个窗口宽、步长为半窗，最多约 40 个点。
    window = max(3, math.ceil(n / 20))
    if n < 3:
        window = n
    step = max(1, window // 2)
    starts = list(range(0, max(1, n - window + 1), step))
    if not starts or starts[-1] != max(0, n - window):
        starts.append(max(0, n - window))
    points: List[Dict[str, Any]] = []
    for pi, start_i in enumerate(starts):
        end_excl = min(n, start_i + window)
        by_char: Dict[str, Dict[str, int]] = {}
        total_chars = 0
        for i in range(start_i, end_excl):
            line = lines[i]
            sid = str(line["speaker_id"])
            c = by_char.setdefault(sid, {"line_count": 0, "char_count": 0})
            c["line_count"] += 1
            c["char_count"] += int(line.get("char_count") or 0)
            total_chars += int(line.get("char_count") or 0)
        points.append(
            {
                "index": pi,
                "start_index": start_i,
                "end_index": end_excl - 1,
                "start_percent": round(start_i / n * 100, 4),
                "end_percent": round(end_excl / n * 100, 4),
                "center_percent": round((start_i + end_excl) / 2 / n * 100, 4),
                "start_line_uid": lines[start_i]["line_uid"],
                "end_line_uid": lines[end_excl - 1]["line_uid"],
                "line_count": end_excl - start_i,
                "char_count": total_chars,
                "by_character": by_char,
            }
        )
    return effective, {"buckets": buckets, "sliding_points": points, "window_size": window, "step": step}


def rebuild_preaggregates(conn: sqlite3.Connection, game_id: str) -> None:
    """Rebuild speaker_stats and timeline_buckets for built-in scopes only."""
    conn.execute("DELETE FROM speaker_stats WHERE game_id=?", (game_id,))
    conn.execute("DELETE FROM timeline_buckets WHERE game_id=?", (game_id,))
    game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if not game:
        return
    scopes: List[Tuple[str, str, List[Dict[str, Any]]]] = [
        ("game", game_id, _line_scope_query(conn, "game_id=?", (game_id,)))
    ]
    for route in conn.execute("SELECT * FROM routes WHERE game_id=? ORDER BY ord", (game_id,)).fetchall():
        scopes.append(("route", route["id"], _line_scope_query(conn, "game_id=? AND route_id=?", (game_id, route["id"]))))
    for scene in conn.execute("SELECT * FROM scenes WHERE game_id=? ORDER BY ord", (game_id,)).fetchall():
        scopes.append(("scene", scene["id"], _line_scope_query(conn, "game_id=? AND scene_id=?", (game_id, scene["id"]))))
    for scope_type, scope_id, lines in scopes:
        if not lines:
            continue
        stats = compute_speaker_stats(lines)
        _store_speaker_stats(conn, game_id, scope_type, scope_id, stats)
        seen_bucket_counts = set()
        for requested in (5, 10, 20, 50):
            effective, timeline = _bucket_and_sliding(lines, requested)
            if effective in seen_bucket_counts or effective == 0:
                continue
            seen_bucket_counts.add(effective)
            rows: List[Tuple[Any, ...]] = []
            for bucket in timeline["buckets"]:
                for cid, c in bucket["by_character"].items():
                    rows.append(
                        (
                            game_id, scope_type, scope_id, effective, int(bucket["index"]), cid,
                            int(c["line_count"]), int(c["char_count"]), c["first_line_uid"], c["last_line_uid"],
                        )
                    )
            conn.executemany(
                """
                INSERT INTO timeline_buckets
                  (game_id, scope_type, scope_id, bucket_count, bucket_index, character_id,
                   line_count, char_count, first_line_uid, last_line_uid)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )


def _character_meta(conn: sqlite3.Connection, game_id: str) -> Dict[str, Dict[str, Any]]:
    rows = _rows(
        conn,
        "SELECT * FROM characters WHERE game_id=?",
        (game_id,),
    )
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        out[str(r["id"])] = {
            **r,
            "name": r.get("custom_name") or r["canonical_name"],
            "is_special": bool(r["is_special"]),
            "is_protagonist": bool(r["is_protagonist"]),
            "is_builtin": bool(r["is_builtin"]),
        }
    return out


def _peaks(lines: Sequence[Dict[str, Any]], speaker_ids: Sequence[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    n = len(lines)
    if n == 0:
        return {}, {}
    window = max(1, math.ceil(n / 10))
    densest: Dict[str, Any] = {}
    streaks: Dict[str, Any] = {}
    # Collect occurrence positions and streaks in one pass instead of scanning
    # the whole line array once per speaker (O(speakers * lines)).
    positions: Dict[str, List[int]] = {}
    run_sid: Optional[str] = None
    run_start = 0
    best_runs: Dict[str, Tuple[int, int]] = {}
    for i, line in enumerate(lines):
        sid = str(line["speaker_id"])
        positions.setdefault(sid, []).append(i)
        if run_sid is None:
            run_sid, run_start = sid, i
        elif sid != run_sid:
            old = best_runs.get(run_sid)
            if old is None or i - run_start > old[1] - old[0]:
                best_runs[run_sid] = (run_start, i)
            run_sid, run_start = sid, i
    if run_sid is not None:
        old = best_runs.get(run_sid)
        if old is None or n - run_start > old[1] - old[0]:
            best_runs[run_sid] = (run_start, n)
    for cid in speaker_ids:
        pos = positions.get(cid)
        if pos:
            # Sliding window over one speaker's positions. For a fixed last
            # occurrence, the earliest window is the leftmost valid start;
            # ties therefore keep the same first start as the old scan.
            left = 0
            best_count = 0
            best_start = 0
            for right, p in enumerate(pos):
                while p - pos[left] >= window:
                    left += 1
                count = right - left + 1
                start = max(0, p - window + 1)
                if count > best_count or (count == best_count and start < best_start):
                    best_count = count
                    best_start = start
            if best_count > 0:
                end_i = min(n - 1, best_start + window - 1)
                densest[cid] = {
                    "line_count": best_count,
                    "window_size": window,
                    "start_index": best_start,
                    "end_index": end_i,
                    "start_line_uid": lines[best_start]["line_uid"],
                    "end_line_uid": lines[end_i]["line_uid"],
                    "start_gidx": int(lines[best_start]["gidx"]),
                    "end_gidx": int(lines[end_i]["gidx"]),
                    "start_percent": round(best_start / n * 100, 3),
                    "end_percent": round((best_start + window) / n * 100, 3),
                }
        run = best_runs.get(cid)
        if run and run[1] > run[0]:
            s, e = run[0], run[1] - 1
            streaks[cid] = {
                "line_count": run[1] - run[0],
                "start_index": s,
                "end_index": e,
                "start_line_uid": lines[s]["line_uid"],
                "end_line_uid": lines[e]["line_uid"],
                "start_gidx": int(lines[s]["gidx"]),
                "end_gidx": int(lines[e]["gidx"]),
            }
    overall = None
    if densest:
        best_cid = max(densest.keys(), key=lambda k: densest[k]["line_count"])
        overall = {"character_id": best_cid, **densest[best_cid]}
    return densest, {"densest": densest, "longest_streak": streaks, "overall_densest": overall}


def analysis_payload(
    conn: sqlite3.Connection,
    game_id: str,
    scope_type: str,
    scope_id: Optional[str],
    requested_buckets: int = 10,
) -> Dict[str, Any]:
    revision_row = conn.execute(
        "SELECT COALESCE(content_revision,0) FROM games WHERE id=?", (game_id,)
    ).fetchone()
    revision = int(revision_row[0]) if revision_row else 0
    scope = resolve_scope(
        conn, game_id, scope_type, scope_id,
        columns="speaker_id, char_count, gidx, line_uid, kind",
        feature_cache_revision=revision if str(scope_type or "").lower() == "chapters" else None,
    )
    lines = scope.lines
    n = len(lines)
    hidden_count = 0
    if conn.execute("SELECT 1 FROM hidden_lines LIMIT 1").fetchone():
        all_scope = resolve_scope(
            conn, game_id, scope_type, scope_id,
            columns="speaker_id, char_count, gidx, line_uid, kind", include_hidden=True,
        )
        hidden_count = max(0, len(all_scope.lines) - n)
    requested = max(1, int(requested_buckets or 10))
    effective = min(requested, n) if n else 0
    chars = _character_meta(conn, game_id)
    sid = scope_id or game_id

    if scope.type in ("game", "route", "scene"):
        raw_stats = _rows(
            conn,
            "SELECT * FROM speaker_stats WHERE game_id=? AND scope_type=? AND scope_id=?",
            (game_id, scope.type, scope.id),
        )
        stats: Dict[str, Dict[str, Any]] = {str(r["character_id"]): r for r in raw_stats}
        # 理论上预聚合总是存在；若缺失则回退到即时计算，保证正确性。
        if not stats and lines:
            stats = compute_speaker_stats(lines)
    else:
        stats = compute_speaker_stats(lines)

    total_chars = sum(int(x.get("char_count") or 0) for x in lines)
    kind_counter = Counter(str(x.get("kind")) for x in lines)
    speaker_order = sorted(
        stats.keys(),
        key=lambda k: (-int(stats[k]["line_count"]), int(stats[k]["first_gidx"])),
    )
    densest, peaks = _peaks(lines, speaker_order)
    speakers: List[Dict[str, Any]] = []
    for cid in speaker_order:
        s = stats[cid]
        meta = chars.get(cid, {})
        line_count = int(s["line_count"])
        speakers.append(
            {
                "character_id": cid,
                "name": meta.get("name") or meta.get("canonical_name") or cid,
                "canonical_name": meta.get("canonical_name") or cid,
                "color": meta.get("color") or "#7c8b82",
                "is_special": bool(meta.get("is_special", cid in ("NARRATION", "SYSTEM", "CHOICE", "UNKNOWN", "MULTI", "PROTAGONIST"))),
                "is_protagonist": bool(meta.get("is_protagonist", False)),
                "is_builtin": bool(meta.get("is_builtin", False)),
                "line_count": line_count,
                "char_count": int(s["char_count"]),
                "share": round(line_count / n, 6) if n else 0.0,
                "char_share": round(int(s["char_count"]) / total_chars, 6) if total_chars else 0.0,
                "turn_count": int(s["turn_count"]),
                "first_line_uid": s["first_line_uid"],
                "last_line_uid": s["last_line_uid"],
                "first_gidx": int(s["first_gidx"]),
                "last_gidx": int(s["last_gidx"]),
                "appearance_span_gidx": max(0, int(s["last_gidx"]) - int(s["first_gidx"])),
                "longest_streak": peaks["longest_streak"].get(cid),
                "densest_window": peaks["densest"].get(cid),
            }
        )

    # Timeline: built-ins read preaggregated buckets; custom scenes compute on demand.
    if n == 0:
        effective = 0
        base: Dict[str, Any] = {"buckets": [], "sliding_points": [], "window_size": 0, "step": 0}
    else:
        effective, base = _bucket_and_sliding(lines, requested)
        if scope.type in ("game", "route", "scene"):
            rows = _rows(
                conn,
                """
                SELECT * FROM timeline_buckets
                WHERE game_id=? AND scope_type=? AND scope_id=? AND bucket_count=?
                ORDER BY bucket_index, character_id
                """,
                (game_id, scope.type, scope.id, effective),
            )
            if rows:
                by_bucket: Dict[int, Dict[str, Dict[str, Any]]] = defaultdict(dict)
                for r in rows:
                    by_bucket[int(r["bucket_index"])][str(r["character_id"])] = {
                        "line_count": int(r["line_count"]),
                        "char_count": int(r["char_count"]),
                        "first_line_uid": r["first_line_uid"],
                        "last_line_uid": r["last_line_uid"],
                    }
                for bucket in base["buckets"]:
                    bucket["by_character"] = by_bucket.get(int(bucket["index"]), {})
            elif base["buckets"]:
                # 极端情况（旧数据库缺预聚合）：回退到实时，不返回空图。
                pass
    series: List[Dict[str, Any]] = []
    for s in speakers:
        cid = s["character_id"]
        values: List[int] = []
        char_values: List[int] = []
        first_uids: List[Optional[str]] = []
        last_uids: List[Optional[str]] = []
        for b in base["buckets"]:
            c = b["by_character"].get(cid, {})
            values.append(int(c.get("line_count", 0)))
            char_values.append(int(c.get("char_count", 0)))
            first_uids.append(c.get("first_line_uid"))
            last_uids.append(c.get("last_line_uid"))
        slide_values = []
        slide_char_values = []
        for p in base["sliding_points"]:
            c = p["by_character"].get(cid, {})
            slide_values.append(int(c.get("line_count", 0)))
            slide_char_values.append(int(c.get("char_count", 0)))
        series.append(
            {
                "character_id": cid,
                "name": s["name"],
                "color": s["color"],
                "is_special": s["is_special"],
                "is_protagonist": s["is_protagonist"],
                "line_values": values,
                "char_values": char_values,
                "bucket_first_line_uids": first_uids,
                "bucket_last_line_uids": last_uids,
                "sliding_line_values": slide_values,
                "sliding_char_values": slide_char_values,
            }
        )
    return {
        "game_id": game_id,
        "scope": {
            "type": scope.type,
            "id": scope.id,
            "game_id": game_id,
            "name": scope.name,
            "line_count": n,
            "char_count": total_chars,
        },
        "requested_buckets": requested,
        "effective_buckets": effective,
        "bucket_shortened": effective < requested,
        "totals": {
            "lines": n,
            "chars": total_chars,
            "average_chars_per_line": round(total_chars / n, 2) if n else 0.0,
            "kind_counts": {k: int(kind_counter.get(k, 0)) for k in ("dialogue", "narration", "choice", "system")},
            "dialogue_ratio": round(kind_counter.get("dialogue", 0) / n, 4) if n else 0.0,
            "narration_ratio": round(kind_counter.get("narration", 0) / n, 4) if n else 0.0,
            "speaker_count": len([s for s in speakers if not s["is_special"]]),
            "hidden_count": hidden_count,
        },
        "speakers": speakers,
        "timeline": {
            "buckets": base["buckets"],
            "series": series,
            "sliding_points": base["sliding_points"],
            "window_size": base["window_size"],
            "step": base["step"],
        },
        "peaks": peaks,
        "generated_at": utcnow(),
    }


def line_ids_in_index_range(
    conn: sqlite3.Connection,
    game_id: str,
    scope_type: str,
    scope_id: Optional[str],
    start_index: int,
    end_index: int,
    character_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    scope = resolve_scope(conn, game_id, scope_type, scope_id)
    lo = max(0, int(start_index))
    hi = min(len(scope.lines) - 1, int(end_index))
    if hi < lo:
        return []
    out = [line for i, line in enumerate(scope.lines) if lo <= i <= hi and (not character_id or line["speaker_id"] == character_id)]
    return out
