from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from mujian.server.db import connect, init_db, utcnow
from mujian.server.work_database import (
    WORK_DB_SCHEMA_VERSION,
    is_work_database,
    migrate_game_work_database,
    work_database_path,
)


class WorkDatabaseTests(unittest.TestCase):
    def test_migrates_one_work_without_touching_global_database(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            global_db = base / "mujian.sqlite3"
            init_db(global_db)
            conn = connect(global_db)
            now = utcnow()
            conn.execute(
                "INSERT INTO games(id,dir_path,display_name,slug,source_dir,created_at,updated_at,imported_at,manifest_json) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("g_work", str(base / "library" / "g_work"), "独立库测试", "work", str(base / "library" / "g_work"), now, now, now, "{}"),
            )
            conn.execute(
                "INSERT INTO lines(line_uid,game_id,route_id,scene_id,order_in_scene,order_in_file,gidx,speaker_id,text,raw_text,kind,source_rule,source_path,needs_review,review_reasons,removed_tags,anchor_status,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("L1_abcdef", "g_work", "r1", "s1", 0, 0, 0, "c1", "测试台词文本", "测试台词文本", "narration", "", "a.txt", 0, "[]", "[]", "new", now),
            )
            conn.execute("INSERT INTO lines_fts(rowid,text,speaker_search) VALUES (last_insert_rowid(),?,?)", ("测试台词文本", ""))
            conn.execute("INSERT INTO line_overrides(line_uid,game_id,speaker_id,note,updated_at) VALUES (?,?,?,?,?)", ("L1_abcdef", "g_work", "c1", "", now))
            conn.execute("INSERT INTO bookmarks(id,game_id,line_uid,created_at,updated_at) VALUES (?,?,?,?,?)", ("b1", "g_work", "L1_abcdef", now, now))
            conn.commit()
            conn.close()

            target = work_database_path(base / "library", "g_work")
            result = migrate_game_work_database(global_db, base / "library", "g_work")
            self.assertEqual(result["lines"], 1)
            self.assertEqual(result["fts"], 1)
            self.assertTrue(is_work_database(target))
            work = sqlite3.connect(target)
            try:
                self.assertEqual(work.execute("SELECT text FROM lines").fetchone()[0], "测试台词文本")
                # 工作库只含重表；收藏、台词修改等共享表不复制，也不由空表遮蔽附加的共享库。
                tables = {r[0] for r in work.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertIn("lines", tables)
                self.assertIn("lines_fts", tables)
                self.assertIn("speaker_stats", tables)
                self.assertIn("timeline_buckets", tables)
                self.assertIn("analysis_cache", tables)
                self.assertNotIn("bookmarks", tables)
                self.assertNotIn("line_overrides", tables)
                self.assertNotIn("characters", tables)
                self.assertNotIn("meta", tables)
                self.assertEqual(work.execute("PRAGMA user_version").fetchone()[0], WORK_DB_SCHEMA_VERSION)
                self.assertEqual(work.execute("SELECT COUNT(*) FROM lines_fts WHERE lines_fts MATCH ?", ('"测试台词"',)).fetchone()[0], 1)
            finally:
                work.close()
            # 旧库仍保留，便于切换失败时回退。
            original = sqlite3.connect(global_db)
            try:
                self.assertEqual(original.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 1)
                self.assertEqual(original.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0], 1)
                self.assertEqual(original.execute("SELECT COUNT(*) FROM line_overrides").fetchone()[0], 1)
            finally:
                original.close()
            # 重复调用不覆盖已迁移文件。
            again = migrate_game_work_database(global_db, base / "library", "g_work")
            self.assertTrue(again.get("skipped"))


if __name__ == "__main__":
    unittest.main()
