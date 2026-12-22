"""数据库 v2 全量规模基准：N 部作品 / N 个自定义场景 / N 个书签。

构造同规模合成库：
- 每部作品一个合法 work.sqlite3，内含若干台词与一条内置章节记录；
- 共享库有等量的 games / game_catalog / characters / scenes 行；
- 每部作品一个自定义场景（锚定首句）与一个收藏（锚定第二句）；
- line_directory、FTS 行也随之建立。

用法：
    python -X utf8 scripts/benchmark_work_scale.py --works 10000 --repeats 2
    python -X utf8 scripts/benchmark_work_scale.py --works 1000 --points 500,1000 --repeats 1

输出：每个规模点的中位延迟、每增加 100 部作品（同时带等量场景/收藏）的回归斜率。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from mujian.server.app import create_app  # noqa: E402
from mujian.server.db import connect, init_db, utcnow  # noqa: E402
from mujian.server.store import LibraryStore  # noqa: E402
from mujian.server.read_indexes import ensure_bookmark_line_cache, ensure_scene_indexes  # noqa: E402
from mujian.server.work_database import (  # noqa: E402
    STORAGE_LAYOUT_KEY,
    WORK_DB_SCHEMA_VERSION,
    WORK_LAYOUT,
    WORK_SCHEMA,
)

PALETTE = ["#6c8cd5", "#d8736a", "#4fa58f", "#d79a47", "#9a72d1", "#cf6f9c", "#3f91b5", "#8eaa58"]
ENDPOINTS = [
    "/api/health",
    "/api/library/tree",
    "/api/games",
    "/api/overview",
    "/api/library/rail/scenes?limit=40",
    "/api/library/rail/bookmarks?limit=40",
    "/api/custom-scenes",
    "/api/custom-scenes?limit=100",
    "/api/bookmarks",
    "/api/bookmarks?limit=100",
]


def _text_for(line_index: int) -> str:
    return f"合成测试台词 {line_index}：用于一万部作品规模基准的若干文字。"


def _uid(i: int, j: int) -> str:
    return f"L{i:05d}_{j:02d}"


def build_template(base: Path, lines_per_work: int) -> Path:
    target = base / "work-template.sqlite3"
    conn = sqlite3.connect(target)
    try:
        conn.executescript(WORK_SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA user_version={WORK_DB_SCHEMA_VERSION}")
        now = utcnow()
        for j in range(lines_per_work):
            text = _text_for(j)
            conn.execute(
                """
                INSERT INTO lines
                  (line_uid, game_id, route_id, scene_id, order_in_scene, order_in_file, gidx,
                   speaker_id, raw_speaker, text, raw_text, char_count, sentence_count, kind,
                   confidence, source_rule, source_path, episode_index, source_line_start,
                   source_line_end, needs_review, review_reasons, removed_tags, chapter_title,
                   anchor_status, overridden, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    f"L__WORK__{j:02d}", "__WORK__", "__ROUTE__", "__SCENE__", j, j, j,
                    "__SPEAKER__", None, text, text, len(text), 1, "dialogue", 1.0, "",
                    "bench.txt", 0, j + 1, j + 1, 0, "[]", "[]", None, "ok", 0, now,
                ),
            )
        conn.execute("INSERT INTO lines_fts(rowid,text,speaker_search) SELECT id,text,'合成说话人' FROM lines")
        conn.commit()
    finally:
        conn.close()
    return target


def install_work(template: Path, library: Path, i: int) -> None:
    gid = f"g_{i:05d}"
    dest_dir = library / gid
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "work.sqlite3"
    shutil.copyfile(template, dest)
    conn = sqlite3.connect(dest)
    try:
        conn.execute(
            "UPDATE lines SET line_uid=printf('L%05d_%02d',?,gidx), game_id=?, scene_id=?, speaker_id=?, route_id=?",
            (i, gid, f"s_{i:05d}", f"c_{i:05d}", f"r_{i:05d}"),
        )
        conn.commit()
    finally:
        conn.close()


