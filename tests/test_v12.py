"""V1.0：命名 / 版本 / 便携目录迁移 / 增量发行包结构。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import mujian
from fastapi.testclient import TestClient
from mujian.server.app import create_app


class V12Tests(unittest.TestCase):
    def test_single_release_version_and_naming(self):
        info = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
        self.assertEqual(info["version"], "1.1.10")
        self.assertEqual(info["name"], "幕间")
        self.assertEqual(info["name_en"], "Interlude")
        self.assertEqual(mujian.__version__, info["version"])
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "1.1.10"', pyproject)
        reader_pkg = json.loads((ROOT / "desktop" / "reader" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(reader_pkg["version"], "1.1.10")
        self.assertEqual(reader_pkg["productName"], "幕间")
        self.assertNotIn("幕间阅读器", (ROOT / "desktop" / "reader" / "main.cjs").read_text(encoding="utf-8"))
        self.assertNotIn("幕间 · 阅读器", (ROOT / "frontend" / "src" / "router.ts").read_text(encoding="utf-8"))
        self.assertFalse((ROOT / "打开幕间.cmd").exists())
        self.assertFalse((ROOT / "打开阅读器.cmd").exists())

    def test_backend_health_reports_version(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            app = create_app(data_dir=Path(td) / "data", dist_dir=Path(td) / "empty", auto_import=False, web_dir=ROOT / "src" / "mujian" / "web_dist")
            client = TestClient(app)
            health = client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["version"], "1.1.10")

    def test_brand_icon_has_expected_sizes(self):
        from PIL import Image
        assets = ROOT / "desktop" / "reader" / "assets"
        with Image.open(assets / "icon-256.png") as source:
            self.assertEqual(source.size, (256, 256))
            self.assertEqual(source.mode, "RGBA")
        with Image.open(assets / "icon.ico") as ico:
            self.assertEqual(
                set(ico.ico.sizes()),
                {(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (72, 72), (96, 96), (128, 128), (256, 256)},
            )
        package = (ROOT / "desktop" / "reader" / "scripts" / "package.mjs").read_text(encoding="utf-8")
        self.assertIn("icon: appIcon", package)
        self.assertIn("executableName: `${appName}Core`", package)
        self.assertIn("/target:winexe", package)
        self.assertTrue((ROOT / "desktop" / "reader" / "launcher" / "InterludeLauncher.cs").is_file())

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 测试目录迁移")
    def test_portable_data_directory_migration(self):
        script = ROOT / "desktop" / "reader" / "dataMigration.cjs"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            new_exe_dir = base / "Interlude-win32-x64"
            old_data = base / "MujianReader-win32-x64" / "MujianReaderData"
            (old_data / "electron").mkdir(parents=True)
            (old_data / "electron" / "marker.txt").write_text("keep me", encoding="utf-8")
            new_exe_dir.mkdir(parents=True)
            code = (
                "const { migratePortableData } = require(process.argv[1]);"
                "const result = migratePortableData(process.argv[2]); console.log(JSON.stringify(result));"
            )
            proc = subprocess.run(
                ["node", "-e", code, str(script), str(new_exe_dir)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            result = json.loads(proc.stdout.strip())
            self.assertTrue(result["migrated"])
            target = new_exe_dir / "InterludeData"
            self.assertEqual((target / "electron" / "marker.txt").read_text(encoding="utf-8"), "keep me")
            self.assertFalse(old_data.exists())
            # 第二次不会再次迁移或覆盖。
            proc2 = subprocess.run(
                ["node", "-e", code, str(script), str(new_exe_dir)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertFalse(json.loads(proc2.stdout.strip())["migrated"])

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 测试 reader-data 迁移")
    def test_reader_data_directory_migration(self):
        script = ROOT / "desktop" / "reader" / "dataMigration.cjs"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            exe_dir = Path(td) / "Interlude-win32-x64"
            old_dir = exe_dir / "InterludeData" / "electron" / "reader-data"
            (old_dir / "library" / "g_test").mkdir(parents=True)
            (old_dir / "mujian.sqlite3").write_text("sqlite-marker", encoding="utf-8")
            (old_dir / "library" / "g_test" / "manifest.json").write_text("keep", encoding="utf-8")
            code = (
                "const { migrateReaderData } = require(process.argv[1]);"
                "const result = migrateReaderData(process.argv[2]); console.log(JSON.stringify(result));"
            )
            proc = subprocess.run(
                ["node", "-e", code, str(script), str(exe_dir)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            result = json.loads(proc.stdout.strip())
            self.assertTrue(result["migrated"])
            new_dir = exe_dir / "InterludeData" / "reader-data"
            self.assertTrue((new_dir / "mujian.sqlite3").is_file())
            self.assertEqual((new_dir / "library" / "g_test" / "manifest.json").read_text(encoding="utf-8"), "keep")
            self.assertFalse(old_dir.exists())
            # 新目录已存在时绝不覆盖或合并旧数据。
            (new_dir / "mujian.sqlite3").write_text("new-data", encoding="utf-8")
            old_dir.mkdir(parents=True)
            proc2 = subprocess.run(
                ["node", "-e", code, str(script), str(exe_dir)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertFalse(json.loads(proc2.stdout.strip())["migrated"])
            self.assertEqual((new_dir / "mujian.sqlite3").read_text(encoding="utf-8"), "new-data")

    def test_unchanged_library_packages_skip_reimport(self):
        from mujian.server.db import connect, init_db
        from mujian.server.importer import import_all_packages

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            library = base / "library"
            package = library / "g_cache"
            package.mkdir(parents=True)
            gid = "g_cache"
            manifest = {
                "format": "mujian.textpack", "format_version": 3,
                "game": {"id": gid, "display_name": "缓存测试"}, "counts": {"lines": 1},
            }
            line = {
                "line_uid": "L1_abcdef", "game_id": gid, "scene_id": "s1", "speaker_id": "c1",
                "text": "缓存测试台词", "raw_text": "缓存测试台词", "kind": "narration",
                "gidx": 0, "order_in_file": 0, "source_path": "a.txt", "source_line_start": 1, "source_line_end": 1,
            }
            (package / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            (package / "characters.json").write_text(json.dumps({"characters": [{"id": "c1", "game_id": gid, "canonical_name": "旁白"}]}, ensure_ascii=False), encoding="utf-8")
            (package / "scenes.json").write_text(json.dumps({"scenes": [{"id": "s1", "game_id": gid, "name": "第一章"}]}, ensure_ascii=False), encoding="utf-8")
            (package / "textpack.jsonl").write_text(json.dumps(line, ensure_ascii=False) + "\n", encoding="utf-8")
            db = base / "test.sqlite3"
            init_db(db)
            conn = connect(db)
            try:
                first = import_all_packages(conn, library)
                self.assertEqual(len(first["imported"]), 1)
                self.assertEqual(first["skipped"], [])
                second = import_all_packages(conn, library)
                self.assertEqual(second["imported"], [])
                self.assertEqual(second["skipped"], [gid])
                # 模拟从没有缓存的旧版本升级：数据库已有作品时直接采纳，不重导。
                conn.execute("DELETE FROM meta WHERE key LIKE 'library_import_stamp:%'")
                conn.commit()
                adopted = import_all_packages(conn, library)
                self.assertEqual(adopted["imported"], [])
                self.assertEqual(adopted["skipped"], [gid])
                # 包内容变化必须重新导入。
                line["text"] = "缓存测试台词（已修改）"
                (package / "textpack.jsonl").write_text(json.dumps(line, ensure_ascii=False) + "\n", encoding="utf-8")
                changed = import_all_packages(conn, library)
                self.assertEqual(len(changed["imported"]), 1)
                self.assertEqual(changed["skipped"], [])
            finally:
                conn.close()

    def test_deferred_startup_returns_before_background_work(self):
        import os
        import time
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, patch.dict(os.environ, {"MUJIAN_DEFER_STARTUP_DELAY": "0.05"}):
            started = time.monotonic()
            app = create_app(
                data_dir=Path(td) / "data", dist_dir=Path(td) / "empty-dist",
                auto_import=True, web_dir=ROOT / "src" / "mujian" / "web_dist", defer_startup=True,
            )
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertEqual(app.state.startup_info["phase"], "queued")
            client = TestClient(app)
            started = time.monotonic()
            while app.state.startup_info["phase"] != "done" and time.monotonic() - started < 5:
                time.sleep(0.02)
            self.assertEqual(app.state.startup_info["phase"], "done")
            self.assertEqual(app.state.startup_info["errors"], [])
            self.assertEqual(client.get("/api/startup-status").json()["phase"], "done")
            self.assertEqual(client.get("/api/health").json()["startup_phase"], "done")

    def test_incremental_release_bundle_structure(self):
        script = ROOT / "scripts" / "make_update_bundle.py"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            project = base / "project"
            project.mkdir()
            shutil.copy2(ROOT / "version.json", project / "version.json")
            app = base / "Interlude-win32-x64"
            for rel, text in {
                "Interlude.exe": "fake-launcher",
                "resources/update-config.json": "{}",
                "resources/app/main.cjs": "console.log('shell')",
                "resources/web/index.html": "<h1>幕间</h1>",
                "resources/templates/cleaning-pack-base/README.md": "template",
                "resources/backend/mujian-reader-server.exe": "fake-backend",
                "resources/backend/_internal/demo.txt": "onedir-runtime",
            }.items():
                p = app / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            out = base / "releases"
            subprocess.run([sys.executable, "-X", "utf8", str(script), "--app-dir", str(app), "--project-root", str(project), "--output-root", str(out)], check=True, capture_output=True)
            channel = out / "stable"
            version = channel / "1.1.10"
            latest = json.loads((channel / "latest.json").read_text(encoding="utf-8"))
            version_manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(latest, version_manifest)
            self.assertEqual(latest["name"], "Interlude")
            self.assertEqual(latest["version"], "1.1.10")
            self.assertEqual(latest["channel"], "stable")
            self.assertEqual(set(latest["components"]), {"shell", "web", "templates", "backend"})
            self.assertEqual(latest["components"]["web"]["target"], "resources/web")
            self.assertEqual(latest["components"]["backend"]["target"], "resources/backend")
            for name, meta in latest["components"].items():
                archive = channel / meta["url"]
                self.assertTrue(archive.is_file(), archive)
                self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), meta["sha256"])
                with zipfile.ZipFile(archive) as zf:
                    self.assertTrue(any(n.startswith(meta["target"]) for n in zf.namelist()), name)
            backend_zip = channel / latest["components"]["backend"]["url"]
            with zipfile.ZipFile(backend_zip) as zf:
                self.assertIn("resources/backend/mujian-reader-server.exe", zf.namelist())
                self.assertIn("resources/backend/_internal/demo.txt", zf.namelist())
            full = channel / latest["full"]["url"]
            self.assertTrue(full.is_file())
            with zipfile.ZipFile(full) as zf:
                names = zf.namelist()
                self.assertIn("Interlude-win32-x64/resources/web/index.html", names)
                self.assertIn("Interlude-win32-x64/resources/components.json", names)
                local = json.loads(zf.read("Interlude-win32-x64/resources/components.json"))
                self.assertEqual(local["version"], "1.1.10")
                self.assertEqual(set(local["components"]), {"shell", "web", "templates", "backend"})
            self.assertEqual(hashlib.sha256(full.read_bytes()).hexdigest(), latest["full"]["sha256"])
            gh_dir = base / "github-release" / "v1.1.10"
            gh_manifest = json.loads((gh_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(gh_manifest["github"]["repository"], "Shirakawa-Yuui/Interlude")
            self.assertEqual(gh_manifest["github"]["tag"], "v1.1.10")
            self.assertEqual(
                gh_manifest["github"]["check_url"],
                "https://github.com/Shirakawa-Yuui/Interlude/releases/latest/download/latest.json",
            )
            for meta in list(gh_manifest["components"].values()) + [gh_manifest["full"]]:
                self.assertTrue(meta["url"].startswith("https://github.com/Shirakawa-Yuui/Interlude/releases/download/v1.1.10/"))
                self.assertTrue((gh_dir / meta["url"].rsplit("/", 1)[-1]).is_file())

    def test_backend_build_uses_onedir(self):
        script = (ROOT / "scripts" / "build_desktop.ps1").read_text(encoding="utf-8")
        self.assertIn("--onedir", script)
        self.assertNotIn("--onefile", script)

    def test_startup_refresh_preserves_reading_position(self):
        workspace = (ROOT / "frontend" / "src" / "views" / "WorkspaceView.vue").read_text(encoding="utf-8")
        reader = (ROOT / "frontend" / "src" / "components" / "workspace" / "ReaderPane.vue").read_text(encoding="utf-8")
        self.assertIn("api.get<{ state?: ReadingSnapshot | null }>('/api/reading/state/latest')", workspace)
        self.assertIn("api.put('/api/reading/state', snapshot)", workspace)
        self.assertIn("await reloadAll(undefined, true)", workspace)
        self.assertIn("pendingRestoreState.value = restore", workspace)
        self.assertIn("function measureReadingState()", reader)
        self.assertIn("scrollToReadingAnchor(uid: string, ratio = 0.5)", reader)
        self.assertIn("restore.cursor_line_uid", reader)
        self.assertIn("__mujianFlushReadingState", workspace)

    def test_arrow_keys_only_scroll_reader(self):
        reader = (ROOT / "frontend" / "src" / "components" / "workspace" / "ReaderPane.vue").read_text(encoding="utf-8")
        self.assertIn("if (e.key === 'ArrowDown' || e.key === 'ArrowUp')", reader)
        self.assertNotIn("e.key === 'ArrowDown' || e.key === ']'", reader)
        self.assertIn("el.scrollTop += e.key === 'ArrowDown' ? step : -step", reader)

    def test_pinnable_items_support_order_and_row_drag(self):
        workspace = (ROOT / "frontend" / "src" / "views" / "WorkspaceView.vue").read_text(encoding="utf-8")
        sidebar = (ROOT / "frontend" / "src" / "components" / "workspace" / "WsLeftSidebar.vue").read_text(encoding="utf-8")
        rail = (ROOT / "frontend" / "src" / "components" / "workspace" / "WsRightRail.vue").read_text(encoding="utf-8")
        self.assertIn("api.put('/api/pin-order', { kind: payload.kind, game_id: payload.gameId, ids: payload.ids })", workspace)
        self.assertIn("function applyPinOrder(payload: PinOrderPayload)", workspace)
        self.assertIn("async function togglePinnedTarget(target: PinTarget)", workspace)
        self.assertIn('@toggle-pin="togglePinnedTarget" @reorder-pins="reorderPins"', workspace)
        self.assertIn('@reorder-pins="reorderPins"', workspace)
        self.assertIn("const selectedPinTarget = computed<PinTarget | null>", sidebar)
        self.assertIn("function onPinDragOver(row: TreeRow, e: DragEvent)", sidebar)
        self.assertIn("function pinnedGroupIds(kind: PinEntityKind, gameId: string)", sidebar)
        self.assertIn('emit(\'reorder-pins\', { kind: drag.kind, gameId: drag.gameId, ids: next })', sidebar)
        self.assertIn("pin-drop-line", sidebar)
        self.assertIn("function onPinDrop(kind: RailPinKind, id: string, pinned: boolean, e: DragEvent)", rail)
        self.assertIn('emit(\'reorder-pins\', { kind, ids: next })', rail)
        self.assertIn("pin-drop-line", rail)

    def test_hidden_lines_reader_and_toolbar_contract(self):
        reader = (ROOT / "frontend" / "src" / "components" / "workspace" / "ReaderPane.vue").read_text(encoding="utf-8")
        workspace = (ROOT / "frontend" / "src" / "views" / "WorkspaceView.vue").read_text(encoding="utf-8")
        analysis = (ROOT / "frontend" / "src" / "components" / "workspace" / "AnalysisPane.vue").read_text(encoding="utf-8")
        self.assertIn("async function loadHiddenBlocks()", reader)
        self.assertIn("async function hideSelectedLines()", reader)
        self.assertIn("async function showAllHiddenLines()", reader)
        self.assertIn("async function jumpToNextHidden()", reader)
        self.assertIn("hidden-lines-placeholder", reader)
        self.assertIn("已隐藏 {{ row.block.count }} 句台词", reader)
        self.assertIn("隐藏/显示", reader)
        self.assertIn("跳转到下一个隐藏位置", reader)
        self.assertIn("全部显示", reader)
        self.assertIn('@hidden-changed="onHiddenChanged"', workspace)
        self.assertIn("stale-progress", reader)
        self.assertIn("stale-progress", workspace)
        self.assertIn("hidden_count", analysis)

    def test_analysis_resets_character_when_game_changes(self):
        analysis = (ROOT / "frontend" / "src" / "components" / "workspace" / "AnalysisPane.vue").read_text(encoding="utf-8")
        self.assertIn("watch(() => props.gameId, () => {", analysis)
        self.assertIn("if (!visibleSpeakers.value.some((s) => s.character_id === selectedId.value))", analysis)


if __name__ == "__main__":
    unittest.main(verbosity=2)
