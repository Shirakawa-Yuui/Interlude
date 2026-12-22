"""V0.2 阅读器性能基准：用合成的大型作品 / 章节库测试轻量读模型。

用法：python -X utf8 scripts/benchmark_reader_v02.py
默认 80 部作品 × 60 章 × 20 行 = 96,000 行，1,200 个场景，2,000 个书签。
"""

from __future__ import annotations

from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient
from mujian.server.app import create_app
from mujian.server.db import connect, init_db, utcnow

GAMES = 80
CHAPTERS = 60
LINES_PER_CHAPTER = 20
SCENES_PER_GAME = 15
BOOKMARKS = 2000


def build_database(db_path: Path):
    init_db(db_path)
    conn = connect(db_path)
    now = utcnow()
    games, scenes, characters, lines, custom_scenes, bookmarks = [], [], [], [], [], []
    all_line_refs = []
    for gi in range(GAMES):
        gid = f"g_{gi:04d}"
        games.append((gid, f" /games/{gid}", f"Benchmark Game {gi:03d}", f"bench-{gi}", "", "", f"Benchmark Protagonist {gi}", f"/library/{gid}", now, now, now, "{}"))
        for ci in range(CHAPTERS):
            sid = f"s_{gi}_{ci}"
            first = ci * LINES_PER_CHAPTER
            last = first + LINES_PER_CHAPTER - 1
            scenes.append((sid, gid, "", f"Chapter {ci:03d}", ci, f"ch{ci}.txt", ci, LINES_PER_CHAPTER, 1000, first, last,
                           f"L_{gi}_{first}", f"L_{gi}_{last}", now, now))
            for li in range(LINES_PER_CHAPTER):
                local = first + li
                uid = f"L_{gi}_{local}"
                lines.append((uid, gid, "", sid, li, local, local, f"c_{gi}", "Speaker", f"Sentence {gi} {ci} {li} hello world", f"Sentence {gi} {ci} {li}", "[]", 20, 1, "dialogue", 1.0, "rule", f"ch{ci}.txt", ci, li + 1, li + 1, 0, "[]", "[]", f"Chapter {ci:03d}", "ok", 0, None, now))
                all_line_refs.append((gid, uid, local))
        characters.append((gid, f"c_{gi}", f"Character {gi:03d}", "", 0, 0, 0, "", "#7c8bd3", None, None, 0, 1200, now, now))
    for gi in range(GAMES):
        gid = f"g_{gi:04d}"
        refs = all_line_refs[gi * CHAPTERS * LINES_PER_CHAPTER:(gi + 1) * CHAPTERS * LINES_PER_CHAPTER]
        for k in range(SCENES_PER_GAME):
            base = (k * 80) % (CHAPTERS * LINES_PER_CHAPTER)
            start = refs[base]
            end = refs[min(len(refs) - 1, base + 5)]
            custom_scenes.append((f"cs_{gi}_{k}", gid, f"Benchmark Scene {gi:03d}-{k:02d}", "benchmark", '["bench"]', "#e14b8a", start[1], end[1], "scene", None, None, 0, "ok", now, now))
    for bi in range(BOOKMARKS):
        gid, uid, _gidx = all_line_refs[(bi * 47) % len(all_line_refs)]
        bookmarks.append((f"bm_{bi:05d}", gid, uid, "Benchmark", f"bookmark note {bi}", '["bench"]', "{}", "ok", now, now))
    conn.executemany("INSERT INTO games (id,dir_path,display_name,slug,aliases,developer,protagonist_name,source_dir,created_at,updated_at,imported_at,manifest_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", games)
    conn.executemany("INSERT INTO characters (game_id,id,canonical_name,avatar,is_protagonist,is_builtin,is_special,description,color,custom_name,note,is_favorite,line_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", characters)
    conn.executemany("INSERT INTO scenes (id,game_id,route_id,name,ord,source_path,episode_index,line_count,char_count,first_gidx,last_gidx,first_line_uid,last_line_uid,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", scenes)
    conn.executemany("""INSERT INTO lines
        (line_uid,game_id,route_id,scene_id,order_in_scene,order_in_file,gidx,speaker_id,raw_speaker,text,raw_text,ruby,char_count,sentence_count,kind,confidence,source_rule,source_path,episode_index,source_line_start,source_line_end,needs_review,review_reasons,removed_tags,chapter_title,anchor_status,overridden,override_note,created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", lines)
    conn.executemany("""INSERT INTO custom_scenes
        (id,game_id,name,note,tags,color,start_line_uid,end_line_uid,end_scope,start_fallback,end_fallback,pinned,anchor_status,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", custom_scenes)
    conn.executemany("INSERT INTO bookmarks (id,game_id,line_uid,folder,note,tags,fallback,anchor_status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)", bookmarks)
    conn.commit()
    conn.close()


def measure(client: TestClient, path: str, params=None, repeats: int = 5):
    times = []
    last = None
    for _ in range(repeats):
        t0 = time.perf_counter()
        res = client.get(path, params=params)
        elapsed = (time.perf_counter() - t0) * 1000
        if res.status_code != 200:
            raise RuntimeError(f"{path} -> {res.status_code}: {res.text[:300]}")
        last = res
        times.append(elapsed)
    return statistics.median(times), last


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        db = tmp / "bench.sqlite3"
        print(f"构建合成库：{GAMES} 作品 × {CHAPTERS} 章 × {LINES_PER_CHAPTER} 行，{SCENES_PER_GAME * GAMES} 场景，{BOOKMARKS} 书签 …")
        t0 = time.perf_counter()
        build_database(db)
        print(f"  建库耗时 {time.perf_counter() - t0:.2f}s，库大小 {db.stat().st_size / 1024 / 1024:.1f} MB")
        app = create_app(data_dir=tmp / "data", db_path=db, auto_import=False, web_dir=ROOT / "src/mujian/web_dist")
        client = TestClient(app)
        gid = "g_0000"
        sid = "s_0_0"
        tests = [
            ("GET /api/library/tree（新·书架）", "/api/library/tree", None),
            ("GET /api/games（旧·全详情摘要）", "/api/games", None),
            ("GET /api/games/{gid}/chapters（新·单作品章节）", f"/api/games/{gid}/chapters", None),
            ("GET /api/games/{gid}/lines/window（新·正文 120 行窗口）", f"/api/games/{gid}/lines/window", {"scene_id": sid, "limit": 120}),
            ("GET /api/library/rail/scenes?limit=40（新·右栏分页）", "/api/library/rail/scenes", {"limit": 40, "sort": "work"}),
            ("GET /api/library/rail/scenes?q=075（新·服务端搜索）", "/api/library/rail/scenes", {"q": "075", "limit": 40}),
            ("GET /api/library/rail/bookmarks?limit=40（新·右栏分页）", "/api/library/rail/bookmarks", {"limit": 40}),
            ("GET /api/library/rail/bookmarks?q=bookmark+note+123（新·搜索）", "/api/library/rail/bookmarks", {"q": "bookmark note 123", "limit": 40}),
            ("GET /api/custom-scenes（旧·全量场景装配）", "/api/custom-scenes", None),
            ("GET /api/bookmarks（旧·全量书签装配）", "/api/bookmarks", None),
        ]
        print("\n平均/中位延迟（TestClient，单进程，5 次中位数）：")
        for title, path, params in tests:
            try:
                ms, res = measure(client, path, params)
                j = res.json()
                count = len(j.get("items", [])) if isinstance(j, dict) else len(j)
                print(f"  {ms:8.2f} ms  {title}  → 返回 {count} 项")
            except Exception as exc:
                print(f"  ERROR  {title}: {exc}")
        print("\n说明：这是轻量读模型与旧 API 的对比基准；UI 使用的新接口不因作品数增加而逐作品请求。" )


if __name__ == "__main__":
    main()