def add_batch(
    shared_db: Path, template: Path, library: Path, start: int, end: int, lines_per_work: int, extras: bool = True
) -> None:
    conn = connect(shared_db)
    try:
        now = utcnow()
        games, cats, chars, scenes, custom, bookmarks, directory = [], [], [], [], [], [], []
        for i in range(start, end):
            gid = f"g_{i:05d}"
            sid = f"s_{i:05d}"
            cid = f"c_{i:05d}"
            ruid = f"r_{i:05d}"
            uids = [_uid(i, j) for j in range(lines_per_work)]
            text_chars = sum(len(_text_for(j)) for j in range(lines_per_work))
            speaker_name = f"角色 {i:05d}"
            games.append((gid, str(library / gid), f"Benchmark {gid}", f"bench-{i:05d}", now, now, now, "{}"))
            cats.append((
                gid, lines_per_work, text_chars, 1, 1, lines_per_work, 0, 0,
                json.dumps([{"id": cid, "name": speaker_name, "color": PALETTE[i % len(PALETTE)], "line_count": lines_per_work}], ensure_ascii=False),
                1, now,
            ))
            chars.append((gid, cid, speaker_name, PALETTE[i % len(PALETTE)], 0, 0, 0, "", "", lines_per_work, now, now))
            scenes.append((sid, gid, ruid, f"第 1 章 {gid}", 0, "bench.txt", 0, lines_per_work, text_chars,
                           0, lines_per_work - 1, uids[0], uids[-1], 0, now, now))
            if extras:
                custom.append((f"cs_{i:05d}", gid, f"基准场景 {i:05d}", "benchmark", '["bench"]', "#c15f3f",
                               uids[0], None, "scene", None, None, 0, "ok", now, now))
                bookmarks.append((f"bm_{i:05d}", gid, uids[1 if lines_per_work > 1 else 0], "",
                                  f"基准收藏 {i:05d}", '["bench"]', "{}", "ok", 0, now, now))
            for uid in uids:
                directory.append((uid, gid))
        conn.executemany(
            "INSERT INTO games(id,dir_path,display_name,slug,created_at,updated_at,imported_at,manifest_json) VALUES (?,?,?,?,?,?,?,?)",
            games,
        )
        conn.executemany(
            "INSERT INTO game_catalog(game_id,line_count,char_count,chapter_count,character_count,"
            "dialogue_count,narration_count,review_count,top_speakers,exact,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            cats,
        )
        conn.executemany(
            "INSERT INTO characters(game_id,id,canonical_name,color,is_protagonist,is_builtin,is_special,description,"
            "custom_name,line_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            chars,
        )
        conn.executemany(
            "INSERT INTO scenes(id,game_id,route_id,name,ord,source_path,episode_index,line_count,char_count,"
            "first_gidx,last_gidx,first_line_uid,last_line_uid,is_pinned,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            scenes,
        )
        if extras:
            conn.executemany(
                "INSERT INTO custom_scenes(id,game_id,name,note,tags,color,start_line_uid,end_line_uid,end_scope,"
                "start_fallback,end_fallback,pinned,anchor_status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                custom,
            )
            conn.executemany(
                "INSERT INTO bookmarks(id,game_id,line_uid,folder,note,tags,fallback,anchor_status,pinned,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                bookmarks,
            )
        conn.executemany("INSERT INTO line_directory(line_uid,game_id) VALUES (?,?)", directory)
        conn.commit()
    finally:
        conn.close()
    for i in range(start, end):
        install_work(template, library, i)


def timed(client: TestClient, path: str, repeats: int):
    samples = []
    last = None
    for _ in range(repeats):
        t0 = time.perf_counter()
        last = client.get(path)
        samples.append((time.perf_counter() - t0) * 1000)
        if last.status_code != 200:
            raise RuntimeError(f"{path} -> {last.status_code}: {last.text[:300]}")
    return statistics.median(samples), min(samples), max(samples), len(last.content)


