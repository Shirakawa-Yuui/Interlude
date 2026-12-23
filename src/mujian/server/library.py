"""阅读器标准包库：导入复制、删除、章节重命名/移除、用户配置快照。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any, Dict, List, Optional

from ..package_validator import PackageValidationError, validate_package_dir
from ..package_files import decompress_jsonl, filter_jsonl_by_scene
from .analytics import rebuild_preaggregates
from .db import utcnow
from .game_catalog import refresh_game_catalog
from .importer import (
    import_textpack,
    mark_package_imported,
    rebuild_fts_for_game,
    rebind_user_anchors,
)
from .containers import ContainerError, extract_zip_safely, write_directory_zip
from .store import LibraryStore, game_conn, shared_conn
from .work_database import create_empty_work_database, remove_work_database
from .read_indexes import bump_game_revision
from .reader_maintenance import cleanup_stale_game_reader_data, prune_orphan_hidden_lines


class LibraryError(ValueError):
    pass


_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def _safe_game_id(manifest: Dict[str, Any]) -> str:
    gid = str((manifest.get("game") or {}).get("id") or "")
    if not _SAFE_ID.match(gid) or gid in (".", ".."):
        raise LibraryError(f"标准包 game.id 不是安全的标识：{gid!r}")
    return gid


def _config_file(config_dir: Path, gid: str) -> Path:
    return config_dir / f"{gid}.json"


def _snapshot(conn: sqlite3.Connection, gid: str) -> Dict[str, Any]:
    def rows(sql: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in conn.execute(sql, (gid,)).fetchall()]

    return {
        "version": 1,
        "saved_at": utcnow(),
        "game_id": gid,
        "bookmarks": rows("SELECT * FROM bookmarks WHERE game_id=?"),
        "custom_scenes": rows("SELECT * FROM custom_scenes WHERE game_id=?"),
        "reading_progress": rows("SELECT * FROM reading_progress WHERE game_id=?"),
        "chapter_progress": rows("SELECT * FROM chapter_progress WHERE game_id=?"),
        "line_overrides": rows("SELECT * FROM line_overrides WHERE game_id=?"),
        "characters": rows("SELECT id, custom_name, note, is_favorite, is_pinned, color, color_custom FROM characters WHERE game_id=?"),
        "aliases": rows("SELECT game_id, character_id, alias, source, confidence, created_at FROM character_aliases WHERE game_id=? AND source='user'"),
        "game_pinned": int((conn.execute("SELECT is_pinned FROM games WHERE id=?", (gid,)).fetchone() or {"is_pinned": 0})["is_pinned"] or 0),
        "scene_pinned": rows("SELECT id, is_pinned FROM scenes WHERE game_id=?"),
    }


def _restore_snapshot(conn: sqlite3.Connection, gid: str, config_file: Path) -> Dict[str, Any]:
    if not config_file.exists():
        return {"restored": False, "counts": {}}
    data = json.loads(config_file.read_text(encoding="utf-8"))
    now = utcnow()
    for ch in data.get("characters", []):
        conn.execute(
            """UPDATE characters SET custom_name=?, note=?, is_favorite=?, is_pinned=?,
                      color=CASE WHEN ?=1 THEN ? ELSE color END,
                      color_custom=CASE WHEN ?=1 THEN 1 ELSE 0 END, updated_at=?
               WHERE game_id=? AND id=?""",
            (ch.get("custom_name"), ch.get("note") or "", 1 if ch.get("is_favorite") else 0, 1 if ch.get("is_pinned") else 0,
             1 if ch.get("color_custom") else 0, ch.get("color") or "#7c8b82", 1 if ch.get("color_custom") else 0,
             now, gid, ch.get("id")),
        )
    for a in data.get("aliases", []):
        if a.get("source") != "user":
            continue
        conn.execute(
            "INSERT OR IGNORE INTO character_aliases(game_id, character_id, alias, source, confidence, created_at) VALUES (?,?,?,?,?,?)",
            (gid, a["character_id"], a["alias"], "user", float(a.get("confidence", 1.0)), a.get("created_at") or now),
        )
    for b in data.get("bookmarks", []):
        conn.execute(
            """INSERT OR REPLACE INTO bookmarks
               (id, game_id, line_uid, folder, note, tags, fallback, anchor_status, pinned, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (b["id"], gid, b["line_uid"], "", b.get("note") or "", b.get("tags") or "[]", b.get("fallback"), "pending", 1 if b.get("pinned") else 0, b.get("created_at") or now, b.get("updated_at") or now),
        )
    for sc in data.get("custom_scenes", []):
        conn.execute(
            """INSERT OR REPLACE INTO custom_scenes
               (id, game_id, name, note, tags, color, start_line_uid, end_line_uid, end_scope,
                start_fallback, end_fallback, pinned, anchor_status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sc["id"], gid, sc["name"], sc.get("note") or "", sc.get("tags") or "[]", sc.get("color") or "#7c5bd3", sc["start_line_uid"], sc.get("end_line_uid"), sc.get("end_scope") or "scene", sc.get("start_fallback"), sc.get("end_fallback"), 1 if sc.get("pinned") else 0, "pending", sc.get("created_at") or now, sc.get("updated_at") or now),
        )
    for p in data.get("reading_progress", []):
        conn.execute("INSERT OR REPLACE INTO reading_progress(game_id,line_uid,updated_at) VALUES (?,?,?)", (gid, p["line_uid"], p.get("updated_at") or now))
    for p in data.get("chapter_progress", []):
        conn.execute("INSERT OR REPLACE INTO chapter_progress(game_id,scene_id,line_uid,updated_at) VALUES (?,?,?,?)", (gid, p["scene_id"], p["line_uid"], p.get("updated_at") or now))
    for ov in data.get("line_overrides", []):
        conn.execute(
            "INSERT OR REPLACE INTO line_overrides(line_uid,game_id,speaker_id,kind,note,text,base_text,updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (ov["line_uid"], gid, ov["speaker_id"], ov.get("kind"), ov.get("note") or "", ov.get("text"), ov.get("base_text"), ov.get("updated_at") or now),
        )
    if "game_pinned" in data:
        conn.execute("UPDATE games SET is_pinned=? WHERE id=?", (1 if data.get("game_pinned") else 0, gid))
    for sp in data.get("scene_pinned", []):
        conn.execute("UPDATE scenes SET is_pinned=? WHERE game_id=? AND id=?", (1 if sp.get("is_pinned") else 0, gid, sp.get("id")))
    counts = {
        "bookmarks": len(data.get("bookmarks", [])),
        "custom_scenes": len(data.get("custom_scenes", [])),
        "chapter_progress": len(data.get("chapter_progress", [])),
        "line_overrides": len(data.get("line_overrides", [])),
    }
    conn.execute("UPDATE characters SET line_count=COALESCE((SELECT COUNT(*) FROM lines l WHERE l.game_id=characters.game_id AND l.speaker_id=characters.id),0) WHERE game_id=?", (gid,))
    rebuild_fts_for_game(conn, gid)
    # 先应用覆盖再重建 FTS/统计（import_textpack 内部已经做过一次；这里覆盖后再刷新）。
    from .importer import _apply_overrides
    _apply_overrides(conn, gid)
    rebuild_fts_for_game(conn, gid)
    rebuild_preaggregates(conn, gid)
    rebind_user_anchors(conn, gid)
    cleanup_stale_game_reader_data(conn, gid)
    config_file.unlink(missing_ok=True)
    return {"restored": True, "counts": counts}


def import_standard_package(
    source_conn: Any, library_dir: Path | str, config_dir: Path | str, source: Path | str
) -> Dict[str, Any]:
    store = source_conn if isinstance(source_conn, LibraryStore) else None
    work_mode = bool(store is not None and store.work_enabled)
    conn = shared_conn(source_conn)
    source_path = Path(source).expanduser().resolve()
    lib = Path(library_dir).expanduser().resolve()
    lib.mkdir(parents=True, exist_ok=True)
    extracted_dir: Optional[Path] = None
    try:
        if source_path.is_file():
            if source_path.suffix.lower() != ".sct":
                raise LibraryError("请选择 .sct 标准文本包文件")
            extracted_dir = Path(tempfile.mkdtemp(prefix=".extracting-", dir=lib))
            try:
                extract_zip_safely(source_path, extracted_dir)
            except ContainerError as exc:
                raise LibraryError(str(exc))
            incoming = extracted_dir
        elif source_path.is_dir():
            # 仅保留内部测试 / 迁移入口；UI 只接受 .sct。
            incoming = source_path
        else:
            raise LibraryError("请选择 .sct 标准文本包文件")
        issues = validate_package_dir(incoming)
        if issues:
            first = issues[0]
            where = first.get("file", "") + (f":{first['line']}" if first.get("line") else "") + (f" [{first['field']}]" if first.get("field") else "")
            raise PackageValidationError(f"标准包校验失败：{where}：{first['message']}（共 {len(issues)} 个错误）", issues)
        manifest = json.loads((incoming / "manifest.json").read_text(encoding="utf-8"))
        gid = _safe_game_id(manifest)
        if conn.execute("SELECT 1 FROM games WHERE id=?", (gid,)).fetchone():
            raise LibraryError("这部作品已经在阅读器中；如需更新或重导，请先删除后再导入。")
        dest = lib / gid
        if dest.exists():
            raise LibraryError(f"阅读器库中已存在同 ID 的目录：{dest}。它可能是缺失配置的残留，请先确认。")
        temp = lib / f".importing-{gid}"
        if temp.exists():
            shutil.rmtree(temp)
        # 工作库是阅读器内部数据，不属于标准包；内部目录导入时也不能把它拷进新包。
        shutil.copytree(incoming, temp, ignore=shutil.ignore_patterns(
            "work.sqlite3", "work.sqlite3-wal", "work.sqlite3-shm", "work.sqlite3-journal"
        ))
        try:
            temp.replace(dest)
            from .library_read import cleanup_overlapping_scenes
            if work_mode:
                create_empty_work_database(lib, gid)
                wconn = store.for_game(gid)
                result = import_textpack(wconn, dest)
                restored = _restore_snapshot(wconn, gid, _config_file(Path(config_dir), gid))
                prune_orphan_hidden_lines(wconn, True)
                # 导入文本已在工作库连接上同时写过共享表；先提交释放共享库写锁，
                # 清理旧的重叠场景再单独执行（失败也不能把用户刚导入的包删掉）。
                store.commit()
                try:
                    cleanup_overlapping_scenes(store)
                    store.commit()
                except Exception:
                    store.rollback()
            else:
                result = import_textpack(conn, dest)
                restored = _restore_snapshot(conn, gid, _config_file(Path(config_dir), gid))
                prune_orphan_hidden_lines(conn, False)
                cleanup_overlapping_scenes(conn)
        except Exception:
            if work_mode:
                store.rollback()
                store.close_game(gid)
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            if temp.exists():
                shutil.rmtree(temp, ignore_errors=True)
            raise
        return {**result, "library_path": str(dest), "restored_config": restored, "copied_from": str(source_path)}
    finally:
        if extracted_dir is not None and extracted_dir.exists():
            shutil.rmtree(extracted_dir, ignore_errors=True)


def delete_game(
    source: Any,
    library_dir: Path | str,
    config_dir: Path | str,
    gid: str,
    delete_user_data: bool = False,
) -> Dict[str, Any]:
    store = source if isinstance(source, LibraryStore) else None
    work_mode = bool(store is not None and store.work_enabled)
    conn = shared_conn(source)
    game = conn.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    if not game:
        raise LibraryError("作品不存在")
    cfg_dir = Path(config_dir)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = _config_file(cfg_dir, gid)
    snapshot = _snapshot(conn, gid)
    counts = {
        "bookmarks": len(snapshot["bookmarks"]),
        "custom_scenes": len(snapshot["custom_scenes"]),
        "characters": len(snapshot["characters"]),
        "aliases": len(snapshot["aliases"]),
        "chapter_progress": len(snapshot["chapter_progress"]),
    }
    if delete_user_data:
        cfg_file.unlink(missing_ok=True)
    else:
        cfg_file.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if work_mode:
        store.close_game(gid)
        if store.has_work_database(gid):
            remove_work_database(store.library_root, gid)
    else:
        # 旧共享布局：清理共享库里的 FTS 行与重数据。
        conn.execute("DELETE FROM lines_fts WHERE rowid IN (SELECT id FROM lines WHERE game_id=?)", (gid,))
        conn.execute(
            "DELETE FROM analysis_cache WHERE substr(cache_key,1,length(?))=?", (gid + "|", gid + "|")
        )
        for table in ("lines", "speaker_stats", "timeline_buckets"):
            conn.execute(f"DELETE FROM {table} WHERE game_id=?", (gid,))
    for table in ("bookmarks", "custom_scenes", "reading_progress", "chapter_progress", "line_overrides", "character_aliases", "routes", "scenes"):
        conn.execute(f"DELETE FROM {table} WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM games WHERE id=?", (gid,))
    conn.execute("DELETE FROM game_catalog WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM line_directory WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM custom_scene_index WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM bookmark_line_cache WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM line_raw_context_files WHERE game_id=?", (gid,))
    lib = Path(library_dir).resolve()
    copy_dir = lib / gid
    package_deleted = False
    if copy_dir.exists() and copy_dir.is_dir() and copy_dir.parent == lib:
        shutil.rmtree(copy_dir)
        package_deleted = True
    return {
        "game_id": gid,
        "package_deleted": package_deleted,
        "deleted_user_data": bool(delete_user_data),
        "preserved_user_data": not delete_user_data,
        "counts": counts,
        "config_file": None if delete_user_data else str(cfg_file),
    }


def _library_package_dir(conn: sqlite3.Connection, library_dir: Path | str, gid: str) -> Path:
    game = conn.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    if not game:
        raise LibraryError("作品不存在")
    lib = Path(library_dir).resolve()
    p = (lib / gid).resolve()
    if p.parent != lib or not p.is_dir() or not (p / "manifest.json").is_file():
        raise LibraryError("阅读器库中的标准包副本不存在，无法修改章节。请重新导入。")
    return p


def export_standard_package(conn: sqlite3.Connection, library_dir: Path | str, gid: str, target_dir: Path | str) -> Dict[str, Any]:
    """把阅读器库中的标准包副本导出到用户选择的文件夹，不携带任何个人配置。"""
    game = conn.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    if not game:
        raise LibraryError("作品不存在")
    src = _library_package_dir(conn, library_dir, gid)
    raw_target = str(target_dir or "").strip()
    if not raw_target:
        raise LibraryError("请选择导出文件夹")
    try:
        root = Path(raw_target).expanduser().resolve()
    except OSError as exc:
        raise LibraryError(f"导出文件夹无效：{exc}")
    if not root.exists() or not root.is_dir():
        raise LibraryError("导出文件夹不存在，请选择已存在的文件夹")
    if root == src or src in root.parents:
        raise LibraryError("不能导出到阅读器库中的作品目录内部")
    slug = str(game["slug"] or gid)
    safe = re.sub(r'[\\/:*?"<>|]+', "_", slug).strip(" .") or gid
    candidate = root / f"{safe}.sct"
    n = 2
    while candidate.exists():
        candidate = root / f"{safe}-{n}.sct"
        n += 1
    file_count = 0
    try:
        with tempfile.TemporaryDirectory(prefix="mujian-export-") as td:
            staged = Path(td) / "package"
            shutil.copytree(src, staged, ignore=shutil.ignore_patterns(
                "work.sqlite3", "work.sqlite3-wal", "work.sqlite3-shm", "work.sqlite3-journal"
            ))
            # 库内 JSONL 可能是 gzip；导出的 .sct 必须是标准明文包。
            for jsonl_name in ("textpack.jsonl", "line_uid_map.jsonl"):
                decompress_jsonl(staged / jsonl_name)
            # 显示名 / 开发商是阅读器库内的用户可见覆盖；导出时写回标准包清单。
            # 角色昵称、颜色、书签、场景、进度等个人数据不在标准包文件里，因此不会被导出。
            manifest_path = staged / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_game = manifest.setdefault("game", {})
            manifest_game["display_name"] = str(game["display_name"] or manifest_game.get("display_name") or gid)
            manifest_game["developer"] = str(game["developer"] or "")
            manifest_game["slug"] = str(game["slug"] or manifest_game.get("slug") or safe)
            manifest_game["dir_path"] = str(candidate)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            file_count = sum(1 for p in staged.rglob("*") if p.is_file())
            write_directory_zip(staged, candidate)
    except Exception as exc:
        candidate.unlink(missing_ok=True)
        raise LibraryError(f"导出失败：{exc}")
    return {
        "export_path": str(candidate),
        "game_id": gid,
        "display_name": str(game["display_name"] or ""),
        "file_count": file_count,
    }


def rename_chapter(conn: sqlite3.Connection, library_dir: Path | str, gid: str, chapter_id: str, new_name: str) -> Dict[str, Any]:
    name = str(new_name or "").strip()[:80]
    if not name:
        raise LibraryError("章节名不能为空")
    pkg = _library_package_dir(conn, library_dir, gid)
    scene_row = conn.execute("SELECT * FROM scenes WHERE id=? AND game_id=?", (chapter_id, gid)).fetchone()
    if not scene_row:
        raise LibraryError("章节不存在")
    scenes_path = pkg / "scenes.json"
    obj = json.loads(scenes_path.read_text(encoding="utf-8"))
    found = False
    for sc in obj.get("scenes", []):
        if sc.get("id") == chapter_id:
            sc["name"] = name
            found = True
            break
    if not found:
        raise LibraryError("标准包的 scenes.json 中找不到该章节")
    scenes_path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    conn.execute("UPDATE scenes SET name=?, updated_at=? WHERE id=? AND game_id=?", (name, utcnow(), chapter_id, gid))
    mark_package_imported(conn, pkg, gid)
    return {"id": chapter_id, "game_id": gid, "name": name}


def delete_chapter(source: Any, library_dir: Path | str, config_dir: Path | str, gid: str, chapter_id: str) -> Dict[str, Any]:
    conn = game_conn(source, gid)
    pkg = _library_package_dir(conn, library_dir, gid)
    scene_row = conn.execute("SELECT * FROM scenes WHERE id=? AND game_id=?", (chapter_id, gid)).fetchone()
    if not scene_row:
        raise LibraryError("章节不存在")
    scenes_path = pkg / "scenes.json"
    scenes_obj = json.loads(scenes_path.read_text(encoding="utf-8"))
    kept_scenes = [sc for sc in scenes_obj.get("scenes", []) if sc.get("id") != chapter_id]
    if len(kept_scenes) == len(scenes_obj.get("scenes", [])):
        raise LibraryError("标准包的 scenes.json 中找不到该章节")
    lines_path = pkg / "textpack.jsonl"
    kept_count, removed, kept_review = filter_jsonl_by_scene(lines_path, chapter_id)
    removed_source_paths = [str(r[0] or "") for r in conn.execute(
        "SELECT DISTINCT source_path FROM lines WHERE game_id=? AND scene_id=?", (gid, chapter_id)
    ).fetchall()]
    scenes_obj["scenes"] = kept_scenes
    scenes_path.write_text(json.dumps(scenes_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_path = pkg / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    counts = manifest.setdefault("counts", {})
    counts["lines"] = kept_count
    counts["scenes"] = len(kept_scenes)
    if isinstance(manifest.get("quality"), dict):
        manifest["quality"]["review_lines"] = kept_review
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # V0.8 性能：不再删除整作品后 import_textpack 全量重导；只增量删除该章节的数据库行 / FTS。
    removed_rows = conn.execute(
        "SELECT id, line_uid FROM lines WHERE game_id=? AND scene_id=?", (gid, chapter_id)
    ).fetchall()
    removed_ids = [int(r["id"]) for r in removed_rows]
    removed_uids = [str(r["line_uid"]) for r in removed_rows]
    if removed_ids:
        conn.executemany("DELETE FROM lines_fts WHERE rowid=?", [(i,) for i in removed_ids])
    conn.execute("DELETE FROM line_overrides WHERE game_id=? AND line_uid IN (SELECT line_uid FROM lines WHERE game_id=? AND scene_id=?)", (gid, gid, chapter_id))
    conn.execute("DELETE FROM lines WHERE game_id=? AND scene_id=?", (gid, chapter_id))
    if removed_uids:
        conn.executemany("DELETE FROM line_directory WHERE line_uid=?", [(u,) for u in removed_uids])
    # 原文上下文表不需要为每次删章节重建；只有整份原文文件不再被任何剩余台词引用时才清掉。
    for source_path in removed_source_paths:
        still_used = conn.execute(
            "SELECT 1 FROM lines WHERE game_id=? AND source_path=? LIMIT 1", (gid, source_path)
        ).fetchone()
        if still_used is None:
            conn.execute(
                "DELETE FROM line_raw_context_files WHERE game_id=? AND source_path=?", (gid, source_path)
            )
    conn.execute("DELETE FROM chapter_progress WHERE game_id=? AND scene_id=?", (gid, chapter_id))
    conn.execute("DELETE FROM scenes WHERE id=? AND game_id=?", (chapter_id, gid))
    conn.execute("""
        UPDATE characters SET line_count=COALESCE(
          (SELECT COUNT(*) FROM lines l WHERE l.game_id=characters.game_id AND l.speaker_id=characters.id), 0
        ) WHERE game_id=?
        """, (gid,))
    # 删除章节后不阻塞请求重建全作品预聚合；清掉旧预聚合，分析接口会自动回退到实时计算并写缓存。
    conn.execute("DELETE FROM speaker_stats WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM timeline_buckets WHERE game_id=?", (gid,))
    conn.execute("DELETE FROM analysis_cache WHERE cache_key LIKE ?", (gid + "%",))
    try:
        conn.execute("DELETE FROM analysis_chapter_inputs WHERE game_id=? AND scene_id=?", (gid, chapter_id))
    except sqlite3.OperationalError:
        pass
    try:
        rebind_user_anchors(conn, gid)
    except Exception:
        pass
    try:
        mark_package_imported(conn, pkg, gid)
    except Exception:
        pass
    refresh_game_catalog(conn, gid)
    bump_game_revision(conn, gid)
    return {"game_id": gid, "chapter_id": chapter_id, "removed_lines": removed, "remaining_lines": kept_count, "remaining_chapters": len(kept_scenes)}
