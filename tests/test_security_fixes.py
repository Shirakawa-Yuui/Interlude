"""V-01/V-02/V-04/V-06 回归：tooltip 输出、路径边界、清洗输出与报告端点。"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient  # noqa: E402

from mujian.server.app import create_app  # noqa: E402
from mujian.server.app import _safe_source_context  # noqa: E402
from mujian.server.containers import ContainerError, write_directory_zip  # noqa: E402


def _write_package(root: Path, gid: str, rows: list[dict], scenes: list[tuple[str, str, int]]) -> Path:
    p = root / gid
    p.mkdir(parents=True)
    route_id = f"r_{gid}"
    lines = []
    for r in rows:
        gidx = int(r["gidx"])
        text = str(r["text"])
        lines.append({
            "line_uid": r["uid"], "game_id": gid, "scene_id": r["scene"], "route_id": route_id,
            "speaker_id": r["speaker"], "kind": r.get("kind", "dialogue"), "gidx": gidx,
            "order_in_scene": gidx, "order_in_file": gidx, "text": text, "raw_text": r.get("raw_text", text),
            "char_count": len(text), "sentence_count": 1, "needs_review": False,
            "source_path": r.get("source_path", f"{r['scene']}.txt"),
            "source_line_start": int(r.get("start", gidx + 1)),
            "source_line_end": int(r.get("end", gidx + 1)),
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
    chars = [
        {"id": "c1", "game_id": gid, "canonical_name": "主角", "color": "#334455"},
        {"id": "n1", "game_id": gid, "canonical_name": "旁白", "is_special": True, "is_builtin": True, "color": "#808080"},
    ]
    manifest = {
        "format": "mujian.textpack", "format_version": 3,
        "game": {"id": gid, "display_name": "安全回归测试", "slug": gid, "dir_path": str(p)},
        "counts": {"lines": len(lines), "chars": sum(x["char_count"] for x in lines), "scenes": len(scenes), "characters": len(chars)},
    }
    (p / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (p / "characters.json").write_text(json.dumps({"characters": chars}, ensure_ascii=False), encoding="utf-8")
    (p / "scenes.json").write_text(json.dumps({
        "routes": [{"id": route_id, "game_id": gid, "name": "主线", "order": 0}], "scenes": scene_objs,
    }, ensure_ascii=False), encoding="utf-8")
    (p / "textpack.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8",
    )
    return p


def _make_app(base: Path, data: Path):
    return create_app(
        data_dir=data, dist_dir=base / "empty-dist", auto_import=True,
        web_dir=ROOT / "src" / "mujian" / "web_dist",
    )


class SecurityFixTests(unittest.TestCase):
    def test_v01_tooltip_uses_plain_richtext_and_spa_csp_header(self):
        pane = (ROOT / "frontend" / "src" / "components" / "workspace" / "AnalysisPane.vue").read_text(encoding="utf-8")
        script = pane.split('<script setup lang="ts">', 1)[1].split("</script>", 1)[0]
        self.assertIn("renderMode: 'richText'", script)
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("<div", script, "tooltip formatter 不应再拼 HTML 字符串")
        vite = (ROOT / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", vite)
        self.assertIn("script-src 'self'", vite)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            web = base / "web"
            web.mkdir()
            (web / "index.html").write_text("<!doctype html><title>spa</title>", encoding="utf-8")
            app = create_app(
                data_dir=base / "data", dist_dir=base / "empty-dist", auto_import=False, web_dir=web,
            )
            client = TestClient(app)
            res = client.get("/")
            self.assertEqual(res.status_code, 200)
            csp = res.headers.get("content-security-policy", "")
            self.assertIn("script-src 'self'", csp)
            self.assertIn("object-src 'none'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertEqual(res.headers.get("x-content-type-options"), "nosniff")

    def test_v02_source_context_is_contained_and_bounded(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            library = base / "library"
            game_dir = library / "g1"
            (game_dir / "src").mkdir(parents=True)
            canary = base / "canary.txt"
            canary.write_text("CANARY_SECRET_SHOULD_NOT_LEAK\n", encoding="utf-8")
            doc = game_dir / "src" / "doc.txt"
            doc.write_text("\n".join(f"line-{i}" for i in range(1, 221)) + "\n", encoding="utf-8")
            bad_paths = [
                str(canary), "../../canary.txt", "..\\..\\canary.txt", "C:/Windows/win.ini",
                "//server/share/x.txt", "src/doc.txt:ads", "src/doc.txt\x00", "src/../src/doc.txt",
            ]
            for bad in bad_paths:
                self.assertEqual(_safe_source_context(library, "g1", bad, 1, 1), [], bad)
            good = _safe_source_context(library, "g1", "src/doc.txt", 100, 100)
            self.assertEqual([x["line_no"] for x in good], list(range(95, 106)))
            bounded = _safe_source_context(library, "g1", "src/doc.txt", 1, 100000)
            self.assertEqual(len(bounded), 80)
            self.assertEqual(bounded[0]["text"], "line-1")
            self.assertEqual(bounded[-1]["text"], "line-80")
            # 目录外的路径即使作品目录本身在库内也不能读。
            self.assertEqual(_safe_source_context(library, "g1", "../canary.txt", 1, 1), [])

    def test_v02_import_records_real_library_dir_and_detail_does_not_leak(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            data = base / "data"
            library = data / "library"
            canary_dir = base / "outside"
            canary_dir.mkdir()
            canary = canary_dir / "secret.txt"
            canary.write_text("CANARY_SECRET_ABS_PATH\n", encoding="utf-8")
            pkg = _write_package(library, "g_evil", [
                {"uid": "L1_evilab", "scene": "s1", "speaker": "c1", "gidx": 0, "text": "恶意绝对路径",
                 "raw_text": "恶意绝对路径原文", "source_path": str(canary), "start": 1, "end": 1},
                {"uid": "L2_evilab", "scene": "s1", "speaker": "c1", "gidx": 1, "text": "恶意相对路径",
                 "raw_text": "恶意相对路径原文", "source_path": "../../outside/secret.txt", "start": 1, "end": 1},
                {"uid": "L3_evilab", "scene": "s1", "speaker": "c1", "gidx": 2, "text": "合法包内文件",
                 "raw_text": "合法包内文件原文", "source_path": "src/inside.txt", "start": 5, "end": 5},
            ], [("s1", "唯一章", 0)])
            (pkg / "src").mkdir()
            (pkg / "src" / "inside.txt").write_text(
                "\n".join(f"inside-line-{i}" for i in range(1, 21)) + "\n", encoding="utf-8",
            )
            manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
            manifest["game"]["dir_path"] = str(canary_dir)
            (pkg / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

            app = _make_app(base, data)
            self.assertEqual(app.state.startup_info["errors"], [])
            conn = sqlite3.connect(data / "mujian.sqlite3")
            try:
                dir_path = conn.execute("SELECT dir_path FROM games WHERE id='g_evil'").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(Path(dir_path).resolve(), (library / "g_evil").resolve())
            client = TestClient(app)
            for uid in ("L1_evilab", "L2_evilab"):
                res = client.get(f"/api/lines/{uid}")
                self.assertEqual(res.status_code, 200, res.text)
                text = json.dumps(res.json(), ensure_ascii=False)
                self.assertNotIn("CANARY_SECRET", text)
            good = client.get("/api/lines/L3_evilab").json()["line"]["raw_context"]
            self.assertEqual([x["line_no"] for x in good], list(range(1, 11)))
            self.assertIn("inside-line-5", [x["text"] for x in good])

    def test_v04_cleaning_contains_slug_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td).resolve()
            input_dir = root / "input"
            input_dir.mkdir()
            (input_dir / "input.txt").write_text("A harmless sample line.\n", encoding="utf-8")
            rulepack = {
                "format": "mujian.rulepack", "format_version": 1, "id": "security_fix_pack",
                "name": "Security Fix Pack", "layout": "PLAIN_NARRATION", "encoding": "auto",
                "steps": [{
                    "id": "all", "match": "^(?P<text>.+)$", "action": "emit",
                    "speaker": "NARRATION", "kind": "narration", "confidence": 0.9,
                }],
            }
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("rulepack.json", json.dumps(rulepack, ensure_ascii=False))
                zf.writestr("manifest.json", '{"format":"mujian.cleaning-pack","format_version":1}')
            app = create_app(
                data_dir=root / "data", dist_dir=root / "empty-seed", library_dir=root / "library",
                config_dir=root / "configs", web_dir=root / "empty-web", auto_import=False,
            )
            client = TestClient(app)
            pack = client.post(
                "/api/cleaning/packs",
                json={"content_base64": base64.b64encode(buf.getvalue()).decode("ascii")},
            )
            self.assertEqual(pack.status_code, 200, pack.text)
            pack_id = pack.json()["pack"]["id"]
            escaped_dir = root / "outside-staging"
            run = client.post("/api/cleaning/run", json={
                "pack_id": pack_id, "input_dir": str(input_dir), "mode": "clean_and_load",
                "slug": str(escaped_dir), "display_name": "安全清洗测试",
            })
            self.assertEqual(run.status_code, 200, run.text)
            self.assertFalse(escaped_dir.exists(), "恶意 slug 不应在暂存根目录之外创建文件")
            self.assertNotIn("..", str(run.json().get("library_path", "")))

            existing = root / "keep.sct"
            existing.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
            res = client.post("/api/cleaning/run", json={
                "pack_id": pack_id, "input_dir": str(input_dir), "mode": "clean",
                "output_path": str(existing), "display_name": "安全清洗测试",
            })
            self.assertEqual(res.status_code, 422, res.text)
            self.assertEqual(existing.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

            src = root / "zip-src"
            src.mkdir()
            (src / "x.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(ContainerError):
                write_directory_zip(src, existing)
            self.assertEqual(existing.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

    def test_v06_report_endpoint_is_removed(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            data = base / "data"
            library = data / "library"
            pkg = _write_package(library, "g_report", [
                {"uid": "L1_rep000", "scene": "s1", "speaker": "c1", "gidx": 0, "text": "普通台词"},
            ], [("s1", "唯一章", 0)])
            (pkg / "report.html").write_text("<script>window.__PWNED__=1</script>", encoding="utf-8")
            app = _make_app(base, data)
            self.assertEqual(app.state.startup_info["errors"], [])
            client = TestClient(app)
            res = client.get("/api/games/g_report/report")
            self.assertEqual(res.status_code, 404)
            self.assertNotIn("<script>", res.text)

    def test_v05_launcher_and_desktop_hardening_static(self):
        launcher = (ROOT / "desktop" / "reader" / "launcher" / "InterludeLauncher.cs").read_text(encoding="utf-8")
        self.assertNotIn("--no-sandbox", launcher)
        main = (ROOT / "desktop" / "reader" / "main.cjs").read_text(encoding="utf-8")
        for needle in (
            "will-navigate", "will-redirect", "setPermissionRequestHandler", "senderFrame",
            "isTrustedAppUrl", "isAllowedExternalUrl", "isAllowedPermission",
        ):
            self.assertIn(needle, main)
        pkg = json.loads((ROOT / "desktop" / "reader" / "package.json").read_text(encoding="utf-8"))
        self.assertNotIn("33.", pkg["devDependencies"]["electron"])
        self.assertGreaterEqual(int(pkg["devDependencies"]["electron"].split(".")[0]), 45)
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('node-version: "22.12.0"', workflow)

    def test_v05_desktop_security_node_tests(self):
        if not shutil_which("node"):
            self.skipTest("需要 Node.js 运行桌面安全单元测试")
        proc = subprocess.run(
            ["node", str(ROOT / "tests" / "desktop-security.test.cjs")],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


def shutil_which(name: str):
    from shutil import which
    return which(name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