def regression_slope_per_100(points: list[int], values: list[float]) -> tuple[float, float, float]:
    """最小二乘 y = a + b*x；返回 (每 +100 的 b, 截距 a, R²)。"""
    n = len(points)
    if n < 2:
        return 0.0, values[0] if values else 0.0, 1.0
    mx = sum(points) / n
    my = sum(values) / n
    sxx = sum((x - mx) ** 2 for x in points)
    sxy = sum((x - mx) * (y - my) for x, y in zip(points, values))
    slope = sxy / sxx if sxx else 0.0
    intercept = my - slope * mx
    if n < 3:
        return slope * 100, intercept, 1.0
    syy = sum((y - my) ** 2 for y in values)
    ssr = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(points, values))
    r2 = 1 - ssr / syy if syy else 1.0
    return slope * 100, intercept, r2


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _vacuumed_shared_size(db: Path, drop_tables: tuple[str, ...] = ()) -> int:
    """把共享库快照到临时文件，按需删表后 VACUUM，返回紧凑后的实际字节数。"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        raw = tmp / "raw.sqlite3"
        src = sqlite3.connect(str(db))
        dst = sqlite3.connect(str(raw))
        try:
            src.backup(dst)
            for table in drop_tables:
                dst.execute(f'DROP TABLE IF EXISTS "{table}"')
            dst.commit()
        finally:
            src.close()
            dst.close()
        compact = tmp / "compact.sqlite3"
        conn = sqlite3.connect(str(raw))
        try:
            conn.execute("VACUUM INTO ?", (str(compact),))
        finally:
            conn.close()
        return compact.stat().st_size


def storage_report(data: Path, db: Path, library: Path, works: int) -> dict:
    """实际占用 + 按类别拆分的共享库页大小（游戏目录 / 场景 / 书签收藏）。"""
    total_bytes = _dir_bytes(data)
    library_bytes = _dir_bytes(library)
    shared_actual = total_bytes - library_bytes
    full = _vacuumed_shared_size(db)
    without_scenes = _vacuumed_shared_size(db, ("custom_scene_index", "custom_scenes"))
    without_bookmarks = _vacuumed_shared_size(db, ("bookmark_line_cache", "bookmarks"))
    shared_base = _vacuumed_shared_size(
        db, ("custom_scene_index", "custom_scenes", "bookmark_line_cache", "bookmarks")
    )
    scenes = max(0, full - without_scenes)
    bookmarks = max(0, full - without_bookmarks)
    game_shared = shared_base
    per_work_avg = library_bytes / works if works else 0
    return {
        "data_dir_bytes": total_bytes,
        "library_bytes": library_bytes,
        "shared_actual_bytes": shared_actual,
        "shared_vacuum_bytes": full,
        "game_shared_bytes": game_shared,
        "custom_scene_bytes": scenes,
        "bookmark_bytes": bookmarks,
        "per_work_avg_bytes": per_work_avg,
        "sum_check_bytes": game_shared + scenes + bookmarks,
    }


def _mb(value: float) -> str:
    return f"{value / 1024 / 1024:.2f} MB"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--works", type=int, default=10000)
    parser.add_argument("--points", default="", help="逗号分隔的规模采样点，默认自动按 --works 取 5 个点")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--lines-per-work", type=int, default=3)
    parser.add_argument("--no-extras", action="store_true", help="只建 N 部作品，不建等量自定义场景和收藏")
    parser.add_argument("--output", default="", help="每完成一个接口就写入部分结果的 JSON 文件")
    parser.add_argument("--max-seconds-per-request", type=float, default=0, help="0=不设限")
    args = parser.parse_args()

    if args.points.strip():
        points = sorted({int(x) for x in args.points.split(",") if x.strip()})
        if points[-1] != args.works:
            raise SystemExit("--points 的最大值必须等于 --works")
    else:
        raw = [round(args.works * k / 5 / 100) * 100 for k in range(1, 6)]
        points = [max(1, x) for x in raw]
    if args.works < 1:
        raise SystemExit("--works 必须 >= 1")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        base = Path(td)
        data = base / "data"
        library = data / "library"
        data.mkdir()
        library.mkdir(parents=True)
        db = data / "mujian.sqlite3"
        init_db(db)
        conn = connect(db)
        try:
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (STORAGE_LAYOUT_KEY, WORK_LAYOUT))
            conn.commit()
        finally:
            conn.close()

        template = build_template(base, args.lines_per_work)

        setup_start = time.perf_counter()
        app = create_app(
            data_dir=data, dist_dir=base / "empty-dist", auto_import=False,
            web_dir=ROOT / "src" / "mujian" / "web_dist", defer_startup=False,
        )
        client = TestClient(app)
        create_ms = (time.perf_counter() - setup_start) * 1000
        print(f"空库 create_app：{create_ms:.1f} ms；startup_errors={app.state.startup_info['errors']}")

        results: dict[int, dict[str, dict]] = {p: {} for p in points}
        storage: dict[int, dict] = {}
        payload = {
            "works": args.works, "points": points, "repeats": args.repeats,
            "lines_per_work": args.lines_per_work, "extras": not args.no_extras,
            "empty_create_app_ms": create_ms, "warm_backfill_seconds": 0.0,
            "results": results, "storage": storage, "complete": False,
        }

        def save_results() -> None:
            if args.output:
                Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        current = 0
        build_seconds = 0.0
        warm_seconds = 0.0
        for point in points:
            step_start = time.perf_counter()
            add_batch(db, template, library, current, point, args.lines_per_work, extras=not args.no_extras)
            build_seconds += time.perf_counter() - step_start
            current = point
            if not args.no_extras:
                # 共享读模型的首次构建属于一次性回填，单独计时；接口延迟测的是缓存就绪后的热路径。
                warm_start = time.perf_counter()
                ws = LibraryStore.open(db, library)
                try:
                    ensure_scene_indexes(ws)
                    ensure_bookmark_line_cache(ws)
                    ws.commit()
                finally:
                    ws.close()
                warm_seconds += time.perf_counter() - warm_start
            scene_n = 0 if args.no_extras else point
            payload["warm_backfill_seconds"] = round(warm_seconds, 3)
            print(f"\n=== {point} 部作品 / {scene_n} 个自定义场景 / {scene_n} 个收藏（已构建 {build_seconds:.1f}s，索引回填 {warm_seconds:.1f}s） ===", flush=True)
            for path in ENDPOINTS:
                if args.max_seconds_per_request > 0:
                    # 只能在得到结果后判断，提示慢接口。这里不做中断，保证测试完整。
                    pass
                ms, mn, mx, size = timed(client, path, args.repeats)
                results[point][path] = {"median_ms": ms, "min_ms": mn, "max_ms": mx, "bytes": size}
                save_results()
                print(f"  {ms:10.1f} ms (min {mn:8.1f}, max {mx:8.1f})  {path}  [{size} bytes]", flush=True)
            size_info = storage_report(data, db, library, point)
            storage[point] = size_info
            save_results()
            print(
                f"  磁盘：data {_mb(size_info['data_dir_bytes'])} = 共享库(实测) {_mb(size_info['shared_actual_bytes'])}"
                f" + 工作库 {_mb(size_info['library_bytes'])}（单部均值 {size_info['per_work_avg_bytes'] / 1024:.1f} KB）",
                flush=True,
            )
            print(
                f"  共享库拆分(vacuum)：游戏目录/角色/章节/行目录 {_mb(size_info['game_shared_bytes'])}，"
                f"场景 {_mb(size_info['custom_scene_bytes'])}，书签/收藏 {_mb(size_info['bookmark_bytes'])}",
                flush=True,
            )

        extra_label = "" if args.no_extras else "（同时增加 100 个场景 + 100 个收藏）"
        print(f"\n=== 每增加 100 部作品{extra_label}的延迟增量（最小二乘，单位 ms） ===")
        print(f"{'endpoint':48} {'at 10k ms':>12} {'+100 ms':>12} {'R²':>8}")
        for path in ENDPOINTS:
            ys = [results[p][path]["median_ms"] for p in points]
            slope100, intercept, r2 = regression_slope_per_100(points, ys)
            print(f"{path:48} {ys[-1]:12.1f} {slope100:12.2f} {r2:8.4f}")
        payload["complete"] = True
        save_results()
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
