"""存储优化回归：库内 JSONL 压缩、raw_context 规范化与导出兼容性。"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient

from mujian.package_files import compress_jsonl, filter_jsonl_by_scene, read_jsonl, resolve_jsonl_path, write_jsonl
from mujian.package_validator import validate_package_dir
from mujian.server.app import create_app
from mujian.server.storage_optimize import COMPACT_STORAGE_FLAG, PACKAGE_GZIP_FLAG, RAW_CONTEXT_FLAG

RAW_LINES = ["RAW-A", "", "RAW-C", "RAW-D"]
RAW_CONTEXT = [{"line_no": i, "text": text} for i, text in enumerate(RAW_LINES, 1)]
LINES = [
    {"line_uid": "L1_aaaaaa", "scene_id": "s1", "speaker_id": "c1", "kind": "dialogue", "gidx": 0,
     "order_in_scene": 0, "order_in_file": 0, "text": "第一句星光", "raw_text": "RAW-A",
     "char_count": 5, "sentence_count": 1, "needs_review": False,
     "source_path": "raw.txt", "source_line_start": 1, "source_line_end": 1, "raw_context": RAW_CONTEXT},
    {"line_uid": "L2_bbbbbb", "scene_id": "s1", "speaker_id": "c1", "kind": "dialogue", "gidx": 1,
     "order_in_scene": 1, "order_in_file": 1, "text": "第二句星光", "raw_text": "",
     "char_count": 5, "sentence_count": 1, "needs_review": False,
     "source_path": "raw.txt", "source_line_start": 2, "source_line_end": 2, "raw_context": RAW_CONTEXT},
    {"line_uid": "L3_cccccc", "scene_id": "s2", "speaker_id": "c1", "kind": "narration", "gidx": 2,
     "order_in_scene": 0, "order_in_file": 2, "text": "第三句星光", "raw_text": "RAW-D",
     "char_count": 5, "sentence_count": 1, "needs_review": False,
     "source_path": "raw.txt", "source_line_start": 4, "source_line_end": 4, "raw_context": RAW_CONTEXT},
]


def _write_package(
    root: Path, gid: str, display_name: str,
    uid_map: dict | None = None, scene_map: dict | None = None,
) -> Path:
    p = root / gid
    p.mkdir(parents=True)
    route_id = f"r_{gid}"
    lines = [{**line, "game_id": gid, "route_id": route_id} for line in LINES]
    if uid_map:
        for line in lines:
            line["line_uid"] = uid_map.get(line["line_uid"], line["line_uid"])
    if scene_map:
        for line in lines:
            line["scene_id"] = scene_map.get(line["scene_id"], line["scene_id"])
    scenes = []
    for sid, name, order, uid in (
        ("s1", "第一章", 0, "L1_aaaaaa"), ("s2", "第二章", 1, "L3_cccccc"),
    ):
        actual_sid = (scene_map or {}).get(sid, sid)
        own = [line for line in lines if line["scene_id"] == actual_sid]
        scenes.append({
            "id": actual_sid, "game_id": gid, "route_id": route_id, "name": name, "order": order,
            "source_path": "raw.txt", "line_count": len(own), "char_count": sum(x["char_count"] for x in own),
            "first_gidx": own[0]["gidx"], "last_gidx": own[-1]["gidx"],
            "first_line_uid": own[0]["line_uid"], "last_line_uid": own[-1]["line_uid"],
        })
    chars = [{"id": "c1", "game_id": gid, "canonical_name": "主角", "color": "#334455"}]
    manifest = {
        "format": "mujian.textpack", "format_version": 3,
        "game": {"id": gid, "display_name": display_name, "slug": gid, "dir_path": str(p)},
        "counts": {"lines": len(lines), "chars": sum(x["char_count"] for x in lines),
                   "scenes": len(scenes), "characters": len(chars)},
    }
    (p / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (p / "characters.json").write_text(json.dumps({"characters": chars}, ensure_ascii=False), encoding="utf-8")
    (p / "scenes.json").write_text(json.dumps({
        "routes": [{"id": route_id, "game_id": gid, "name": "主线", "order": 0}], "scenes": scenes,
    }, ensure_ascii=False), encoding="utf-8")
    (p / "textpack.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8",
    )
    (p / "line_uid_map.jsonl").write_text(
        "\n".join(json.dumps({"line_uid": x["line_uid"], "text_hash": f"h{x['gidx']}"}, ensure_ascii=False)
                  for x in lines) + "\n", encoding="utf-8",
    )
    return p


def _make_app(base: Path, data: Path):
    return create_app(
        data_dir=data, dist_dir=base / "empty-dist",
        web_dir=ROOT / "src" / "mujian" / "web_dist",
    )


class StorageOptimizationTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self._td.name)
        self.data = self.base / "data"
        self.library = self.data / "library"
        self.gid = "g_opt"
        self.pkg = _write_package(self.library, self.gid, "存储优化测试")

    def tearDown(self):
        self._td.cleanup()

    def test_filter_jsonl_by_scene_works_on_plain_and_gzip(self):
        target = self.base / "filter-case.jsonl"
        records = [
            {"scene_id": "s1", "text": "keep", "needs_review": True},
            {"scene_id": "s2", "text": "drop 1", "needs_review": False},
            {"scene_id": "s1", "text": "keep 2", "needs_review": False},
            {"scene_id": "s2", "text": "drop 2", "needs_review": True},
        ]
        write_jsonl(target, records)
        kept, removed, review = filter_jsonl_by_scene(target, "s2")
        self.assertEqual((kept, removed, review), (2, 2, 1))
        self.assertEqual(read_jsonl(target), [records[0], records[2]])
        compress_jsonl(target)
        kept, removed, review = filter_jsonl_by_scene(target, "s1")
        self.assertEqual((kept, removed, review), (0, 2, 0))
        self.assertEqual(read_jsonl(target), [])

    def test_startup_compacts_existing_v1_library_and_preserves_api_and_export(self):
        app = _make_app(self.base, self.data)
        self.assertEqual(app.state.startup_info["errors"], [], app.state.startup_info)
        conn = sqlite3.connect(self.data / "mujian.sqlite3")
        try:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='storage_layout'").fetchone()[0], "work-v2")
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key=?", (PACKAGE_GZIP_FLAG,)).fetchone()[0], "1")
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key=?", (RAW_CONTEXT_FLAG,)).fetchone()[0], "1")
            canonical = conn.execute("SELECT source_path, line_max FROM line_raw_context_files WHERE game_id=?", (self.gid,)).fetchall()
            self.assertEqual(canonical, [("raw.txt", 4)])
        finally:
            conn.close()
        work = sqlite3.connect(self.library / self.gid / "work.sqlite3")
        try:
            self.assertEqual(work.execute("SELECT DISTINCT raw_context FROM lines").fetchall(), [("[]",)])
        finally:
            work.close()

        # 库内是压缩 JSONL，标准包校验仍然通过。
        self.assertTrue((self.pkg / "textpack.jsonl.gz").is_file())
        self.assertFalse((self.pkg / "textpack.jsonl").exists())
        self.assertTrue((self.pkg / "line_uid_map.jsonl.gz").is_file())
        self.assertFalse((self.pkg / "line_uid_map.jsonl").exists())
        self.assertEqual(validate_package_dir(self.pkg), [])

        client = TestClient(app)
        detail = client.get("/api/lines/L1_aaaaaa").json()["line"]
        self.assertEqual(detail["raw_context"], RAW_CONTEXT)
        listing = client.get(f"/api/games/{self.gid}/lines?limit=10").json()["items"]
        self.assertTrue(all(item["raw_context"] == [] for item in listing))

        # 导出必须仍然产生明文标准包。
        target = self.base / "export-target"
        target.mkdir()
        r = client.post(f"/api/games/{self.gid}/export", json={"target_dir": str(target)})
        self.assertEqual(r.status_code, 200, r.text)
        with zipfile.ZipFile(r.json()["export_path"]) as zf:
            names = zf.namelist()
            self.assertFalse(any(n.endswith(".gz") for n in names))
            tp = next(n for n in names if n.endswith("textpack.jsonl"))
            exported = [json.loads(x) for x in zf.read(tp).decode("utf-8").splitlines() if x.strip()]
            self.assertEqual([x["raw_context"] for x in exported], [RAW_CONTEXT] * 3)
            self.assertTrue(any(n.endswith("line_uid_map.jsonl") for n in names))

        # 重启不应因为压缩改变了文件指纹而重导。
        app2 = _make_app(self.base, self.data)
        self.assertEqual(app2.state.startup_info["errors"], [])
        imported = app2.state.startup_info["import"]
        self.assertEqual([x["game_id"] for x in imported["imported"]], [])
        self.assertEqual(imported["skipped"], [self.gid])
        client2 = TestClient(app2)

        # 改正文后仍是压缩格式，raw_context 与详情重建不受影响。
        r = client2.patch("/api/lines/L1_aaaaaa/text", json={"text": "改写后的星光"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue((self.pkg / "textpack.jsonl.gz").is_file())
        self.assertFalse((self.pkg / "textpack.jsonl").exists())
        rows = read_jsonl(self.pkg / "textpack.jsonl")
        self.assertEqual(next(x for x in rows if x["line_uid"] == "L1_aaaaaa")["text"], "改写后的星光")
        self.assertEqual(next(x for x in rows if x["line_uid"] == "L1_aaaaaa")["raw_context"], RAW_CONTEXT)
        self.assertEqual(client2.get("/api/lines/L1_aaaaaa").json()["line"]["raw_context"], RAW_CONTEXT)

        # 删除章节也要维持压缩存储、明文导出和原文上下文。
        r = client2.delete(f"/api/games/{self.gid}/chapters/s2")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue((self.pkg / "textpack.jsonl.gz").is_file())
        self.assertFalse((self.pkg / "textpack.jsonl").exists())
        self.assertEqual(client2.get("/api/lines/L1_aaaaaa").json()["line"]["raw_context"], RAW_CONTEXT)
        self.assertTrue(resolve_jsonl_path(self.pkg / "line_uid_map.jsonl").name.endswith(".gz"))
        self.assertEqual(validate_package_dir(self.pkg), [])

        # 在已有 v2 库中导入新作品：走 work-mode 新写入路径，直接生成压缩包与规范化上下文。
        external = self.base / "external"
        gid2 = "g_opt2"
        new_uids = {"L1_aaaaaa": "L1_dddddd", "L2_bbbbbb": "L2_eeeeee", "L3_cccccc": "L3_ffffff"}
        _write_package(
            external, gid2, "新增作品", uid_map=new_uids,
            scene_map={"s1": "s1_new", "s2": "s2_new"},
        )
        r = client2.post("/api/library/import", json={"source_path": str(external / gid2)})
        self.assertEqual(r.status_code, 200, r.text)
        pkg2 = self.library / gid2
        self.assertTrue((pkg2 / "textpack.jsonl.gz").is_file())
        self.assertFalse((pkg2 / "textpack.jsonl").exists())
        self.assertTrue((pkg2 / "line_uid_map.jsonl.gz").is_file())
        detail2 = client2.get("/api/lines/L1_dddddd").json()
        self.assertEqual(detail2["line"]["raw_context"], RAW_CONTEXT)

    def test_compact_storage_migrates_old_directory_and_zlib_analysis_cache(self):
        app = _make_app(self.base, self.data)
        self.assertEqual(app.state.startup_info["errors"], [])
        shared = sqlite3.connect(self.data / "mujian.sqlite3")
        try:
            self.assertEqual(shared.execute("SELECT value FROM meta WHERE key=?", (COMPACT_STORAGE_FLAG,)).fetchone()[0], "1")
            directory = shared.execute("SELECT sql FROM sqlite_master WHERE name='line_directory'").fetchone()[0]
            self.assertIn("WITHOUT ROWID", directory.upper())
            self.assertEqual(shared.execute("SELECT count(*) FROM sqlite_master WHERE name='idx_line_directory_game'").fetchone()[0], 0)
            rows = shared.execute("SELECT line_uid,game_id FROM line_directory").fetchall()
            shared.execute("DROP TABLE line_directory")
            shared.execute("CREATE TABLE line_directory (line_uid TEXT PRIMARY KEY, game_id TEXT NOT NULL)")
            shared.executemany("INSERT INTO line_directory(line_uid,game_id) VALUES (?,?)", rows)
            shared.execute("CREATE INDEX idx_line_directory_game ON line_directory(game_id)")
            shared.execute("DELETE FROM meta WHERE key=?", (COMPACT_STORAGE_FLAG,))
            shared.commit()
        finally:
            shared.close()
        work = sqlite3.connect(self.library / self.gid / "work.sqlite3")
        try:
            work.execute("ALTER TABLE lines ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            work.execute("DROP INDEX idx_lines_game_gidx")
            work.execute("DROP INDEX idx_lines_speaker")
            work.execute("DROP INDEX idx_lines_review")
            work.execute("CREATE INDEX idx_lines_game_gidx ON lines(game_id, gidx)")
            work.execute("CREATE INDEX idx_lines_speaker ON lines(game_id, speaker_id, gidx)")
            work.execute("CREATE INDEX idx_lines_review ON lines(game_id, needs_review, gidx)")
            work.execute(
                "INSERT INTO analysis_cache(cache_key,fingerprint,payload,updated_at) VALUES (?,?,?,?)",
                ("old-v3", "f", '{"old": true}', "2026-01-01"),
            )
            work.commit()
        finally:
            work.close()

        app2 = _make_app(self.base, self.data)
        self.assertEqual(app2.state.startup_info["errors"], [])
        shared = sqlite3.connect(self.data / "mujian.sqlite3")
        try:
            self.assertEqual(shared.execute("SELECT count(*) FROM line_directory").fetchone()[0], len(rows))
            directory = shared.execute("SELECT sql FROM sqlite_master WHERE name='line_directory'").fetchone()[0]
            self.assertIn("WITHOUT ROWID", directory.upper())
            self.assertEqual(shared.execute("SELECT count(*) FROM sqlite_master WHERE name='idx_line_directory_game'").fetchone()[0], 0)
        finally:
            shared.close()
        work = sqlite3.connect(self.library / self.gid / "work.sqlite3")
        try:
            self.assertEqual(work.execute("SELECT count(*) FROM analysis_cache").fetchone()[0], 0)
            columns = [row[1] for row in work.execute("PRAGMA table_info(lines)")]
            self.assertNotIn("created_at", columns)
            indexes = dict(work.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name='lines'").fetchall())
            self.assertIn("ON lines(gidx)", indexes["idx_lines_game_gidx"])
            self.assertIn("ON lines(speaker_id, gidx)", indexes["idx_lines_speaker"])
            self.assertIn("ON lines(needs_review, gidx)", indexes["idx_lines_review"])
        finally:
            work.close()

        client = TestClient(app2)
        url = f"/api/analysis?game_id={self.gid}&scope_type=game&buckets=5"
        first = client.get(url)
        self.assertEqual(first.status_code, 200, first.text)
        work = sqlite3.connect(self.library / self.gid / "work.sqlite3")
        try:
            kind, payload = work.execute("SELECT typeof(payload),payload FROM analysis_cache LIMIT 1").fetchone()
            self.assertEqual(kind, "blob")
            self.assertIn("scope", json.loads(zlib.decompress(payload).decode("utf-8")))
        finally:
            work.close()
        second = client.get(url)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json().get("cache_hit"))


if __name__ == "__main__":
    unittest.main()
