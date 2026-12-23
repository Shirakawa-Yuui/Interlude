"""分析结果缓存：以内容指纹为准，文本 / 角色显示元数据未变化时复用上次统计。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .analytics import ScopeError, analysis_payload
from .db import utcnow

CACHE_VERSION = "v5r"


def _decode_payload(value: Any) -> Dict[str, Any]:
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = zlib.decompress(bytes(value)).decode("utf-8")
    return json.loads(value)


def _scope_descriptor(conn: sqlite3.Connection, game_id: str, scope_type: str, scope_id: Optional[str]) -> Optional[Tuple[str, str, str, List[Any]]]:
    """返回 (规范 scope_type, 规范 scope_id, SQL where, 参数)；无效锚点或范围返回 None。"""
    st = (scope_type or "game").lower()
    if st == "custom_scene_range":
        st = "custom_scene"
    if st == "game":
        return "game", "", "game_id=?", [game_id]
    if st == "route":
        rid = scope_id or ""
        if not conn.execute("SELECT 1 FROM routes WHERE id=? AND game_id=?", (rid, game_id)).fetchone():
            return None
        return "route", rid, "game_id=? AND route_id=?", [game_id, rid]
    if st == "scene":
        sid = scope_id or ""
        if not conn.execute("SELECT 1 FROM scenes WHERE id=? AND game_id=?", (sid, game_id)).fetchone():
            return None
        return "scene", sid, "game_id=? AND scene_id=?", [game_id, sid]
    if st == "chapters":
        ids = list(dict.fromkeys(x for x in (scope_id or "").split(",") if x))
        if not ids:
            return None
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(f"SELECT id, ord FROM scenes WHERE game_id=? AND id IN ({marks})", [game_id, *ids]).fetchall()
        if len(rows) != len(ids):
            return None
        ordered = [str(r["id"]) for r in sorted(rows, key=lambda r: (int(r["ord"]), str(r["id"])))]
        sm = ",".join("?" for _ in ordered)
        return "chapters", ",".join(ordered), f"game_id=? AND scene_id IN ({sm})", [game_id, *ordered]
    if st == "custom_scene":
        sid = scope_id or ""
        row = conn.execute("SELECT * FROM custom_scenes WHERE id=? AND game_id=?", (sid, game_id)).fetchone()
        if not row:
            return None
        sc = dict(row)
        start = conn.execute("SELECT gidx, scene_id FROM lines WHERE line_uid=? AND game_id=?", (sc["start_line_uid"], game_id)).fetchone()
        if not start:
            return None
        sg = int(start["gidx"])
        if sc.get("end_line_uid"):
            end = conn.execute("SELECT gidx FROM lines WHERE line_uid=? AND game_id=?", (sc["end_line_uid"], game_id)).fetchone()
            if not end or int(end["gidx"]) <= sg:
                return None
            return "custom_scene", sid, "game_id=? AND gidx>=? AND gidx<?", [game_id, sg, int(end["gidx"])]
        if str(sc.get("end_scope") or "scene") == "game":
            return "custom_scene", sid, "game_id=? AND gidx>=?", [game_id, sg]
        return "custom_scene", sid, "game_id=? AND scene_id=? AND gidx>=?", [game_id, str(start["scene_id"]), sg]
    return None


def analysis_fingerprint(conn: sqlite3.Connection, game_id: str, scope_type: str, scope_id: Optional[str]) -> Optional[Dict[str, Any]]:
    desc = _scope_descriptor(conn, game_id, scope_type, scope_id)
    if not desc:
        return None
    st, canonical, where, params = desc
    overrides = conn.execute("SELECT COUNT(*) n, COALESCE(MAX(updated_at),'') mx FROM line_overrides WHERE game_id=?", (game_id,)).fetchone()
    game = conn.execute(
        "SELECT display_name, updated_at, COALESCE(content_revision,0) AS revision FROM games WHERE id=?",
        (game_id,),
    ).fetchone()
    if not game:
        return None
    scenes_meta = [tuple(r) for r in conn.execute("SELECT id, name, updated_at FROM scenes WHERE game_id=? ORDER BY id", (game_id,)).fetchall()]
    chars_meta = [tuple(r) for r in conn.execute(
        "SELECT id, canonical_name, COALESCE(custom_name,''), color, is_special, is_builtin FROM characters WHERE game_id=? ORDER BY id", (game_id,)
    ).fetchall()]
    signature = json.dumps({
        "version": CACHE_VERSION, "scope": [st, canonical],
        # content_revision is bumped by every line-affecting write path, so a
        # cache hit no longer needs to scan/aggregate all selected lines.
        "revision": int(game["revision"]),
        "overrides": list(overrides), "game": [game["display_name"], game["updated_at"]],
        "scenes": scenes_meta, "chars": chars_meta,
    }, ensure_ascii=False, sort_keys=True, default=str)
    fingerprint = hashlib.sha256(signature.encode("utf-8")).hexdigest()
    key = f"{game_id}|{st}|{canonical}|{CACHE_VERSION}"
    return {"key": key, "fingerprint": fingerprint, "type": st, "scope_id": canonical}


def cached_analysis_payload(conn: sqlite3.Connection, game_id: str, scope_type: str, scope_id: Optional[str], requested_buckets: int = 10) -> Dict[str, Any]:
    meta = analysis_fingerprint(conn, game_id, scope_type, scope_id)
    key = None
    if meta:
        key = f"{meta['key']}|{int(requested_buckets)}"
        row = conn.execute("SELECT fingerprint, payload FROM analysis_cache WHERE cache_key=?", (key,)).fetchone()
        if row and row["fingerprint"] == meta["fingerprint"]:
            payload = _decode_payload(row["payload"])
            payload["cache_hit"] = True
            return payload
    # 指纹失败（例如自定义场景锚点已失效）时交由原逻辑给出明确 ScopeError。
    payload = analysis_payload(conn, game_id, scope_type, scope_id, requested_buckets=requested_buckets)
    payload["cache_hit"] = False
    if key and meta:
        now = utcnow()
        conn.execute(
            """INSERT INTO analysis_cache(cache_key, fingerprint, payload, updated_at) VALUES (?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET fingerprint=excluded.fingerprint, payload=excluded.payload, updated_at=excluded.updated_at""",
            (key, meta["fingerprint"], zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), 6), now),
        )
        # Older format versions can no longer be hit; drop them for this work
        # so they do not accumulate after a cache-version upgrade.
        prefix = game_id + "|"
        conn.execute(
            "DELETE FROM analysis_cache WHERE substr(cache_key,1,length(?))=? AND instr(cache_key,?) = 0",
            (prefix, prefix, f"|{CACHE_VERSION}|"),
        )
    return payload
