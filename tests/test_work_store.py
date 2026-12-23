"""数据库 v2：按作品路由、切换/回退与全接口兼容性回归。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient

from mujian.server.app import create_app
from mujian.server.db import utcnow
from mujian.package_files import read_jsonl, write_jsonl
from mujian.server.store import LibraryStore, WorkDatabaseUnavailable
from mujian.server.work_database import (
    WORK_LAYOUT,
    activate_work_databases,
    is_work_database,
    migrate_all_work_databases,
    rollback_work_databases,
    storage_layout,
    validate_work_database,
    work_database_path,
)


def _chars(gid: str) -> list[dict]:
    return [
        {"id": "c1", "game_id": gid, "canonical_name": f"主角{gid}", "color": "#334455"},
        {"id": "c2", "game_id": gid, "canonical_name": f"配角{gid}", "color": "#556677"},
        {"id": "n1", "game_id": gid, "canonical_name": "旁白", "is_special": True, "is_builtin": True, "color": "#808080"},
    ]


def _write_package(root: Path, gid: str, display: str, rows: list[tuple], scenes: list[tuple]) -> Path:
    """rows: (uid, scene_id, speaker_id, kind, gidx, text); scenes: (id, name, order)."""
    p = root / gid
    p.mkdir(parents=True)
    route_id = f"r_{gid}"
    lines = []
    for uid, scene_id, speaker_id, kind, gidx, text in rows:
        lines.append({
            "line_uid": uid, "game_id": gid, "scene_id": scene_id, "route_id": route_id,
            "speaker_id": speaker_id, "kind": kind, "gidx": gidx, "order_in_scene": gidx,
            "order_in_file": gidx, "text": text, "raw_text": text,
            "char_count": len(text), "sentence_count": 1, "needs_review": kind == "system",
            "source_path": f"{scene_id}.txt", "source_line_start": gidx + 1, "source_line_end": gidx + 1,
        })
    scene_objs = []
    for sid, name, order in scenes:
        own = [x for x in lines if x["scene_id"] == sid]
        scene_objs.append({
            "id": sid, "game_id": gid, "route_id": route_id, "name": name, "order": order,
            "source_path": f"{sid}.txt", "line_count": len(own), "char_count": sum(x["char_count"] for x in own),
            "first_gidx": own[0]["gidx"] if own else None, "last_gidx": own[-1]["gidx"] if own else None,
            "first_line_uid": own[0]["line_uid"] if own else None, "last_line_uid": own[-1]["line_uid"] if own else None,
        })
    manifest = {
        "format": "mujian.textpack", "format_version": 3,
        "game": {"id": gid, "display_name": display, "slug": gid, "definitions": [], "dir_path": str(p)},
        "counts": {"lines": len(lines), "chars": sum(x["char_count"] for x in lines), "scenes": len(scenes), "characters": len(_chars(gid))},
    }
    (p / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (p / "characters.json").write_text(json.dumps({"characters": _chars(gid)}, ensure_ascii=False), encoding="utf-8")
    (p / "scenes.json").write_text(json.dumps({
        "routes": [{"id": route_id, "game_id": gid, "name": "主线", "order": 0}], "scenes": scene_objs,
    }, ensure_ascii=False), encoding="utf-8")
    (p / "textpack.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8",
    )
    return p


def _make_library(base: Path) -> Path:
    data = base / "data"
    library = data / "library"
    _write_package(
        library, "g1", "作品甲",
        [
            ("L1_aaaaaa", "s1", "c1", "dialogue", 0, "星光照耀着山谷"),
            ("L2_aaaaaa", "s1", "c2", "dialogue", 1, "她在寻找失落的星光"),
            ("L3_aaaaaa", "s2", "c1", "dialogue", 2, "雨夜里的星光对话"),
        ],
        [("s1", "第一章", 0), ("s2", "第二章", 1)],
    )
    _write_package(
        library, "g2", "作品乙",
        [
            ("L1_bbbbbb", "t1", "c1", "dialogue", 0, "另一个星光的夜晚"),
            ("L2_bbbbbb", "t1", "c2", "dialogue", 1, "没有关键词的句子"),
        ],
        [("t1", "唯一章", 0)],
    )
    return data


def _make_app(base: Path, data: Path, work_db_env: str | None = None):
    def build():
        return create_app(
            data_dir=data, dist_dir=base / "empty-dist", auto_import=True,
            web_dir=ROOT / "src" / "mujian" / "web_dist",
        )
    if work_db_env is None:
        return build()
    with patch.dict(os.environ, {"MUJIAN_WORK_DB": work_db_env}):
        return build()


def _norm(value):
    """忽略耗时、生成时间等非确定性字段后比较接口返回。"""
    if isinstance(value, dict):
        return {
            k: _norm(v) for k, v in value.items()
            if k not in ("elapsed_ms", "generated_at", "cache_hit", "at", "cache_refreshed", "last_rebind")
        }
    if isinstance(value, list):
        return [_norm(v) for v in value]
    return value


class WorkStoreTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self._td.name)
        self.data = _make_library(self.base)
        self.db = self.data / "mujian.sqlite3"
        self.library = self.data / "library"
        # 多数用例要先构造一个真实的 v1 共享库布局再手工激活，因此显式跳过自动迁移。
        self.app = _make_app(self.base, self.data, "0")
        self.client = TestClient(self.app)
        self.assertEqual(self.app.state.startup_info["errors"], [])
        # 建立跨作品数据：书签、阅读进度、自定义场景、台词修改。
        r = self.client.post("/api/bookmarks", json={"line_uid": "L1_aaaaaa", "note": "甲的书签", "tags": ["星光", "重点"]})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post("/api/bookmarks", json={"line_uid": "L1_bbbbbb", "note": "乙的书签"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/games/g1/progress", json={"line_uid": "L2_aaaaaa", "scene_id": "s1"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post("/api/custom-scenes", json={
            "game_id": "g1", "name": "星光场景", "start_line_uid": "L1_aaaaaa",
            "end_line_uid": "L3_aaaaaa", "end_scope": "scene", "tags": ["测试"],
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.scene_id = r.json()["id"]

    def tearDown(self):
        self._td.cleanup()

    def test_latest_reading_progress_selects_newest_valid_work(self):
        r = self.client.get("/api/reading/latest")
        self.assertEqual(r.status_code, 200, r.text)
        progress = r.json()["progress"]
        self.assertEqual((progress["game_id"], progress["line_uid"], progress["scene_id"]), ("g1", "L2_aaaaaa", "s1"))

        time.sleep(0.01)
        r = self.client.put("/api/games/g2/progress", json={"line_uid": "L2_bbbbbb"})
        self.assertEqual(r.status_code, 200, r.text)
        progress = self.client.get("/api/reading/latest").json()["progress"]
        self.assertEqual((progress["game_id"], progress["line_uid"], progress["scene_id"]), ("g2", "L2_bbbbbb", "t1"))

        time.sleep(0.01)
        r = self.client.put("/api/games/g1/progress", json={"line_uid": "L3_aaaaaa", "scene_id": "s2"})
        self.assertEqual(r.status_code, 200, r.text)
        progress = self.client.get("/api/reading/latest").json()["progress"]
        self.assertEqual((progress["game_id"], progress["line_uid"], progress["scene_id"]), ("g1", "L3_aaaaaa", "s2"))

    def test_reader_state_roundtrip_and_line_validation(self):
        r = self.client.get("/api/reading/state/latest")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["state"])

        payload = {
            "game_id": "g1", "chapter_id": "s1", "scroll_line_uid": "L2_aaaaaa",
            "scroll_line_ratio": 0.325, "scroll_top": 123.5, "cursor_line_uid": "L1_aaaaaa",
        }
        r = self.client.put("/api/reading/state", json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        state = self.client.get("/api/reading/state/latest").json()["state"]
        self.assertEqual((state["game_id"], state["chapter_id"], state["scroll_line_uid"], state["cursor_line_uid"]),
                         ("g1", "s1", "L2_aaaaaa", "L1_aaaaaa"))
        self.assertEqual(state["scroll_line_ratio"], 0.325)
        self.assertEqual(state["scroll_top"], 123.5)

        r = self.client.put("/api/reading/state", json={**payload, "cursor_line_uid": "L3_aaaaaa"})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.client.get("/api/reading/state/latest").json()["state"]["cursor_line_uid"], "L1_aaaaaa")

        r = self.client.put("/api/reading/state", json={
            "game_id": "g1", "chapter_id": "s2", "scroll_line_uid": "L3_aaaaaa",
            "scroll_line_ratio": 0.9, "scroll_top": 12, "cursor_line_uid": None,
        })
        self.assertEqual(r.status_code, 200, r.text)
        state = self.client.get("/api/reading/state/latest").json()["state"]
        self.assertEqual((state["chapter_id"], state["scroll_line_uid"], state["cursor_line_uid"]), ("s2", "L3_aaaaaa", None))
        self.assertEqual(self.client.get("/api/games/g1/progress").json()["progress"]["line_uid"], "L3_aaaaaa")

        r = self.client.put("/api/reading/state", json={
            "game_id": "g1", "chapter_id": None, "scroll_line_uid": None,
            "scroll_line_ratio": 0.5, "scroll_top": None, "cursor_line_uid": None,
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.client.get("/api/reading/state/latest").json()["state"]["chapter_id"])

    def test_pin_order_persists_for_every_pinnable_kind(self):
        tree = self.client.get("/api/library/tree").json()["items"]
        self.assertTrue(all("pin_order" in item for item in tree))

        for gid in ("g1", "g2"):
            r = self.client.patch(f"/api/games/{gid}", json={"is_pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/pin-order", json={"kind": "game", "ids": ["g2", "g1"]})
        self.assertEqual(r.status_code, 200, r.text)
        tree = {item["id"]: item for item in self.client.get("/api/library/tree").json()["items"]}
        self.assertEqual((tree["g1"]["pin_order"], tree["g2"]["pin_order"]), (2, 1))

        for chapter_id in ("s1", "s2"):
            r = self.client.patch(f"/api/games/g1/chapters/{chapter_id}", json={"is_pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/pin-order", json={"kind": "chapter", "game_id": "g1", "ids": ["s2", "s1"]})
        self.assertEqual(r.status_code, 200, r.text)
        chapters = {item["id"]: item for item in self.client.get("/api/games/g1/chapters").json()["items"]}
        self.assertEqual((chapters["s1"]["pin_order"], chapters["s2"]["pin_order"]), (2, 1))

        for character_id in ("c1", "c2"):
            r = self.client.patch(f"/api/games/g1/characters/{character_id}", json={"is_pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/pin-order", json={"kind": "character", "game_id": "g1", "ids": ["c2", "c1"]})
        self.assertEqual(r.status_code, 200, r.text)
        characters = {item["id"]: item for item in self.client.get("/api/games/g1/characters").json()["items"]}
        self.assertEqual((characters["c1"]["pin_order"], characters["c2"]["pin_order"]), (2, 1))

        r = self.client.post("/api/custom-scenes", json={
            "game_id": "g2", "name": "第二场景", "start_line_uid": "L1_bbbbbb",
            "end_line_uid": "L2_bbbbbb", "end_scope": "scene",
        })
        self.assertEqual(r.status_code, 200, r.text)
        second_scene = r.json()["id"]
        for scene_id in (self.scene_id, second_scene):
            r = self.client.patch(f"/api/custom-scenes/{scene_id}", json={"pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/pin-order", json={"kind": "scene", "ids": [second_scene, self.scene_id]})
        self.assertEqual(r.status_code, 200, r.text)
        rail_scenes = self.client.get("/api/library/rail/scenes?limit=40").json()["items"]
        self.assertEqual([item["id"] for item in rail_scenes if item["pinned"]][:2], [second_scene, self.scene_id])
        self.assertEqual((rail_scenes[0]["pin_order"], rail_scenes[1]["pin_order"]), (1, 2))

        bookmark_ids = [item["id"] for item in self.client.get("/api/bookmarks?limit=40").json()["items"]]
        for bookmark_id in bookmark_ids:
            r = self.client.patch(f"/api/bookmarks/{bookmark_id}", json={"pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
        reordered = list(reversed(bookmark_ids))
        r = self.client.put("/api/pin-order", json={"kind": "bookmark", "ids": reordered})
        self.assertEqual(r.status_code, 200, r.text)
        rail_bookmarks = self.client.get("/api/library/rail/bookmarks?limit=40").json()["items"]
        self.assertEqual([item["id"] for item in rail_bookmarks if item["pinned"]], reordered)
        self.assertEqual((rail_bookmarks[0]["pin_order"], rail_bookmarks[1]["pin_order"]), (1, 2))

        self.assertEqual(self.client.put("/api/pin-order", json={"kind": "game", "ids": ["missing"]}).status_code, 422)
        self.assertEqual(self.client.put("/api/pin-order", json={
            "kind": "chapter", "game_id": "g2", "ids": ["s1"],
        }).status_code, 422)
        self.assertEqual(self.client.put("/api/pin-order", json={"kind": "game", "ids": ["g1", "g1"]}).status_code, 422)

    def test_character_lines_keyword_search(self):
        url = "/api/games/g1/characters/c1/lines"
        r = self.client.get(url, params={"q": "星光", "limit": 1, "offset": 0})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["total"], 2)
        self.assertEqual([x["line_uid"] for x in body["items"]], ["L1_aaaaaa"])
        r = self.client.get(url, params={"q": "星光", "limit": 1, "offset": 1})
        self.assertEqual([x["line_uid"] for x in r.json()["items"]], ["L3_aaaaaa"])
        self.assertEqual(self.client.get(url, params={"q": "不存在的词"}).json()["total"], 0)
        self.assertEqual(self.client.get(url, params={"q": "%"}).json()["total"], 0)
        self.assertEqual(self.client.get(url).json()["total"], 2)

    def test_hidden_lines_roundtrip_and_statistics(self):
        tree_before = {item["id"]: item for item in self.client.get("/api/library/tree").json()["items"]}
        chapters_before = {item["id"]: item for item in self.client.get("/api/games/g1/chapters").json()["items"]}
        chars_before = {item["id"]: item for item in self.client.get("/api/games/g1/characters").json()["items"]}
        analysis_before = self.client.get("/api/analysis?game_id=g1&scope_type=game&buckets=5").json()

        search = self.client.get("/api/reader/search", params={"game_id": "g1", "q": "星光照耀", "search_by": "text"})
        self.assertEqual(search.status_code, 200, search.text)
        self.assertEqual(search.json()["total"], 1)

        r = self.client.post("/api/hidden-lines", json={
            "game_id": "g1", "line_uids": ["L1_aaaaaa"], "hidden": True,
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["changed"], 1)
        blocks = self.client.get("/api/games/g1/hidden-lines?chapter_id=s1").json()
        self.assertEqual(blocks["count"], 1)
        self.assertEqual(blocks["blocks"][0]["line_uids"], ["L1_aaaaaa"])

        window = self.client.get("/api/games/g1/lines/window?scene_id=s1").json()
        self.assertEqual(window["hidden_total"], 1)
        hidden = {item["line_uid"]: item["hidden"] for item in window["items"]}
        self.assertTrue(hidden["L1_aaaaaa"])
        self.assertFalse(hidden.get("L2_aaaaaa", False))

        self.assertEqual(self.client.get("/api/reader/search", params={
            "game_id": "g1", "q": "星光照耀", "search_by": "text",
        }).json()["total"], 0)
        self.assertEqual(self.client.get("/api/search", params={
            "game_id": "g1", "q": "星光照耀", "mode": "text",
        }).json()["total"], 0)
        self.assertEqual(self.client.get("/api/games/g1/characters/c1/lines").json()["total"], 1)

        analysis = self.client.get("/api/analysis?game_id=g1&scope_type=game&buckets=5").json()
        self.assertEqual(analysis["totals"]["lines"], analysis_before["totals"]["lines"] - 1)
        self.assertEqual(analysis["totals"]["hidden_count"], 1)
        chapter_analysis = self.client.get(
            "/api/analysis?game_id=g1&scope_type=chapters&scope_id=s1,s2&buckets=5"
        ).json()
        self.assertEqual(chapter_analysis["totals"]["hidden_count"], 1)

        chars = {item["id"]: item for item in self.client.get("/api/games/g1/characters").json()["items"]}
        self.assertEqual(chars["c1"]["line_count"], chars_before["c1"]["line_count"] - 1)
        self.assertLess(chars["c1"]["char_count"], chars_before["c1"]["char_count"])
        chapters = {item["id"]: item for item in self.client.get("/api/games/g1/chapters").json()["items"]}
        self.assertEqual(chapters["s1"]["line_count"], chapters_before["s1"]["line_count"] - 1)
        tree = {item["id"]: item for item in self.client.get("/api/library/tree").json()["items"]}
        self.assertEqual(tree["g1"]["line_count"], tree_before["g1"]["line_count"] - 1)

        # Unhide by block and ensure the statistics/cache revision recovers.
        uids = blocks["blocks"][0]["line_uids"]
        r = self.client.post("/api/hidden-lines", json={"game_id": "g1", "line_uids": uids, "hidden": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.client.get("/api/games/g1/hidden-lines?chapter_id=s1").json()["count"], 0)
        self.assertEqual(self.client.get("/api/reader/search", params={
            "game_id": "g1", "q": "星光照耀", "search_by": "text",
        }).json()["total"], 1)
        after = self.client.get("/api/analysis?game_id=g1&scope_type=game&buckets=5").json()
        self.assertEqual(after["totals"]["lines"], analysis_before["totals"]["lines"])
        self.assertEqual(after["totals"]["hidden_count"], 0)

        # Contiguous lines form one block; show-all restores the whole work.
        r = self.client.post("/api/hidden-lines", json={
            "game_id": "g1", "line_uids": ["L1_aaaaaa", "L2_aaaaaa"], "hidden": True,
        })
        self.assertEqual(r.status_code, 200, r.text)
        blocks = self.client.get("/api/games/g1/hidden-lines?chapter_id=s1").json()
        self.assertEqual(blocks["count"], 2)
        self.assertEqual(len(blocks["blocks"]), 1)
        self.assertEqual(blocks["blocks"][0]["line_uids"], ["L1_aaaaaa", "L2_aaaaaa"])
        r = self.client.post("/api/hidden-lines/show-all", json={"game_id": "g1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["shown"], 2)
        self.assertEqual(self.client.get("/api/games/g1/hidden-lines?chapter_id=s1").json()["count"], 0)

        self.assertEqual(self.client.post("/api/hidden-lines", json={
            "game_id": "g1", "line_uids": ["not-a-line"], "hidden": True,
        }).status_code, 422)

    def test_hidden_lines_work_database_layout(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client = TestClient(app2)
        self.assertEqual(app2.state.startup_info["errors"], [])
        r = client.post("/api/hidden-lines", json={
            "game_id": "g1", "line_uids": ["L1_aaaaaa"], "hidden": True,
        })
        self.assertEqual(r.status_code, 200, r.text)
        window = client.get("/api/games/g1/lines/window?scene_id=s1").json()
        self.assertEqual(window["hidden_total"], 1)
        self.assertTrue(next(x for x in window["items"] if x["line_uid"] == "L1_aaaaaa")["hidden"])
        self.assertEqual(client.get("/api/reader/search", params={
            "game_id": "g1", "q": "星光照耀", "search_by": "text",
        }).json()["total"], 0)
        analysis = client.get("/api/analysis?game_id=g1&scope_type=game&buckets=5").json()
        self.assertEqual(analysis["totals"]["hidden_count"], 1)
        self.assertEqual(client.get("/api/games/g1/characters/c1/lines").json()["total"], 1)
        r = client.post("/api/hidden-lines/show-all", json={"game_id": "g1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["shown"], 1)
        self.assertEqual(client.get("/api/reader/search", params={
            "game_id": "g1", "q": "星光照耀", "search_by": "text",
        }).json()["total"], 1)
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO chapter_progress(game_id,scene_id,line_uid,updated_at) VALUES (?,?,?,?)",
                ("g2", "t1", "ghost-old-line", "2026-01-01T00:00:00.000Z"),
            )
            conn.execute("INSERT OR IGNORE INTO hidden_lines(line_uid) VALUES (?)", ("ghost-old-hidden",))
            conn.commit()
        finally:
            conn.close()
        from mujian.server.reader_maintenance import cleanup_stale_reader_data
        store = LibraryStore.open(self.db, self.library)
        try:
            removed = cleanup_stale_reader_data(store)
            store.commit()
        finally:
            store.close()
        self.assertEqual(removed["chapter_progress"], 1)
        self.assertEqual(removed["hidden_lines"], 1)

    def test_cleanup_removes_stale_progress_and_hidden_refs(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO chapter_progress(game_id,scene_id,line_uid,updated_at) VALUES (?,?,?,?)",
                ("g2", "t1", "ghost-old-line", "2026-01-01T00:00:00.000Z"),
            )
            conn.execute(
                "INSERT OR REPLACE INTO reading_progress(game_id,line_uid,updated_at) VALUES (?,?,?)",
                ("g2", "ghost-old-reading", "2026-01-01T00:00:00.000Z"),
            )
            conn.executemany("INSERT OR IGNORE INTO hidden_lines(line_uid) VALUES (?)", [("ghost-old-hidden",), ("L1_aaaaaa",)])
            conn.commit()
        finally:
            conn.close()
        from mujian.server.reader_maintenance import cleanup_stale_reader_data
        store = LibraryStore.open(self.db, self.library)
        try:
            removed = cleanup_stale_reader_data(store)
            store.commit()
        finally:
            store.close()
        self.assertEqual(removed["chapter_progress"], 1)
        self.assertEqual(removed["reading_progress"], 1)
        self.assertEqual(removed["hidden_lines"], 1)
        conn = sqlite3.connect(self.db)
        try:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM chapter_progress WHERE game_id='g2' AND line_uid='ghost-old-line'"
            ).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM reading_progress WHERE game_id='g2' AND line_uid='ghost-old-reading'"
            ).fetchone())
            self.assertEqual([r[0] for r in conn.execute("SELECT line_uid FROM hidden_lines ORDER BY line_uid")], ["L1_aaaaaa"])
        finally:
            conn.close()

    def test_analysis_cache_revision_and_chapter_inputs(self):
        url = "/api/analysis?game_id=g1&scope_type=game&buckets=5"
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["cache_hit"])
        self.assertTrue(self.client.get(url).json()["cache_hit"])
        r = self.client.patch("/api/lines/L1_aaaaaa/text", json={"text": "更新后的星光照耀山谷"})
        self.assertEqual(r.status_code, 200, r.text)
        changed = self.client.get(url)
        self.assertFalse(changed.json()["cache_hit"])
        self.assertNotEqual(changed.json()["totals"]["chars"], first.json()["totals"]["chars"])

        url = "/api/analysis?game_id=g1&scope_type=chapters&scope_id=s1,s2&buckets=5"
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute(
                "SELECT scene_id,content_revision FROM analysis_chapter_inputs WHERE game_id=? ORDER BY scene_id",
                ("g1",),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual([row[0] for row in rows], ["s1", "s2"])

    def _snapshot(self, client: TestClient) -> dict:
        calls = {
            "health": ("get", "/api/health", None),
            "games": ("get", "/api/games", None),
            "tree": ("get", "/api/library/tree", None),
            "overview": ("get", "/api/overview", None),
            "detail": ("get", "/api/games/g1", None),
            "chapters": ("get", "/api/games/g1/chapters", None),
            "lines": ("get", "/api/games/g1/lines?limit=10", None),
            "window": ("get", "/api/games/g1/lines/window?scene_id=s1&limit=10", None),
            "markers": ("get", "/api/games/g1/chapters/s1/scene-markers", None),
            "line": ("get", "/api/lines/L1_aaaaaa", None),
            "characters": ("get", "/api/games/g1/characters", None),
            "characters_no_special": ("get", "/api/games/g1/characters?include_special=false", None),
            "character_lines": ("get", "/api/games/g1/characters/c1/lines", None),
            "review": ("get", "/api/games/g1/review", None),
            "progress": ("get", "/api/games/g1/progress", None),
            "reader_search": ("get", "/api/reader/search?game_id=g1&q=星光&search_by=text", None),
            "reader_search_char": ("get", "/api/reader/search?game_id=g1&q=主角&search_by=character", None),
            "search_global": ("get", "/api/search?q=星光&page_size=2", None),
            "search_global_page2": ("get", "/api/search?q=星光&page_size=2&page=2", None),
            "search_game": ("get", "/api/search?q=星光&game_id=g2", None),
            "search_tag": ("get", "/api/search?bookmark_tag=星光", None),
            "search_custom": ("get", f"/api/search?custom_scene_id={self.scene_id}", None),
            "analysis": ("get", "/api/analysis?game_id=g1&scope_type=game&buckets=5", None),
            "analysis_scene": ("get", "/api/analysis?game_id=g1&scope_type=scene&scope_id=s1&buckets=3", None),
            "range": ("get", "/api/analysis/range-lines?game_id=g1&scope_type=scene&scope_id=s1&start_index=0&end_index=9", None),
            "chapter_bookmarks": ("get", "/api/games/g1/chapters/s1/bookmarked-lines", None),
            "bookmarks": ("get", "/api/bookmarks", None),
            "rail_bookmarks": ("get", "/api/library/rail/bookmarks?limit=10", None),
            "rail_scenes": ("get", "/api/library/rail/scenes?limit=10", None),
            "custom_scenes": ("get", "/api/custom-scenes", None),
            "custom_scene": ("get", f"/api/custom-scenes/{self.scene_id}", None),
            "custom_export": ("get", f"/api/custom-scenes/{self.scene_id}/export?format=txt", None),
            "bookmark_export": ("get", "/api/bookmarks/export?format=json", None),
            "history": ("get", "/api/search/history", None),
        }
        out = {}
        for name, (method, url, payload) in calls.items():
            response = getattr(client, method)(url) if payload is None else getattr(client, method)(url, json=payload)
            if name == "bookmark_export":
                exported = _norm(response.json())
                exported.pop("exported_at", None)
                out[name] = (response.status_code, exported)
            elif name == "history":
                data = _norm(response.json())
                for item in data.get("items", []):
                    item.pop("id", None)
                    item.pop("created_at", None)
                out[name] = (response.status_code, data)
            elif name.endswith("export"):
                out[name] = (response.status_code, response.text)
            else:
                out[name] = (response.status_code, _norm(response.json()))
        return out

    def test_activate_routes_reads_and_global_features(self):
        legacy = self._snapshot(self.client)
        result = activate_work_databases(self.db, self.library)
        self.assertTrue(result["activated"])
        self.assertEqual(result["removed_from_shared"]["lines"], 5)
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), WORK_LAYOUT)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM speaker_stats").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM analysis_cache").fetchone()[0], 0)
            # 轻量数据与用户状态仍在共享库。
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM custom_scenes").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reading_progress").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM characters").fetchone()[0], 6)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM line_directory").fetchone()[0], 5)
        finally:
            conn.close()
        self.assertTrue(is_work_database(work_database_path(self.library, "g1")))
        self.assertTrue(is_work_database(work_database_path(self.library, "g2")))
        work = sqlite3.connect(work_database_path(self.library, "g1"))
        try:
            self.assertEqual(work.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 3)
            self.assertEqual(work.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0], 3)
            tables = {r[0] for r in work.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("bookmarks", tables)
        finally:
            work.close()

        app2 = _make_app(self.base, self.data)
        self.assertEqual(app2.state.startup_info["errors"], [])
        client2 = TestClient(app2)
        current = self._snapshot(client2)
        for name in legacy:
            self.assertEqual(legacy[name], current[name], f"接口 {name} 在 v1/v2 下不一致")

        store = LibraryStore.open(self.db, self.library)
        try:
            self.assertTrue(store.work_enabled)
            wconn = store.for_game("g1")
            # 未限定的共享表会从 shared 附加库解析，跨库 JOIN 正常。
            rows = wconn.execute(
                "SELECT l.line_uid, c.canonical_name, b.note FROM lines l "
                "JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id "
                "LEFT JOIN bookmarks b ON b.line_uid=l.line_uid ORDER BY l.gidx"
            ).fetchall()
            self.assertEqual([r["line_uid"] for r in rows], ["L1_aaaaaa", "L2_aaaaaa", "L3_aaaaaa"])
            self.assertEqual(rows[0]["note"], "甲的书签")
            self.assertEqual(store.line_owner("L1_bbbbbb"), "g2")
            self.assertIs(store.for_game("g2"), store.for_game("g2"))
            self.assertIsNot(store.for_game("g1"), store.for_game("g2"))
        finally:
            store.close()

    def test_activate_failure_leaves_shared_database_untouched(self):
        conn = sqlite3.connect(self.db)
        before = {
            "lines": conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0],
            "fts": conn.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0],
            "stats": conn.execute("SELECT COUNT(*) FROM speaker_stats").fetchone()[0],
        }
        conn.close()
        from mujian.server import work_database as wd
        real = wd._copy_game
        calls = {"n": 0}

        def flaky(global_db, game_id, target):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real(global_db, game_id, target)

        with patch.object(wd, "_copy_game", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                activate_work_databases(self.db, self.library)
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), "shared-v1")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], before["lines"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0], before["fts"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM speaker_stats").fetchone()[0], before["stats"])
        finally:
            conn.close()
        # 激活失败后旧接口仍完全可用。
        self.assertEqual(self.client.get("/api/games/g1/lines").json()["total"], 3)

    def test_validate_detects_work_database_drift(self):
        results = migrate_all_work_databases(self.db, self.library)
        self.assertTrue(all("error" not in r for r in results))
        validated = validate_work_database(self.db, self.library, "g1")
        self.assertEqual(validated["lines"], 3)
        work = sqlite3.connect(work_database_path(self.library, "g1"))
        try:
            work.execute("DELETE FROM lines WHERE line_uid=?", ("L3_aaaaaa",))
            work.commit()
        finally:
            work.close()
        with self.assertRaises(ValueError):
            validate_work_database(self.db, self.library, "g1")

    def test_shared_database_rollback_merges_v2_edits(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)
        # v2 下修改正文（同时刷新 FTS）、改说话人、收藏、进度、自定义场景。
        r = client2.patch("/api/lines/L1_aaaaaa/text", json={"text": "改写后的星光山谷"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["changed"])
        r = client2.patch("/api/lines/L1_aaaaaa/review", json={"speaker_id": "c2", "note": "校对"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["line"]["speaker_id"], "c2")
        r = client2.post("/api/bookmarks", json={"line_uid": "L3_aaaaaa", "note": "新书签"})
        self.assertEqual(r.status_code, 200, r.text)
        r = client2.put("/api/games/g2/progress", json={"line_uid": "L2_bbbbbb"})
        self.assertEqual(r.status_code, 200, r.text)
        r = client2.get("/api/analysis?game_id=g1&scope_type=scene&scope_id=s1")
        self.assertEqual(r.status_code, 200, r.text)
        # 共享库里的旧重表在切换后被清空，直到回退才从工作库恢复。
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
        finally:
            conn.close()
        rolled = rollback_work_databases(self.db, self.library)
        self.assertTrue(rolled["rolled_back"])
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            self.assertEqual(storage_layout(conn), "shared-v1")
            row = conn.execute("SELECT text, speaker_id, kind FROM lines WHERE line_uid=?", ("L1_aaaaaa",)).fetchone()
            self.assertEqual(row["text"], "改写后的星光山谷")
            self.assertEqual(row["speaker_id"], "c2")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM custom_scenes").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reading_progress").fetchone()[0], 2)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM lines_fts WHERE lines_fts MATCH ?", ('"星光山谷"',)).fetchone()[0], 1
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0], 5)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM speaker_stats WHERE game_id='g1'").fetchone()[0],
                sqlite3.connect(work_database_path(self.library, "g1")).execute("SELECT COUNT(*) FROM speaker_stats").fetchone()[0],
            )
        finally:
            conn.close()
        # 回退后旧版应用看到同一份最新数据。
        app3 = _make_app(self.base, self.data)
        client3 = TestClient(app3)
        self.assertEqual(client3.get("/api/lines/L1_aaaaaa").json()["line"]["text"], "改写后的星光山谷")
        self.assertEqual(client3.get("/api/search?q=星光山谷").json()["total"], 1)
        # 回退后再激活：从回退后的共享库重建，编辑不丢失。
        again = activate_work_databases(self.db, self.library)
        self.assertTrue(again["activated"])
        store = LibraryStore.open(self.db, self.library)
        try:
            self.assertEqual(
                store.for_game("g1").execute("SELECT text FROM lines WHERE line_uid=?", ("L1_aaaaaa",)).fetchone()[0],
                "改写后的星光山谷",
            )
        finally:
            store.close()

    def test_v2_import_new_work_and_delete_or_chapter_sync(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)
        # 导入新作品：必须自动建立独立工作库，写入不落到共享重表。
        pkg = _write_package(
            self.base / "incoming", "g3", "新作品",
            [("L1_cccccc", "u1", "c1", "dialogue", 0, "导入后的星光")],
            [("u1", "新章", 0)],
        )
        r = client2.post("/api/library/import", json={"source_path": str(pkg)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["lines"], 1)
        self.assertTrue(is_work_database(work_database_path(self.library, "g3")))
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT game_id FROM line_directory WHERE line_uid=?", ("L1_cccccc",)).fetchone()[0], "g3")
        finally:
            conn.close()
        self.assertEqual(client2.get("/api/search?q=导入后的").json()["total"], 1)
        self.assertEqual(client2.get("/api/lines/L1_cccccc").json()["line"]["text"], "导入后的星光")
        r = client2.post("/api/custom-scenes", json={
            "game_id": "g3", "name": "新场景", "start_line_uid": "L1_cccccc", "end_scope": "game",
        })
        self.assertEqual(r.status_code, 200, r.text)
        # 删除章节：工作库台词、FTS、目录同步。
        r = client2.delete("/api/games/g1/chapters/s2")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["removed_lines"], 1)
        w1 = sqlite3.connect(work_database_path(self.library, "g1"))
        try:
            self.assertEqual(w1.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 2)
            self.assertEqual(w1.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0], 2)
        finally:
            w1.close()
        self.assertEqual(client2.get("/api/lines/L3_aaaaaa").status_code, 404)
        self.assertEqual(client2.get("/api/search?q=雨夜").json()["total"], 0)
        # 删除作品：独立工作库、包目录、目录表一起清理。
        r = client2.delete("/api/games/g3")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse((self.library / "g3").exists())
        self.assertFalse(work_database_path(self.library, "g3").exists())
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM line_directory WHERE game_id='g3'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM games WHERE id='g3'").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(client2.get("/api/lines/L1_cccccc").status_code, 404)

    def test_v2_export_excludes_work_database(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)
        target = self.base / "export-target"
        target.mkdir()
        r = client2.post("/api/games/g1/export", json={"target_dir": str(target)})
        self.assertEqual(r.status_code, 200, r.text)
        import zipfile
        with zipfile.ZipFile(r.json()["export_path"]) as zf:
            self.assertFalse(any("work.sqlite3" in name for name in zf.namelist()))

    def test_v2_write_endpoints_roundtrip(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)

        # 角色昵称 / 颜色 / 别名会写入共享库，并刷新工作库 FTS 的 speaker_search。
        r = client2.patch("/api/games/g1/characters/c1", json={
            "custom_name": "新主角名", "note": "备注", "color": "#112233", "is_pinned": True,
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["name"], "新主角名")
        r = client2.get("/api/search?game_id=g1&q=新主角名")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["total"], 2)
        self.assertTrue(all(x["line"]["speaker_id"] == "c1" for x in r.json()["results"]))
        r = client2.post("/api/games/g1/characters/c1/aliases", json={"alias": "阿甲"})
        self.assertEqual(r.status_code, 200, r.text)
        alias = next(a for a in r.json()["aliases"] if a["alias"] == "阿甲")
        self.assertEqual(client2.get("/api/search?game_id=g1&q=阿甲").json()["total"], 2)
        r = client2.delete(f"/api/games/g1/characters/c1/aliases/{alias['id']}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(any(a["alias"] == "阿甲" for a in r.json()["aliases"]))

        # 批量校对、单行审核与还原。
        r = client2.patch("/api/lines/L2_aaaaaa/review", json={"speaker_id": "c2", "kind": "narration", "note": "单行"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["line"]["kind"], "narration")
        self.assertEqual(r.json()["line"]["needs_review"], False)
        r = client2.post("/api/review/batch", json={
            "line_uids": ["L1_aaaaaa", "L2_aaaaaa"], "speaker_id": "c1", "kind": "dialogue", "note": "批量",
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["updated"], 2)
        self.assertEqual({x["speaker_id"] for x in r.json()["lines"]}, {"c1"})
        r = client2.get("/api/analysis?game_id=g1&scope_type=game&buckets=5")
        self.assertEqual(r.status_code, 200, r.text)
        stats = {x["character_id"]: x["line_count"] for x in r.json()["speakers"]}
        self.assertEqual(stats.get("c1"), 3)
        r = client2.delete("/api/lines/L2_aaaaaa/review")
        self.assertEqual(r.status_code, 200, r.text)
        # 还原会按标准包重新导入，但其它台词覆盖仍保留。
        restored = client2.get("/api/lines/L2_aaaaaa").json()["line"]
        self.assertEqual(restored["speaker_id"], "c2")
        self.assertEqual(restored["kind"], "dialogue")
        self.assertEqual(client2.get("/api/search?game_id=g1&q=新主角名").json()["total"], 2)

        # 书签备注/标签更新与删除。
        bm_items = client2.get("/api/bookmarks").json()["items"]
        bm = next(x for x in bm_items if x["line_uid"] == "L1_aaaaaa")
        r = client2.patch(f"/api/bookmarks/{bm['id']}", json={"note": "更新后的笔记", "tags": ["新标签"], "pinned": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["note"], "更新后的笔记")
        self.assertEqual(r.json()["tags"], ["新标签"])
        self.assertTrue(r.json()["pinned"])
        other = next(x for x in bm_items if x["line_uid"] == "L1_bbbbbb")
        self.assertEqual(client2.delete(f"/api/bookmarks/{other['id']}").status_code, 200)
        self.assertEqual(client2.get("/api/bookmarks").json()["total"], 1)

        # 自定义场景改名、改锚点与删除。
        r = client2.patch(f"/api/custom-scenes/{self.scene_id}", json={
            "name": "改名后的场景", "end_line_uid": "L2_aaaaaa", "end_scope": "scene",
        })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["name"], "改名后的场景")
        self.assertEqual(r.json()["line_count"], 1)
        r = client2.post(f"/api/custom-scenes/{self.scene_id}/duplicate")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(client2.delete(f"/api/custom-scenes/{self.scene_id}").status_code, 200)
        self.assertEqual(client2.get(f"/api/custom-scenes/{self.scene_id}").status_code, 404)

        # 章节改名（共享库 + 标准包）。
        r = client2.patch("/api/games/g1/chapters/s1", json={"name": "改名的第一章", "is_pinned": True})
        self.assertEqual(r.status_code, 200, r.text)
        chapters = client2.get("/api/games/g1/chapters").json()["items"]
        self.assertEqual(next(x for x in chapters if x["id"] == "s1")["name"], "改名的第一章")

        # 锚点恢复入口在 v2 下走全部作品工作库。
        r = client2.post("/api/rebind")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["bookmarks_ok"], 1)

        # 保存搜索。
        r = client2.post("/api/search/saved", json={"name": "星光", "params": {"q": "星光"}})
        self.assertEqual(r.status_code, 200, r.text)
        sid = r.json()["id"]
        self.assertTrue(any(x["id"] == sid for x in client2.get("/api/search/saved").json()["items"]))
        self.assertEqual(client2.delete(f"/api/search/saved/{sid}").status_code, 200)

    def test_startup_env_activation_and_v2_reimport(self):
        import os
        with patch.dict(os.environ, {"MUJIAN_WORK_DB": "1"}):
            app2 = _make_app(self.base, self.data)
        self.assertEqual(app2.state.startup_info["errors"], [])
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), WORK_LAYOUT)
        finally:
            conn.close()
        client2 = TestClient(app2)
        self.assertEqual(client2.get("/api/search?q=星光").json()["total"], 4)
        # 改标准包副本 → v2 布局下启动时仍会按缓存指纹发现变化并在工作库重导。
        pkg = self.library / "g1" / "textpack.jsonl"
        rows = read_jsonl(pkg)
        for row in rows:
            if row["line_uid"] == "L3_aaaaaa":
                row["text"] = "启动重导后的星光"
        write_jsonl(pkg, rows)
        app3 = _make_app(self.base, self.data)
        self.assertEqual(app3.state.startup_info["errors"], [])
        imported = app3.state.startup_info["import"]
        self.assertEqual([x["game_id"] for x in imported["imported"]], ["g1"])
        self.assertEqual(imported["skipped"], ["g2"])
        client3 = TestClient(app3)
        self.assertEqual(client3.get("/api/lines/L3_aaaaaa").json()["line"]["text"], "启动重导后的星光")
        self.assertEqual(client3.get("/api/search?q=启动重导后的").json()["total"], 1)
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertTrue(is_work_database(work_database_path(self.library, "g1")))

    def test_default_startup_activates_v2_and_rollback_opts_out(self):
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), "shared-v1")
        finally:
            conn.close()
        app_default = _make_app(self.base, self.data, "auto")
        self.assertEqual(app_default.state.startup_info["errors"], [])
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), WORK_LAYOUT)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertTrue(is_work_database(work_database_path(self.library, "g1")))
        client_default = TestClient(app_default)
        self.assertEqual(client_default.get("/api/search?q=星光").json()["total"], 4)
        self.assertEqual(client_default.get("/api/bookmarks").json()["total"], 2)

        # 回退会写持久 opt-out：之后不带开关的默认启动不会再次自动迁移。
        rolled = rollback_work_databases(self.db, self.library)
        self.assertTrue(rolled["rolled_back"])
        app_legacy = _make_app(self.base, self.data, "auto")
        self.assertEqual(app_legacy.state.startup_info["errors"], [])
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), "shared-v1")
        finally:
            conn.close()
        self.assertNotIn("work_db", app_legacy.state.startup_info)
        client_legacy = TestClient(app_legacy)
        self.assertEqual(client_legacy.get("/api/search?q=星光").json()["total"], 4)
        self.assertEqual(client_legacy.get("/api/lines/L1_aaaaaa").json()["line"]["text"], "星光照耀着山谷")

        # 显式强制开关可以越过 opt-out 重新激活 v2。
        app_force = _make_app(self.base, self.data, "1")
        self.assertEqual(app_force.state.startup_info["errors"], [])
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(storage_layout(conn), WORK_LAYOUT)
        finally:
            conn.close()

    def test_default_deferred_activation_gates_data_requests(self):
        import mujian.server.app as app_module
        from mujian.server.work_database import activate_work_databases as real_activate

        started = threading.Event()
        release = threading.Event()

        def slow_activate(db_path, library_root):
            started.set()
            if not release.wait(5):
                raise RuntimeError("测试未释放激活")
            return real_activate(db_path, library_root)

        with patch.object(app_module, "activate_work_databases", side_effect=slow_activate), patch.dict(
            os.environ,
            {"MUJIAN_WORK_DB": "auto", "MUJIAN_DEFER_STARTUP": "1", "MUJIAN_DEFER_STARTUP_DELAY": "0.05"},
        ):
            app = create_app(
                data_dir=self.data, dist_dir=self.base / "empty-dist", auto_import=True,
                web_dir=ROOT / "src" / "mujian" / "web_dist", defer_startup=True,
            )
            self.assertEqual(app.state.startup_info["phase"], "queued")
            self.assertTrue(started.wait(3))
            try:
                # health 绕过迁移闸门，窗口/就绪检查不会被长时间迁移卡住。
                health_result = {}
                health_thread = threading.Thread(target=lambda: health_result.setdefault("r", TestClient(app).get("/api/health")))
                health_thread.start()
                health_thread.join(1.5)
                self.assertFalse(health_thread.is_alive())
                self.assertEqual(health_result["r"].status_code, 200)
                # 数据请求在独占迁移期间等待，不会读写旧共享库。
                tree_result = {}
                tree_thread = threading.Thread(target=lambda: tree_result.setdefault("r", TestClient(app).get("/api/library/tree")))
                tree_thread.start()
                time.sleep(0.2)
                self.assertTrue(tree_thread.is_alive())
                self.assertEqual(app.state.work_switch_gate._blocked, True)
            finally:
                release.set()
            tree_thread.join(10)
            self.assertFalse(tree_thread.is_alive())
            self.assertEqual(tree_result["r"].status_code, 200)
            deadline = time.time() + 5
            while app.state.startup_info["phase"] != "done" and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(app.state.startup_info["phase"], "done")
            self.assertEqual(app.state.startup_info["errors"], [])
            conn = sqlite3.connect(self.db)
            try:
                self.assertEqual(storage_layout(conn), WORK_LAYOUT)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 0)
            finally:
                conn.close()

    def test_switch_gate_waits_for_active_readers(self):
        from mujian.server.store import SwitchGate

        gate = SwitchGate()
        gate.enter()
        entered = threading.Event()
        release = threading.Event()

        def writer():
            with gate.exclusive():
                entered.set()
                release.wait(2)

        def waiter():
            gate.enter()
            gate.leave()

        writer_thread = threading.Thread(target=writer)
        writer_thread.start()
        deadline = time.time() + 2
        while not gate._blocked and time.time() < deadline:
            time.sleep(0.005)
        self.assertTrue(gate._blocked)
        self.assertFalse(entered.is_set())
        waited = threading.Event()
        waiter_thread = threading.Thread(target=lambda: (waiter(), waited.set()))
        waiter_thread.start()
        time.sleep(0.05)
        self.assertFalse(waited.is_set())
        gate.leave()
        self.assertTrue(entered.wait(2))
        self.assertFalse(waited.is_set())
        release.set()
        writer_thread.join(2)
        self.assertFalse(writer_thread.is_alive())
        self.assertTrue(waited.wait(2))
        waiter_thread.join(2)

    def test_cached_scene_and_bookmark_reads_do_not_open_work_databases_when_warm(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)
        # 去掉进度行后，/api/overview 的 get_games 快路径也不需要打开工作库。
        store = LibraryStore.open(self.db, self.library)
        try:
            store.shared.execute("DELETE FROM reading_progress")
            store.shared.commit()
        finally:
            store.close()
        urls = [
            "/api/library/rail/scenes?limit=40",
            "/api/library/rail/bookmarks?limit=40",
            "/api/custom-scenes",
            "/api/bookmarks",
            "/api/overview",
        ]
        for url in urls:
            self.assertEqual(client2.get(url).status_code, 200, url)
        with patch.object(LibraryStore, "for_game", side_effect=AssertionError("热路径不应打开工作库")):
            for url in urls + [
                "/api/library/rail/scenes?q=星光&sort=name-asc",
                "/api/library/rail/bookmarks?q=书签&sort=name-asc",
                "/api/custom-scenes?limit=1",
                "/api/bookmarks?limit=1",
            ]:
                res = client2.get(url)
                self.assertEqual(res.status_code, 200, f"{url}: {res.text[:300]}")
        limited = client2.get("/api/bookmarks?limit=1").json()
        self.assertEqual(len(limited["items"]), 1)
        self.assertEqual(limited["total"], 2)
        self.assertEqual(len(client2.get("/api/custom-scenes?limit=1").json()["items"]), 1)

    def test_text_edit_invalidates_cached_scene_and_bookmark_views(self):
        activate_work_databases(self.db, self.library)
        app2 = _make_app(self.base, self.data)
        client2 = TestClient(app2)
        # 预热两层共享索引。
        for url in ("/api/custom-scenes", "/api/bookmarks", "/api/library/rail/scenes?limit=40", "/api/library/rail/bookmarks?limit=40"):
            self.assertEqual(client2.get(url).status_code, 200, url)
        new_text = "缓存刷新后的星光文本"
        r = client2.patch("/api/lines/L1_aaaaaa/text", json={"text": new_text})
        self.assertEqual(r.status_code, 200, r.text)
        scene = next(x for x in client2.get("/api/custom-scenes").json()["items"] if x["id"] == self.scene_id)
        self.assertEqual(scene["range"]["start_line"]["text"], new_text)
        self.assertEqual(scene["valid"], True)
        bm = next(x for x in client2.get("/api/bookmarks").json()["items"] if x["line_uid"] == "L1_aaaaaa")
        self.assertEqual(bm["line"]["text"], new_text)
        rail_bm = next(x for x in client2.get("/api/library/rail/bookmarks?limit=40").json()["items"] if x["line_uid"] == "L1_aaaaaa")
        self.assertEqual(rail_bm["line"]["text"], new_text)
        # 新增收藏后场景的 bookmark_count 来自共享快照，也应立即反映。
        r = client2.post("/api/bookmarks", json={"line_uid": "L2_aaaaaa"})
        self.assertEqual(r.status_code, 200, r.text)
        scene2 = next(x for x in client2.get("/api/custom-scenes").json()["items"] if x["id"] == self.scene_id)
        self.assertEqual(scene2["bookmark_count"], 2)
        # 改场景锚点后下一次缓存读取必须拿到新的范围（不走旧的工作库旧值）。
        r = client2.patch(f"/api/custom-scenes/{self.scene_id}", json={"end_line_uid": "L2_aaaaaa", "end_scope": "scene"})
        self.assertEqual(r.status_code, 200, r.text)
        scene3 = next(x for x in client2.get("/api/custom-scenes").json()["items"] if x["id"] == self.scene_id)
        self.assertEqual(scene3["line_count"], 1)
        self.assertEqual(scene3["range"]["end_gidx"], 0)
        rail_scene = next(x for x in client2.get("/api/library/rail/scenes?limit=40").json()["items"] if x["id"] == self.scene_id)
        self.assertEqual(rail_scene["end_gidx"], 0)
        self.assertEqual(rail_scene["line_count"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
