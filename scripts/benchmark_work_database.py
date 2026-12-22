"""数据库 v2 的 10,000 部作品目录性能基准。

用法：
    python -X utf8 scripts/benchmark_work_database.py
    python -X utf8 scripts/benchmark_work_database.py --games 3000

构造 N 部“空作品”：每部只有共享库的 games / game_catalog 行和一份合法但为空的
work.sqlite3。这样测的是目录热路径与路由层的固定开销，不包含真实台词扫描。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from mujian.server.app import create_app  # noqa: E402
from mujian.server.db import connect, init_db, utcnow  # noqa: E402
from mujian.server.work_database import (  # noqa: E402
    STORAGE_LAYOUT_KEY,
    WORK_DB_SCHEMA_VERSION,
    WORK_LAYOUT,
    WORK_SCHEMA,
)


def build_workspace(base: Path, games: int) -> tuple[Path, Path, Path]:
    data = base / "data"
    library = data / "library"
    library.mkdir(parents=True)
    db = data / "mujian.sqlite3"
    init_db(db)
    conn = connect(db)
    try:
        now = utcnow()
        ids = [f"g_{i:05d}" for i in range(games)]
        conn.executemany(
            "INSERT INTO games(id,dir_path,display_name,slug,created_at,updated_at,imported_at,manifest_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(gid, str(library / gid), f"Benchmark {gid}", gid, now, now, now, "{}") for gid in ids],
        )
        conn.executemany(
            "INSERT INTO game_catalog(game_id,line_count,char_count,chapter_count,character_count,exact,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [(gid, 0, 0, 0, 0, 1, now) for gid in ids],
        )
        # 直接标记为 v2 布局，测已切换后的稳定状态（激活过程单独由测试覆盖）。
        conn.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (STORAGE_LAYOUT_KEY, WORK_LAYOUT)
        )
        conn.commit()
    finally:
        conn.close()

    template = base / "empty-work-template.sqlite3"
    tconn = sqlite3.connect(template)
    try:
        tconn.executescript(WORK_SCHEMA)
        tconn.execute(f"PRAGMA user_version={WORK_DB_SCHEMA_VERSION}")
        tconn.commit()
    finally:
        tconn.close()
    for gid in ids:
        dest = library / gid
        dest.mkdir()
        shutil.copyfile(template, dest / "work.sqlite3")
    return data, db, library


def timed(client: TestClient, path: str, repeats: int) -> tuple[float, int, int]:
    samples = []
    last = None
    for _ in range(repeats):
        start = time.perf_counter()
        last = client.get(path)
        samples.append((time.perf_counter() - start) * 1000)
        if last.status_code != 200:
            raise RuntimeError(f"{path} -> {last.status_code}: {last.text[:300]}")
    return statistics.median(samples), last.status_code, len(last.content)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--games", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        base = Path(td)
        start = time.perf_counter()
        data, db, library = build_workspace(base, args.games)
        built = time.perf_counter() - start
        print(f"合成 {args.games} 部作品 + 工作库：{built:.2f}s，共享库 {db.stat().st_size / 1024 / 1024:.1f} MB")

        start = time.perf_counter()
        app = create_app(
            data_dir=data, dist_dir=base / "empty-dist", auto_import=False,
            web_dir=ROOT / "src" / "mujian" / "web_dist",
        )
        create_ms = (time.perf_counter() - start) * 1000
        client = TestClient(app)
        print(f"create_app：{create_ms:.1f} ms（startup_errors={app.state.startup_info['errors']}）")
        print(f"中位延迟（TestClient，{args.repeats} 次）：")
        for path in (
            "/api/health",
            "/api/library/tree",
            "/api/library/rail/scenes?limit=40",
            "/api/games",
            "/api/overview",
        ):
            ms, status, size = timed(client, path, args.repeats)
            print(f"  {ms:8.1f} ms  [{status}] {path}  ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
