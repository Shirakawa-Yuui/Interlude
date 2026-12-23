"""FastAPI 本地服务：全部 /api 端点与已构建前端的静态托管。"""

from __future__ import annotations

import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import threading
import time
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote
import uuid
import webbrowser

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
import anyio
import uvicorn

from .. import __version__
from ..package_validator import PackageValidationError, validate_package_dir
from .analytics import (
    ScopeError,
    analysis_payload,
    line_ids_in_index_range,
    rebuild_preaggregates,
)
from .analysis_cache import cached_analysis_payload
from .character_meta import assign_all_default_colors
from .cleaning import (
    CleaningError,
    add_cleaning_pack,
    delete_cleaning_pack,
    discover_cleaning_input,
    export_cleaning_template,
    list_cleaning_packs,
    reorder_cleaning_packs,
    run_cleaning,
    update_cleaning_pack,
)
from .game_catalog import refresh_game_catalog, refresh_stale_game_catalogs, seed_game_catalog_from_manifests
from .hidden import (
    HiddenLinesError,
    chapter_hidden_blocks,
    hidden_uid_set,
    hide_line_uids,
    show_all_hidden,
    unhide_line_uids,
)
from .line_visibility import not_hidden
from .db import connect, init_db, utcnow
from .importer import (
    fallback_for_line,
    import_all_packages,
    import_textpack,
    rebuild_fts_for_game,
    rebind_user_anchors,
    refresh_character_search,
    resolve_package_dir,
)
from .library import (
    LibraryError,
    delete_chapter,
    delete_game,
    export_standard_package,
    import_standard_package,
    rename_chapter,
)
from .library_read import (
    cleanup_overlapping_scenes,
    find_scene_overlap,
    game_chapters,
    library_tree,
    rail_bookmarks,
    rail_scenes,
    scene_gidx_range,
    scene_markers,
)
from .reader_search import reader_search
from .service import (
    _lookup_chars,
    _lookup_games,
    _lookup_scenes,
    clean_tags,
    custom_scene_public,
    export_bookmarks,
    fetch_line_public,
    fetch_lines_public,
    game_characters,
    get_bookmarks,
    get_custom_scenes,
    get_game_detail,
    get_games,
    jload,
    line_public,
    search_lines,
    single_character,
    _scene_export_rows,
)
from .store import LibraryStore, SwitchGate
from .text_edit import TextEditError, line_text_meta, restore_line_text, save_line_text
from .read_indexes import bump_game_revision
from .reader_maintenance import cleanup_stale_reader_data
from .raw_context import load_context as load_line_raw_context
from .storage_optimize import optimize_library_storage
from .work_database import (
    WORK_LAYOUT,
    activate_work_databases,
    rollback_work_databases,
    storage_layout,
    work_database_auto_disabled,
)


_KINDS = {"dialogue", "narration", "choice", "system"}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SPA_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _download(content: str, media_type: str, filename: str) -> Response:
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def _manifest(conn, game_id: str) -> Dict[str, Any]:
    row = conn.execute("SELECT manifest_json FROM games WHERE id=?", (game_id,)).fetchone()
    if not row:
        return {}
    return jload(row["manifest_json"], {})


_MAX_SOURCE_FILE_BYTES = 8 * 1024 * 1024
_MAX_SOURCE_CONTEXT_LINES = 80


def _safe_source_context(
    library_root: Path, game_id: str, source_path: Any, start_line: Any, end_line: Any
) -> List[Dict[str, Any]]:
    """只从 library/<game_id>/ 标准包副本内读取受限的原句上下文。

    manifest 的 dir_path 与 source_path 都是不可信包字段：读取根始终取服务端
    管理的库副本目录，拒绝绝对路径、盘符/UNC、ADS、NUL 与 ..，并在 resolve()
    后再次确认仍位于作品目录内。超限文件退回到 textpack 自带的 raw_text。
    """
    raw_path = str(source_path or "")
    if not raw_path or "\x00" in raw_path or "\n" in raw_path or "\r" in raw_path:
        return []
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("//") or ":" in normalized:
        return []
    if PureWindowsPath(raw_path).drive or PureWindowsPath(raw_path).is_absolute():
        return []
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return []
    root = (Path(library_root) / str(game_id)).resolve()
    try:
        candidate = root.joinpath(*parts).resolve()
    except (OSError, RuntimeError):
        return []
    if candidate != root and root not in candidate.parents:
        return []
    try:
        if not candidate.is_file() or candidate.stat().st_size > _MAX_SOURCE_FILE_BYTES:
            return []
        try:
            start = int(start_line or 1)
        except (TypeError, ValueError):
            start = 1
        try:
            end = int(end_line or start)
        except (TypeError, ValueError):
            end = start
        start = max(1, start)
        end = max(start, end)
        first = max(1, start - 5)
        last_requested = end + 5
        last_cap = first + _MAX_SOURCE_CONTEXT_LINES - 1
        out: List[Dict[str, Any]] = []
        with candidate.open("r", encoding="utf-8", errors="replace") as fh:
            for line_no, raw in enumerate(fh, 1):
                if line_no < first:
                    continue
                if line_no > last_cap or line_no > last_requested:
                    break
                out.append({"line_no": line_no, "text": raw.rstrip("\r\n")})
        return out
    except (OSError, ValueError, TypeError):
        return []


def _require_game(conn, game_id: str):
    row = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="作品不存在")
    return row


def _require_line(conn, line_uid: str):
    row = conn.execute("SELECT * FROM lines WHERE line_uid=?", (line_uid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="台词不存在，或锚点待确认")
    return row


def _one_character(conn, game_id: str, character_id: str) -> Dict[str, Any]:
    item = single_character(conn, game_id, character_id)
    if not item:
        raise HTTPException(status_code=404, detail="角色不存在")
    return item


def _update_character_counts(conn, game_id: str) -> None:
    conn.execute(
        f"""
        UPDATE characters SET line_count=COALESCE(
          (SELECT COUNT(*) FROM lines l WHERE l.game_id=characters.game_id AND l.speaker_id=characters.id AND {not_hidden('l')}), 0
        ) WHERE game_id=?
        """,
        (game_id,),
    )


def _apply_override(
    conn, line_uid: str, speaker_id: str, kind: Optional[str], note: str
) -> int:
    line = _require_line(conn, line_uid)
    gid = str(line["game_id"])
    target = conn.execute(
        "SELECT 1 FROM characters WHERE game_id=? AND id=?", (gid, speaker_id)
    ).fetchone()
    if not target:
        raise HTTPException(status_code=422, detail="目标说话人不存在")
    if kind is not None and kind not in _KINDS:
        raise HTTPException(status_code=422, detail="kind 必须是 dialogue / narration / choice / system")
    now = utcnow()
    conn.execute(
        """
        INSERT INTO line_overrides (line_uid, game_id, speaker_id, kind, note, updated_at)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(line_uid) DO UPDATE SET
          game_id=excluded.game_id, speaker_id=excluded.speaker_id, kind=excluded.kind,
          note=excluded.note, updated_at=excluded.updated_at
        """,
        (line_uid, gid, speaker_id, kind, note or "", now),
    )
    if kind:
        conn.execute(
            "UPDATE lines SET speaker_id=?, kind=?, needs_review=0, review_reasons='[]', overridden=1, override_note=? WHERE line_uid=?",
            (speaker_id, kind, note or "", line_uid),
        )
    else:
        conn.execute(
            "UPDATE lines SET speaker_id=?, needs_review=0, review_reasons='[]', overridden=1, override_note=? WHERE line_uid=?",
            (speaker_id, note or "", line_uid),
        )
    return gid


def _validate_scene_bounds(conn, game_id: str, start_uid: str, end_uid: Optional[str]):
    start = conn.execute(
        "SELECT * FROM lines WHERE line_uid=? AND game_id=?", (start_uid, game_id)
    ).fetchone()
    if not start:
        raise HTTPException(status_code=422, detail="场景起点锚点不存在")
    end = None
    if end_uid:
        end = conn.execute(
            "SELECT * FROM lines WHERE line_uid=? AND game_id=?", (end_uid, game_id)
        ).fetchone()
        if not end:
            raise HTTPException(status_code=422, detail="场景终点锚点不存在")
        if int(end["gidx"]) <= int(start["gidx"]):
            raise HTTPException(status_code=422, detail="起止相同或倒序：终点必须晚于起点，且终点本身不包含在场景内")
    return start, end


def _assert_no_scene_overlap(conn, game_id: str, start_line: Any, end_line: Any, scope: str, exclude_id: Optional[str] = None) -> None:
    try:
        sg, eg = scene_gidx_range(conn, game_id, start_line, end_line, scope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    hit = find_scene_overlap(conn, game_id, sg, eg, exclude_id=exclude_id)
    if hit:
        raise HTTPException(status_code=409, detail=f"选区与已有场景「{hit['name']}」重叠；每句台词只能属于一个场景")


def create_app(
    data_dir: Optional[Path | str] = None,
    dist_dir: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
    web_dir: Optional[Path | str] = None,
    auto_import: bool = True,
    library_dir: Optional[Path | str] = None,
    config_dir: Optional[Path | str] = None,
    defer_startup: Optional[bool] = None,
) -> FastAPI:
    root = _PROJECT_ROOT
    data_root = Path(data_dir or os.environ.get("MUJIAN_DATA_DIR") or root / "data").expanduser().resolve()
    dist_root = Path(dist_dir or os.environ.get("MUJIAN_DIST_DIR") or root / "assets" / "standard-packages").expanduser().resolve()
    db_file = Path(db_path).expanduser().resolve() if db_path else data_root / "mujian.sqlite3"
    web_root = Path(web_dir or os.environ.get("MUJIAN_WEB_DIR") or (Path(__file__).resolve().parents[1] / "web_dist")).expanduser().resolve()
    library_root = Path(library_dir or os.environ.get("MUJIAN_LIBRARY_DIR") or data_root / "library").expanduser().resolve()
    config_root = Path(config_dir or os.environ.get("MUJIAN_CONFIG_DIR") or data_root / "configs").expanduser().resolve()
    data_root.mkdir(parents=True, exist_ok=True)
    library_root.mkdir(parents=True, exist_ok=True)
    config_root.mkdir(parents=True, exist_ok=True)
    init_db(db_file)
    catalog_seed_error = ""
    try:
        seed_conn = connect(db_file)
        try:
            seed_game_catalog_from_manifests(seed_conn)
            seed_conn.commit()
        finally:
            seed_conn.close()
    except Exception as exc:
        catalog_seed_error = str(exc)

    startup_info: Dict[str, Any] = {"import": None, "errors": [], "phase": "pending", "deferred": False, "started_at": None, "finished_at": None}
    switch_gate = SwitchGate()
    if catalog_seed_error:
        startup_info["errors"].append("catalog seed: " + catalog_seed_error)

    def run_startup_work() -> None:
        """导入缓存校验与启动维护。可同步执行，也可在服务开始响应后放到后台。"""
        startup_info["phase"] = "running"
        startup_info["started_at"] = time.time()
        try:
            if auto_import:
                # 首次启动/测试：如果库为空但本地有示例标准包，则把有效标准包复制进库。
                existing_lib = [c for c in library_root.iterdir() if c.is_dir() and (c / "manifest.json").is_file()]
                if not existing_lib and dist_root.exists() and dist_root.resolve() != library_root:
                    for src in sorted(c for c in dist_root.iterdir() if c.is_dir() and (c / "manifest.json").is_file()):
                        if validate_package_dir(src):
                            continue
                        gid = str(json.loads((src / "manifest.json").read_text(encoding="utf-8")).get("game", {}).get("id", ""))
                        if not gid or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", gid):
                            continue
                        dest = library_root / gid
                        if not dest.exists():
                            try:
                                shutil.copytree(src, dest)
                            except OSError as exc:
                                startup_info["errors"].append(f"seed copy {src}: {exc}")
                store = LibraryStore.open(db_file, library_root)
                try:
                    startup_info["import"] = import_all_packages(store, library_root)
                    store.commit()
                except Exception as exc:  # 启动不应因一份坏文本包而彻底不可用。
                    store.rollback()
                    startup_info["errors"].append(str(exc))
                finally:
                    store.close()
            switch = os.environ.get("MUJIAN_WORK_DB", "").strip().lower()
            # 自动迁移/回退独占数据库布局：等待已进入的请求结束，阻止新请求在
            # 复制期间写入旧共享库，避免“迁移后这些修改消失”。
            with switch_gate.exclusive():
                try:
                    if switch in ("rollback", "legacy"):
                        startup_info["work_db"] = rollback_work_databases(db_file, library_root)
                    elif switch in ("0", "off", "shared", "disable", "disabled"):
                        pass  # 本次启动跳过自动切换（也不主动回退已有 v2）。
                    else:
                        force = switch in ("1", "activate", "v2", "on", "force")
                        aconn = sqlite3.connect(db_file)
                        try:
                            active = storage_layout(aconn) == WORK_LAYOUT
                            opted_out = work_database_auto_disabled(aconn)
                        finally:
                            aconn.close()
                        # 默认开启 v2；回退过的库保持旧布局，除非显式强制启用。
                        if not active and (force or not opted_out):
                            startup_info["work_db"] = activate_work_databases(db_file, library_root)
                except Exception as exc:
                    startup_info["errors"].append(f"work-db switch: {exc}")
            # 启动维护（与 v1.0.7 一样不阻塞窗口）：清理旧的重叠场景；给非自定义角色
            # 分配不重复默认色（系统桶统一灰）。自定义颜色 color_custom=1 永不被覆盖。
            try:
                mstore = LibraryStore.open(db_file, library_root)
                try:
                    startup_info["stale_reader_refs"] = cleanup_stale_reader_data(mstore)
                    mstore.commit()
                    startup_info["removed_overlapping_scenes"] = cleanup_overlapping_scenes(mstore)
                    startup_info["recolored_characters"] = assign_all_default_colors(mstore.shared)
                    # 释放共享连接上的写事务，再由工作库连接写回目录摘要。
                    mstore.commit()
                    startup_info["catalog_refreshed"] = refresh_stale_game_catalogs(mstore)
                    mstore.commit()
                    startup_info["storage_optimization"] = optimize_library_storage(mstore)
                    mstore.commit()
                finally:
                    mstore.close()
            except Exception as exc:
                startup_info["errors"].append(f"maintenance: {exc}")
        except Exception as exc:
            startup_info["errors"].append(f"startup: {exc}")
        finally:
            startup_info["finished_at"] = time.time()
            startup_info["phase"] = "done"

    if defer_startup is None:
        defer_startup = os.environ.get("MUJIAN_DEFER_STARTUP") == "1"
    if defer_startup:
        startup_info["phase"] = "queued"
        startup_info["deferred"] = True

        def delayed_startup() -> None:
            # 先给窗口首帧和作品目录查询让出时间；导入/重建随即在后台继续。
            try:
                delay = float(os.environ.get("MUJIAN_DEFER_STARTUP_DELAY", "2.5"))
            except ValueError:
                delay = 2.5
            time.sleep(max(0.0, delay))
            run_startup_work()

        threading.Thread(target=delayed_startup, name="interlude-startup", daemon=True).start()
    else:
        run_startup_work()

    app = FastAPI(title="幕间 API", version=__version__, description="幕间（Interlude）")
    app.state.db_file = db_file
    app.state.data_root = data_root
    app.state.dist_root = dist_root
    app.state.library_root = library_root
    app.state.config_root = config_root
    app.state.web_root = web_root
    app.state.startup_info = startup_info
    app.state.work_switch_gate = switch_gate
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def work_layout_gate(request, call_next):
        """自动迁移期间让数据请求等待；health / startup-status 始终可响应。"""
        path = request.url.path
        guarded = (
            request.method != "OPTIONS"
            and path.startswith("/api/")
            and path not in ("/api/health", "/api/startup-status")
        )
        if guarded:
            await anyio.to_thread.run_sync(switch_gate.enter)
        try:
            return await call_next(request)
        finally:
            if guarded:
                switch_gate.leave()

    @app.middleware("http")
    async def browser_security_headers(request, call_next):
        """给 SPA 与静态资源加 CSP / nosniff；不干扰 /docs、/openapi 与 /api JSON。"""
        response = await call_next(request)
        path = request.url.path
        if not path.startswith("/api/") and not path.startswith("/docs") and path not in ("/redoc", "/openapi.json"):
            response.headers.setdefault("Content-Security-Policy", _SPA_CSP)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    def get_conn() -> Iterator[Any]:
        conn = connect(app.state.db_file)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_store() -> Iterator[LibraryStore]:
        store = LibraryStore.open(app.state.db_file, app.state.library_root)
        try:
            yield store
            store.commit()
        except Exception:
            store.rollback()
            raise
        finally:
            store.close()

    def _line_conn(store: LibraryStore, line_uid: str):
        conn = store.line_connection(line_uid)
        if conn is None:
            raise HTTPException(status_code=404, detail="台词不存在，或锚点待确认")
        return conn

    @app.get("/api/health")
    def health():
        # 健康检查不经过迁移闸门：自动迁移时它仍需即时响应，桌面端才能先显示窗口。
        # 只做只读 SELECT；WAL 下写事务进行中仍可读取旧快照，不会损坏数据。
        conn = sqlite3.connect(str(app.state.db_file), timeout=2.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 2000")
        try:
            games = int(conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])
            lines = int(conn.execute("SELECT COALESCE(SUM(line_count),0) FROM game_catalog").fetchone()[0])
            meta = conn.execute("SELECT value FROM meta WHERE key='last_rebind_report'").fetchone()
            return {
                "status": "ok",
                "version": __version__,
                "games": games,
                "lines": lines,
                "db": str(app.state.db_file),
                "dist_root": str(app.state.dist_root),
                "last_rebind": jload(meta["value"], {}) if meta else None,
                "startup_errors": startup_info["errors"],
                "startup_phase": startup_info.get("phase", "done"),
            }
        finally:
            conn.close()

    @app.get("/api/startup-status")
    def startup_status():
        return {
            "phase": startup_info.get("phase", "done"),
            "deferred": bool(startup_info.get("deferred")),
            "errors": startup_info.get("errors", []),
            "started_at": startup_info.get("started_at"),
            "finished_at": startup_info.get("finished_at"),
        }

    @app.get("/api/overview")
    def overview(store=Depends(get_store)):
        games = get_games(store)
        # 只取最近 4 条/4 个的轻量装配；计数直接走共享库，不调用两个全量详情函数。
        bm = get_bookmarks(store, _limit=4, _facets=False)
        scenes = get_custom_scenes(store, _limit=4)
        shared = store.shared
        scene_total = int(shared.execute("SELECT COUNT(*) FROM custom_scenes").fetchone()[0])
        chars = int(store.shared.execute("SELECT COUNT(*) FROM characters WHERE is_builtin=0 AND line_count>0").fetchone()[0])
        return {
            "stats": {
                "games": len(games),
                "lines": sum(g["line_count"] for g in games),
                "characters": chars,
                "bookmarks": bm["total"],
                "custom_scenes": scene_total,
                "review_lines": sum(g["review_lines"] for g in games),
            },
            "games": games,
            "recent_bookmarks": bm["items"][:4],
            "upcoming_scenes": scenes[:4],
        }

    @app.get("/api/games")
    def games(store=Depends(get_store)):
        return {"items": get_games(store)}

    @app.get("/api/library/tree")
    def library_tree_api(conn=Depends(get_conn)):
        return library_tree(conn)

    @app.get("/api/games/{game_id}/hidden-lines")
    def game_hidden_lines(game_id: str, chapter_id: str = Query(...), store=Depends(get_store)):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        if not conn.execute("SELECT 1 FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)).fetchone():
            raise HTTPException(status_code=404, detail="章节不存在")
        blocks = chapter_hidden_blocks(conn, game_id, chapter_id)
        return {"chapter_id": chapter_id, "blocks": blocks, "count": sum(int(b["count"]) for b in blocks)}

    @app.post("/api/hidden-lines")
    def hidden_lines_update(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        game_id = str(payload.get("game_id") or "").strip()
        _require_game(store.shared, game_id)
        try:
            if bool(payload.get("hidden", True)):
                result = hide_line_uids(store, game_id, payload.get("line_uids"))
            else:
                result = unhide_line_uids(store, game_id, payload.get("line_uids"))
        except HiddenLinesError as exc:
            store.rollback()
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception:
            store.rollback()
            raise
        store.commit()
        return {"ok": True, **result}

    @app.post("/api/hidden-lines/show-all")
    def hidden_lines_show_all(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        game_id = str(payload.get("game_id") or "").strip()
        _require_game(store.shared, game_id)
        chapter_id = payload.get("chapter_id")
        chapter_id = str(chapter_id).strip() if chapter_id else None
        if chapter_id and not store.shared.execute(
            "SELECT 1 FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)
        ).fetchone():
            raise HTTPException(status_code=422, detail="章节不存在")
        try:
            result = show_all_hidden(store, game_id, chapter_id)
        except HiddenLinesError as exc:
            store.rollback()
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception:
            store.rollback()
            raise
        store.commit()
        return {"ok": True, **result}

    @app.put("/api/pin-order")
    def pin_order_update(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        kind = str(payload.get("kind") or "").strip()
        raw_ids = payload.get("ids")
        if kind not in ("game", "chapter", "character", "scene", "bookmark") or not isinstance(raw_ids, list) or len(raw_ids) > 500:
            raise HTTPException(status_code=422, detail="置顶顺序参数不正确")
        ids = [str(value or "").strip() for value in raw_ids]
        if any(not value for value in ids) or len(set(ids)) != len(ids):
            raise HTTPException(status_code=422, detail="置顶顺序不能包含空值或重复项")
        if not ids:
            return {"ok": True}
        marks = ",".join("?" for _ in ids)
        shared = store.shared
        if kind == "game":
            rows = shared.execute(f"SELECT id, is_pinned FROM games WHERE id IN ({marks})", ids).fetchall()
            if len(rows) != len(ids) or any(not int(r["is_pinned"] or 0) for r in rows):
                raise HTTPException(status_code=422, detail="只能重排已置顶的作品")
            for position, item_id in enumerate(ids, 1):
                shared.execute("UPDATE games SET pin_order=? WHERE id=?", (position, item_id))
        elif kind == "chapter":
            game_id = str(payload.get("game_id") or "").strip()
            if not game_id or not shared.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone():
                raise HTTPException(status_code=422, detail="作品不存在")
            rows = shared.execute(
                f"SELECT id, is_pinned FROM scenes WHERE game_id=? AND id IN ({marks})", [game_id, *ids]
            ).fetchall()
            if len(rows) != len(ids) or any(not int(r["is_pinned"] or 0) for r in rows):
                raise HTTPException(status_code=422, detail="只能重排该作品内已置顶的章节")
            for position, item_id in enumerate(ids, 1):
                shared.execute("UPDATE scenes SET pin_order=? WHERE game_id=? AND id=?", (position, game_id, item_id))
        elif kind == "character":
            game_id = str(payload.get("game_id") or "").strip()
            if not game_id:
                raise HTTPException(status_code=422, detail="缺少作品 ID")
            conn = store.for_game(game_id)
            _require_game(shared, game_id)
            rows = conn.execute(
                f"SELECT id, is_pinned FROM characters WHERE game_id=? AND id IN ({marks})", [game_id, *ids]
            ).fetchall()
            if len(rows) != len(ids) or any(not int(r["is_pinned"] or 0) for r in rows):
                raise HTTPException(status_code=422, detail="只能重排该作品内已置顶的角色")
            for position, item_id in enumerate(ids, 1):
                conn.execute("UPDATE characters SET pin_order=? WHERE game_id=? AND id=?", (position, game_id, item_id))
        elif kind == "scene":
            rows = shared.execute(f"SELECT id, pinned FROM custom_scenes WHERE id IN ({marks})", ids).fetchall()
            if len(rows) != len(ids) or any(not int(r["pinned"] or 0) for r in rows):
                raise HTTPException(status_code=422, detail="只能重排已置顶的场景")
            for position, item_id in enumerate(ids, 1):
                shared.execute("UPDATE custom_scenes SET pin_order=? WHERE id=?", (position, item_id))
        else:
            rows = shared.execute(f"SELECT id, pinned FROM bookmarks WHERE id IN ({marks})", ids).fetchall()
            if len(rows) != len(ids) or any(not int(r["pinned"] or 0) for r in rows):
                raise HTTPException(status_code=422, detail="只能重排已置顶的书签")
            for position, item_id in enumerate(ids, 1):
                shared.execute("UPDATE bookmarks SET pin_order=? WHERE id=?", (position, item_id))
        store.commit()
        return {"ok": True, "kind": kind, "count": len(ids)}

    @app.get("/api/cleaning/packs")
    def cleaning_packs_list():
        return {"items": list_cleaning_packs(app.state.data_root)}

    @app.post("/api/cleaning/packs")
    def cleaning_pack_add(payload: Dict[str, Any] = Body(...)):
        try:
            item = add_cleaning_pack(
                app.state.data_root,
                source_path=str(payload.get("source_path") or "") or None,
                content_base64=payload.get("content_base64") if isinstance(payload.get("content_base64"), str) else None,
            )
        except CleaningError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return {"pack": item, "items": list_cleaning_packs(app.state.data_root)}

    @app.delete("/api/cleaning/packs/{pack_id}")
    def cleaning_pack_delete(pack_id: str):
        try:
            result = delete_cleaning_pack(app.state.data_root, pack_id)
        except CleaningError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {**result, "items": list_cleaning_packs(app.state.data_root)}

    @app.patch("/api/cleaning/packs/{pack_id}")
    def cleaning_pack_update(pack_id: str, payload: Dict[str, Any] = Body(...)):
        try:
            item = update_cleaning_pack(
                app.state.data_root, pack_id,
                name=payload.get("name") if "name" in payload else None,
                seen=(True if payload.get("seen") else None) if "seen" in payload else None,
            )
        except CleaningError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return {"pack": item, "items": list_cleaning_packs(app.state.data_root)}

    @app.put("/api/cleaning/packs/order")
    def cleaning_packs_order(payload: Dict[str, Any] = Body(...)):
        try:
            return {"items": reorder_cleaning_packs(app.state.data_root, payload.get("ids"))}
        except CleaningError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/cleaning/templates/export")
    def cleaning_template_export(payload: Dict[str, Any] = Body(...)):
        try:
            return export_cleaning_template(str(payload.get("target_dir") or ""))
        except CleaningError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/cleaning/discover")
    def cleaning_discover(payload: Dict[str, Any] = Body(...)):
        try:
            return discover_cleaning_input(str(payload.get("input_dir") or ""))
        except CleaningError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/cleaning/run")
    def cleaning_run(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        try:
            result = run_cleaning(store, app.state.data_root, app.state.library_root, app.state.config_root, payload)
            if result.get("mode") == "clean_and_load":
                store.commit()
            return result
        except CleaningError as exc:
            store.rollback()
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/library/rail/scenes")
    def library_rail_scenes(
        q: str = "", sort: str = "work", limit: int = Query(40, ge=1, le=100),
        offset: int = Query(0, ge=0), store=Depends(get_store),
    ):
        return rail_scenes(store, q=q, sort=sort, limit=limit, offset=offset)

    @app.get("/api/library/rail/bookmarks")
    def library_rail_bookmarks(
        q: str = "", sort: str = "work", limit: int = Query(40, ge=1, le=100),
        offset: int = Query(0, ge=0), store=Depends(get_store),
    ):
        return rail_bookmarks(store, q=q, sort=sort, limit=limit, offset=offset)

    @app.get("/api/games/{game_id}")
    def game_detail(game_id: str, store=Depends(get_store)):
        detail = get_game_detail(store, game_id)
        if not detail:
            raise HTTPException(status_code=404, detail="作品不存在")
        return detail

    @app.patch("/api/games/{game_id}")
    def update_game(game_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        conn = store.shared
        _require_game(conn, game_id)
        fields: List[str] = []
        params: List[Any] = []
        if "display_name" in payload:
            name = str(payload["display_name"] or "").strip()
            if not name or len(name) > 120:
                raise HTTPException(status_code=422, detail="显示名不能为空，且不超过 120 字")
            fields.append("display_name=?")
            params.append(name)
        if "developer" in payload:
            fields.append("developer=?")
            params.append(str(payload["developer"] or "").strip()[:120])
        if "aliases" in payload:
            aliases = [str(x).strip()[:80] for x in (payload["aliases"] or []) if str(x).strip()]
            fields.append("aliases=?")
            params.append(json.dumps(list(dict.fromkeys(aliases)), ensure_ascii=False))
        if "is_pinned" in payload:
            fields.append("is_pinned=?")
            params.append(1 if payload["is_pinned"] else 0)
        if not fields:
            return get_game_detail(store, game_id)
        fields.append("updated_at=?")
        params.extend([utcnow(), game_id])
        conn.execute(f"UPDATE games SET {', '.join(fields)} WHERE id=?", params)
        store.commit()
        return get_game_detail(store, game_id)

    @app.get("/api/games/{game_id}/progress")
    def get_progress(game_id: str, store=Depends(get_store)):
        shared = store.shared
        _require_game(shared, game_id)
        wconn = store.for_game(game_id)
        row = shared.execute("SELECT * FROM reading_progress WHERE game_id=?", (game_id,)).fetchone()
        progress = None
        if row:
            line = wconn.execute(
                "SELECT gidx, scene_id FROM lines WHERE line_uid=? AND game_id=?", (row["line_uid"], game_id)
            ).fetchone()
            total = int(wconn.execute("SELECT COUNT(*) FROM lines WHERE game_id=?", (game_id,)).fetchone()[0])
            progress = {
                "line_uid": row["line_uid"],
                "updated_at": row["updated_at"],
                "gidx": int(line["gidx"]) if line else None,
                "scene_id": line["scene_id"] if line else None,
                "percent": round((int(line["gidx"]) + 1) / max(1, total) * 100, 1) if line else 0.0,
            }
        chapters = {
            str(r["scene_id"]): {"line_uid": r["line_uid"], "updated_at": r["updated_at"]}
            for r in shared.execute("SELECT * FROM chapter_progress WHERE game_id=?", (game_id,)).fetchall()
        }
        return {"progress": progress, "chapters": chapters}

    @app.get("/api/reading/latest")
    def get_latest_reading(store=Depends(get_store)):
        """跨作品返回最近一次有效阅读点；桌面端不能用端口相关的 localStorage 存它。"""
        rows = store.shared.execute(
            "SELECT game_id, line_uid, updated_at FROM reading_progress ORDER BY updated_at DESC, game_id ASC"
        ).fetchall()
        for row in rows:
            game_id = str(row["game_id"])
            line_uid = str(row["line_uid"])
            try:
                wconn = store.for_game(game_id)
                line = wconn.execute(
                    "SELECT gidx, scene_id FROM lines WHERE line_uid=? AND game_id=?", (line_uid, game_id)
                ).fetchone()
            except Exception:
                continue
            if not line:
                continue
            total = int(wconn.execute(
                "SELECT COUNT(*) FROM lines WHERE game_id=?", (game_id,)
            ).fetchone()[0])
            gidx = int(line["gidx"])
            return {
                "progress": {
                    "game_id": game_id,
                    "line_uid": line_uid,
                    "updated_at": row["updated_at"],
                    "gidx": gidx,
                    "scene_id": line["scene_id"],
                    "percent": round((gidx + 1) / max(1, total) * 100, 1),
                }
            }
        return {"progress": None}

    @app.get("/api/reading/state/latest")
    def get_reading_state_latest(store=Depends(get_store)):
        """Return the single latest reading-view snapshot, validated against current data."""
        shared = store.shared
        row = shared.execute("SELECT * FROM reader_state WHERE id=1").fetchone()
        if not row:
            return {"state": None}
        game_id = str(row["game_id"])
        if not shared.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone():
            return {"state": None}
        chapter_id = str(row["chapter_id"]) if row["chapter_id"] else None
        scroll_uid = str(row["scroll_line_uid"]) if row["scroll_line_uid"] else None
        cursor_uid = str(row["cursor_line_uid"]) if row["cursor_line_uid"] else None
        if chapter_id:
            if not shared.execute(
                "SELECT 1 FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)
            ).fetchone():
                return {"state": None}
            try:
                wconn = store.for_game(game_id)
                for uid in (scroll_uid, cursor_uid):
                    if uid is None:
                        continue
                    line = wconn.execute(
                        "SELECT scene_id FROM lines WHERE line_uid=? AND game_id=?", (uid, game_id)
                    ).fetchone()
                    if not line or str(line["scene_id"]) != chapter_id:
                        return {"state": None}
            except Exception:
                return {"state": None}
        elif scroll_uid or cursor_uid:
            return {"state": None}
        return {"state": {
            "game_id": game_id,
            "chapter_id": chapter_id,
            "scroll_line_uid": scroll_uid,
            "scroll_line_ratio": float(row["scroll_line_ratio"]),
            "scroll_top": row["scroll_top"],
            "cursor_line_uid": cursor_uid,
            "updated_at": row["updated_at"],
        }}

    @app.put("/api/reading/state")
    def put_reading_state(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        """Persist scroll anchor and cursor separately; legacy progress is synchronized on anchor writes."""
        shared = store.shared
        game_id = str(payload.get("game_id") or "").strip()
        if not game_id:
            raise HTTPException(status_code=422, detail="缺少作品")
        _require_game(shared, game_id)
        chapter_raw = payload.get("chapter_id")
        chapter_id = str(chapter_raw) if chapter_raw else None
        if chapter_id and not shared.execute(
            "SELECT 1 FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)
        ).fetchone():
            raise HTTPException(status_code=422, detail="章节不存在")

        def checked_line(field: str) -> Optional[str]:
            value = payload.get(field)
            if not value:
                return None
            uid = str(value)
            if not chapter_id:
                raise HTTPException(status_code=422, detail=f"{field} 需要章节")
            line = store.for_game(game_id).execute(
                "SELECT scene_id FROM lines WHERE line_uid=? AND game_id=?", (uid, game_id)
            ).fetchone()
            if not line or str(line["scene_id"]) != chapter_id:
                raise HTTPException(status_code=422, detail=f"{field} 不在指定章节内")
            return uid

        scroll_uid = checked_line("scroll_line_uid")
        cursor_uid = checked_line("cursor_line_uid")
        try:
            ratio = float(payload.get("scroll_line_ratio", 0.5))
        except (TypeError, ValueError):
            ratio = 0.5
        if ratio != ratio or ratio in (float("inf"), float("-inf")):
            ratio = 0.5
        ratio = max(-10.0, min(10.0, ratio))
        scroll_top: Optional[float] = None
        if payload.get("scroll_top") is not None:
            try:
                scroll_top = max(0.0, float(payload["scroll_top"]))
            except (TypeError, ValueError):
                scroll_top = None
        now = utcnow()
        shared.execute(
            """
            INSERT INTO reader_state(id, game_id, chapter_id, scroll_line_uid, scroll_line_ratio, scroll_top, cursor_line_uid, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                game_id=excluded.game_id, chapter_id=excluded.chapter_id,
                scroll_line_uid=excluded.scroll_line_uid, scroll_line_ratio=excluded.scroll_line_ratio,
                scroll_top=excluded.scroll_top, cursor_line_uid=excluded.cursor_line_uid,
                updated_at=excluded.updated_at
            """,
            (game_id, chapter_id, scroll_uid, ratio, scroll_top, cursor_uid, now),
        )
        # Keep existing per-chapter / per-game progress APIs in sync with the scroll anchor.
        if chapter_id and scroll_uid:
            shared.execute(
                """INSERT INTO reading_progress(game_id,line_uid,updated_at) VALUES (?,?,?)
                ON CONFLICT(game_id) DO UPDATE SET line_uid=excluded.line_uid, updated_at=excluded.updated_at""",
                (game_id, scroll_uid, now),
            )
            shared.execute(
                """INSERT INTO chapter_progress(game_id,scene_id,line_uid,updated_at) VALUES (?,?,?,?)
                ON CONFLICT(game_id,scene_id) DO UPDATE SET line_uid=excluded.line_uid, updated_at=excluded.updated_at""",
                (game_id, chapter_id, scroll_uid, now),
            )
        store.commit()
        return {"state": {
            "game_id": game_id, "chapter_id": chapter_id,
            "scroll_line_uid": scroll_uid, "scroll_line_ratio": ratio,
            "scroll_top": scroll_top, "cursor_line_uid": cursor_uid, "updated_at": now,
        }}

    @app.put("/api/games/{game_id}/progress")
    def put_progress(game_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        shared = store.shared
        _require_game(shared, game_id)
        wconn = store.for_game(game_id)
        uid = str(payload.get("line_uid") or "")
        line = wconn.execute(
            "SELECT gidx, scene_id FROM lines WHERE line_uid=? AND game_id=?", (uid, game_id)
        ).fetchone()
        if not line:
            raise HTTPException(status_code=422, detail="进度锚点不存在")
        scene_id = str(payload.get("scene_id") or line["scene_id"])
        if scene_id != line["scene_id"]:
            raise HTTPException(status_code=422, detail="进度锚点不在指定章节内")
        now = utcnow()
        shared.execute(
            """
            INSERT INTO reading_progress(game_id,line_uid,updated_at) VALUES (?,?,?)
            ON CONFLICT(game_id) DO UPDATE SET line_uid=excluded.line_uid, updated_at=excluded.updated_at
            """,
            (game_id, uid, now),
        )
        shared.execute(
            """
            INSERT INTO chapter_progress(game_id,scene_id,line_uid,updated_at) VALUES (?,?,?,?)
            ON CONFLICT(game_id,scene_id) DO UPDATE SET line_uid=excluded.line_uid, updated_at=excluded.updated_at
            """,
            (game_id, scene_id, uid, now),
        )
        total = int(wconn.execute("SELECT COUNT(*) FROM lines WHERE game_id=?", (game_id,)).fetchone()[0])
        store.commit()
        return {
            "progress": {
                "line_uid": uid, "updated_at": now, "gidx": int(line["gidx"]),
                "scene_id": scene_id,
                "percent": round((int(line["gidx"]) + 1) / max(1, total) * 100, 1),
            },
            "chapter_progress": {"line_uid": uid, "scene_id": scene_id, "updated_at": now},
        }

    @app.post("/api/library/import")
    def library_import(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        source = str(payload.get("source_path") or "").strip()
        if not source:
            raise HTTPException(status_code=422, detail="请选择清洗后的标准包目录")
        try:
            result = import_standard_package(store, app.state.library_root, app.state.config_root, source)
            # FastAPI 0.86 的 yield 依赖清理在响应发送之后；写操作必须在返回前提交，前端才能立刻读到新库。
            store.commit()
            return result
        except PackageValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict())
        except LibraryError as exc:
            raise HTTPException(status_code=409 if "已经在" in str(exc) else 400, detail=str(exc))

    @app.delete("/api/games/{game_id}")
    def game_delete(game_id: str, delete_user_data: bool = False, store=Depends(get_store)):
        _require_game(store.shared, game_id)
        try:
            result = delete_game(store, app.state.library_root, app.state.config_root, game_id, delete_user_data=delete_user_data)
            store.commit()
            return result
        except LibraryError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/games/{game_id}/export")
    def game_export(game_id: str, payload: Dict[str, Any] = Body(...), conn=Depends(get_conn)):
        _require_game(conn, game_id)
        try:
            return export_standard_package(conn, app.state.library_root, game_id, str(payload.get("target_dir") or ""))
        except LibraryError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.patch("/api/games/{game_id}/chapters/{chapter_id}")
    def chapter_rename(game_id: str, chapter_id: str, payload: Dict[str, Any] = Body(...), conn=Depends(get_conn)):
        _require_game(conn, game_id)
        try:
            if "name" in payload:
                result = rename_chapter(conn, app.state.library_root, game_id, chapter_id, str(payload.get("name") or ""))
            else:
                row = conn.execute("SELECT id, game_id, name FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)).fetchone()
                if not row:
                    raise LibraryError("章节不存在")
                result = {"id": row["id"], "game_id": game_id, "name": row["name"]}
            if "is_pinned" in payload:
                conn.execute("UPDATE scenes SET is_pinned=?, updated_at=? WHERE id=? AND game_id=?", (1 if payload["is_pinned"] else 0, utcnow(), chapter_id, game_id))
                result["is_pinned"] = 1 if payload["is_pinned"] else 0
            conn.commit()
            return result
        except LibraryError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.delete("/api/games/{game_id}/chapters/{chapter_id}")
    def chapter_delete(game_id: str, chapter_id: str, store=Depends(get_store)):
        _require_game(store.shared, game_id)
        try:
            result = delete_chapter(store.for_game(game_id), app.state.library_root, app.state.config_root, game_id, chapter_id)
            store.commit()
            return result
        except LibraryError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/reader/search")
    def reader_search_api(
        game_id: str,
        q: str = "",
        search_by: str = "text",
        scene_id: Optional[str] = None,
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        if search_by not in ("text", "character"):
            raise HTTPException(status_code=422, detail="search_by 只能是 text 或 character")
        return reader_search(conn, game_id=game_id, q=q, search_by=search_by, scene_id=scene_id or None)

    @app.get("/api/games/{game_id}/lines")
    def game_lines(
        game_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=300),
        scene_id: Optional[str] = None,
        route_id: Optional[str] = None,
        speaker_id: Optional[str] = None,
        needs_review: Optional[bool] = None,
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        where = ["game_id=?", not_hidden("lines")]
        params: List[Any] = [game_id]
        if scene_id:
            where.append("scene_id=?")
            params.append(scene_id)
        if route_id:
            where.append("route_id=?")
            params.append(route_id)
        if speaker_id:
            where.append("speaker_id=?")
            params.append(speaker_id)
        if needs_review is not None:
            where.append("needs_review=?")
            params.append(1 if needs_review else 0)
        wsql = " AND ".join(where)
        total = int(conn.execute(f"SELECT COUNT(*) FROM lines WHERE {wsql}", params).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM lines WHERE {wsql} ORDER BY gidx LIMIT ? OFFSET ?", [*params, limit, offset]
        ).fetchall()
        return {"total": total, "offset": offset, "limit": limit, "items": fetch_lines_public(conn, rows)}

    @app.get("/api/games/{game_id}/lines/window")
    def game_lines_window(
        game_id: str,
        scene_id: str,
        around_uid: Optional[str] = None,
        offset: int = Query(0, ge=0),
        before: int = Query(60, ge=0, le=300),
        after: int = Query(120, ge=0, le=300),
        limit: int = Query(120, ge=1, le=400),
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        if not conn.execute("SELECT 1 FROM scenes WHERE id=? AND game_id=?", (scene_id, game_id)).fetchone():
            raise HTTPException(status_code=404, detail="章节不存在")
        total = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=? AND scene_id=?", (game_id, scene_id)).fetchone()[0])
        hidden_total = int(conn.execute(
            """SELECT COUNT(*) FROM lines l WHERE l.game_id=? AND l.scene_id=?
               AND EXISTS (SELECT 1 FROM hidden_lines h WHERE h.line_uid=l.line_uid)""",
            (game_id, scene_id),
        ).fetchone()[0])
        if around_uid:
            center = conn.execute(
                "SELECT order_in_scene, gidx FROM lines WHERE line_uid=? AND game_id=? AND scene_id=?",
                (around_uid, game_id, scene_id),
            ).fetchone()
            if not center:
                raise HTTPException(status_code=422, detail="目标台词不在本章内")
            local_index = int(conn.execute(
                "SELECT COUNT(*) FROM lines WHERE game_id=? AND scene_id=? AND gidx < ?",
                (game_id, scene_id, center["gidx"]),
            ).fetchone()[0])
            start = max(0, local_index - before)
            end_limit = min(total, local_index + after + 1)
            take = max(1, end_limit - start)
            offset = start
        else:
            start = max(0, offset)
            take = limit
            end_limit = min(total, start + take)
        rows = conn.execute(
            "SELECT * FROM lines WHERE game_id=? AND scene_id=? ORDER BY gidx LIMIT ? OFFSET ?",
            (game_id, scene_id, take, start),
        ).fetchall()
        end = start + len(rows)
        items = fetch_lines_public(conn, rows)
        uids = [x["line_uid"] for x in items]
        marked = set()
        if uids:
            marks = ",".join("?" for _ in uids)
            marked = {r["line_uid"] for r in conn.execute(
                f"SELECT line_uid FROM bookmarks WHERE game_id=? AND line_uid IN ({marks})", [game_id, *uids]
            ).fetchall()}
        hidden = hidden_uid_set(conn, uids)
        for item in items:
            item["bookmarked"] = item["line_uid"] in marked
            item["hidden"] = item["line_uid"] in hidden
        return {
            "items": items, "total": total, "scene_id": scene_id,
            "hidden_total": hidden_total,
            "start_index": start, "end_index": end,
            "has_more_before": start > 0, "has_more_after": end < total,
        }

    @app.get("/api/games/{game_id}/chapters/{chapter_id}/bookmarked-lines")
    def chapter_bookmarked_lines(game_id: str, chapter_id: str, store=Depends(get_store)):
        _require_game(store.shared, game_id)
        if not store.shared.execute("SELECT 1 FROM scenes WHERE id=? AND game_id=?", (chapter_id, game_id)).fetchone():
            raise HTTPException(status_code=404, detail="章节不存在")
        marked = {str(r["line_uid"]) for r in store.shared.execute(
            "SELECT line_uid FROM bookmarks WHERE game_id=?", (game_id,)
        ).fetchall()}
        if not marked:
            return {"line_uids": []}
        # 书签在共享库，顺序与章节归属在作品工作库；先按 gidx 取章节台词再过滤。
        rows = store.for_game(game_id).execute(
            "SELECT line_uid FROM lines WHERE game_id=? AND scene_id=? ORDER BY gidx", (game_id, chapter_id)
        ).fetchall()
        return {"line_uids": [r["line_uid"] for r in rows if r["line_uid"] in marked]}

    @app.get("/api/games/{game_id}/chapters")
    def game_chapters_api(game_id: str, conn=Depends(get_conn)):
        _require_game(conn, game_id)
        return game_chapters(conn, game_id)

    @app.get("/api/games/{game_id}/chapters/{chapter_id}/scene-markers")
    def chapter_scene_markers(game_id: str, chapter_id: str, store=Depends(get_store)):
        _require_game(store.shared, game_id)
        return scene_markers(store.for_game(game_id), game_id, chapter_id)

    @app.get("/api/lines/{line_uid}")
    def line_detail(line_uid: str, store=Depends(get_store)):
        conn = _line_conn(store, line_uid)
        row = _require_line(conn, line_uid)
        gid = str(row["game_id"])
        before = conn.execute(
            "SELECT * FROM lines WHERE game_id=? AND gidx<? ORDER BY gidx DESC LIMIT 2",
            (gid, row["gidx"]),
        ).fetchall()
        before = list(reversed(before))
        after = conn.execute(
            "SELECT * FROM lines WHERE game_id=? AND gidx>? ORDER BY gidx ASC LIMIT 2",
            (gid, row["gidx"]),
        ).fetchall()
        bm = conn.execute("SELECT * FROM bookmarks WHERE line_uid=?", (line_uid,)).fetchone()
        bookmark = None
        if bm:
            bookmark = {
                "id": bm["id"],
                "folder": bm["folder"],
                "note": bm["note"] or "",
                "tags": jload(bm["tags"], []),
                "created_at": bm["created_at"],
                "updated_at": bm["updated_at"],
            }
        line_data = fetch_line_public(conn, line_uid)
        if line_data is not None:
            fallback_context = jload(row["raw_context"], [])
            if not fallback_context:
                fallback_context = load_line_raw_context(
                    conn, gid, line_data.get("source_path"),
                    line_data.get("source_line_start"), line_data.get("source_line_end"),
                ) or []
            if not fallback_context:
                fallback_context = _safe_source_context(
                    app.state.library_root, gid, line_data.get("source_path"),
                    line_data.get("source_line_start"), line_data.get("source_line_end"),
                )
            if not fallback_context and line_data.get("raw_text"):
                start = int(line_data.get("source_line_start") or 0)
                for offset, raw in enumerate(str(line_data["raw_text"]).split("\n")):
                    fallback_context.append({"line_no": start + offset if start else 0, "text": raw})
            line_data["raw_context"] = fallback_context
        return {
            "line": line_data,
            "before": fetch_lines_public(conn, before),
            "after": fetch_lines_public(conn, after),
            "bookmark": bookmark,
            **line_text_meta(conn, line_uid),
        }

    @app.patch("/api/lines/{line_uid}/text")
    def line_text_patch(line_uid: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        conn = _line_conn(store, line_uid)
        _require_line(conn, line_uid)
        try:
            result = save_line_text(conn, app.state.library_root, line_uid, payload.get("text"))
        except TextEditError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        store.commit()
        return {"line": fetch_line_public(conn, line_uid), **result}

    @app.post("/api/lines/{line_uid}/text/restore")
    def line_text_restore(line_uid: str, store=Depends(get_store)):
        conn = _line_conn(store, line_uid)
        _require_line(conn, line_uid)
        try:
            result = restore_line_text(conn, app.state.library_root, line_uid)
        except TextEditError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        store.commit()
        return {"line": fetch_line_public(conn, line_uid), **result}

    @app.get("/api/games/{game_id}/review")
    def review_lines(
        game_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=200),
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        hidden_filter = not_hidden("lines")
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM lines WHERE game_id=? AND needs_review=1 AND {hidden_filter}", (game_id,)
        ).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM lines WHERE game_id=? AND needs_review=1 AND {hidden_filter} ORDER BY gidx LIMIT ? OFFSET ?",
            (game_id, limit, offset),
        ).fetchall()
        manifest = _manifest(conn, game_id)
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": fetch_lines_public(conn, rows),
            "quality": manifest.get("quality") or {},
            "layout": manifest.get("layout") or {},
            "profile": manifest.get("profile") or {},
            "warnings": manifest.get("warnings") or [],
            "report_available": bool(conn.execute("SELECT source_dir FROM games WHERE id=?", (game_id,)).fetchone()["source_dir"]),
        }

    def _after_review_change(conn, game_id: str) -> None:
        rebuild_fts_for_game(conn, game_id)
        rebuild_preaggregates(conn, game_id)
        _update_character_counts(conn, game_id)
        refresh_game_catalog(conn, game_id)
        bump_game_revision(conn, game_id)

    @app.patch("/api/lines/{line_uid}/review")
    def review_patch(line_uid: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        conn = _line_conn(store, line_uid)
        speaker_id = str(payload.get("speaker_id") or "")
        kind = payload.get("kind")
        note = str(payload.get("note") or "")
        if kind == "":
            kind = None
        gid = _apply_override(conn, line_uid, speaker_id, kind, note)
        _after_review_change(conn, gid)
        store.commit()
        return {"line": fetch_line_public(conn, line_uid)}

    @app.delete("/api/lines/{line_uid}/review")
    def review_reset(line_uid: str, store=Depends(get_store)):
        conn = _line_conn(store, line_uid)
        row = _require_line(conn, line_uid)
        gid = str(row["game_id"])
        conn.execute("DELETE FROM line_overrides WHERE line_uid=?", (line_uid,))
        game = _require_game(conn, gid)
        package = Path(str(game["source_dir"] or ""))
        if (package / "manifest.json").exists():
            import_textpack(conn, package)
        else:
            _after_review_change(conn, gid)
        store.commit()
        return {"line": fetch_line_public(conn, line_uid)}

    @app.post("/api/review/batch")
    def review_batch(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        uids = [str(x) for x in (payload.get("line_uids") or [])]
        if not uids:
            raise HTTPException(status_code=422, detail="请选择至少一行")
        speaker_id = str(payload.get("speaker_id") or "")
        kind = payload.get("kind") or None
        note = str(payload.get("note") or "批量校对")
        owners = {u: store.line_owner(u) for u in uids}
        if any(not gid for gid in owners.values()):
            raise HTTPException(status_code=404, detail="部分台词不存在或锚点待确认")
        game_ids = {str(gid) for gid in owners.values() if gid}
        if len(game_ids) != 1:
            raise HTTPException(status_code=422, detail="批量校对一次只能处理同一部作品的台词")
        gid = next(iter(game_ids))
        conn = store.for_game(gid)
        rows = [conn.execute("SELECT * FROM lines WHERE line_uid=?", (u,)).fetchone() for u in uids]
        if any(r is None for r in rows):
            raise HTTPException(status_code=404, detail="部分台词不存在或锚点待确认")
        for uid in uids:
            _apply_override(conn, uid, speaker_id, kind, note)
        _after_review_change(conn, gid)
        refreshed = [conn.execute("SELECT * FROM lines WHERE line_uid=?", (u,)).fetchone() for u in uids]
        store.commit()
        return {"updated": len(uids), "lines": fetch_lines_public(conn, refreshed)}

    @app.get("/api/games/{game_id}/characters")
    def characters(game_id: str, include_special: bool = True, store=Depends(get_store)):
        conn = store.for_game(game_id)
        _require_game(store.shared, game_id)
        return {"items": game_characters(conn, game_id, include_special=include_special)}

    @app.patch("/api/games/{game_id}/characters/{character_id}")
    def update_character(
        game_id: str, character_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)
    ):
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        existing_char = conn.execute("SELECT * FROM characters WHERE game_id=? AND id=?", (game_id, character_id)).fetchone()
        if not existing_char:
            raise HTTPException(status_code=404, detail="角色不存在")
        fields: List[str] = []
        params: List[Any] = []
        name_changed = False
        if "custom_name" in payload:
            val = str(payload["custom_name"] or "").strip()
            fields.append("custom_name=?")
            params.append(val[:60] or None)
            name_changed = True
        if "note" in payload:
            fields.append("note=?")
            params.append(str(payload["note"] or "")[:1000])
        if "is_favorite" in payload:
            fields.append("is_favorite=?")
            params.append(1 if payload["is_favorite"] else 0)
        if "is_pinned" in payload:
            fields.append("is_pinned=?")
            params.append(1 if payload["is_pinned"] else 0)
        if "color" in payload:
            if existing_char["is_special"] or existing_char["is_builtin"]:
                raise HTTPException(status_code=422, detail="旁白等系统类角色的颜色统一为灰色，不能自定义")
            color = str(payload["color"] or "")
            if not _COLOR_RE.match(color):
                raise HTTPException(status_code=422, detail="颜色请使用 #RRGGBB")
            fields += ["color=?", "color_custom=?"]
            params += [color, 1]
        if fields:
            fields.append("updated_at=?")
            params.extend([utcnow(), game_id, character_id])
            conn.execute(
                f"UPDATE characters SET {', '.join(fields)} WHERE game_id=? AND id=?", params
            )
            if name_changed:
                refresh_character_search(conn, game_id, character_id)
        store.commit()
        return _one_character(conn, game_id, character_id)

    @app.post("/api/games/{game_id}/characters/{character_id}/aliases")
    def add_alias(
        game_id: str, character_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)
    ):
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        _one_character(conn, game_id, character_id)
        alias = str(payload.get("alias") or "").strip()[:60]
        if not alias:
            raise HTTPException(status_code=422, detail="别名不能为空")
        try:
            conn.execute(
                "INSERT INTO character_aliases(game_id, character_id, alias, source, confidence, created_at) VALUES (?,?,?,?,?,?)",
                (game_id, character_id, alias, "user", 1.0, utcnow()),
            )
        except Exception:
            raise HTTPException(status_code=409, detail="这个别名已经存在")
        refresh_character_search(conn, game_id, character_id)
        store.commit()
        return _one_character(conn, game_id, character_id)

    @app.delete("/api/games/{game_id}/characters/{character_id}/aliases/{alias_id}")
    def delete_alias(game_id: str, character_id: str, alias_id: int, store=Depends(get_store)):
        conn = store.for_game(game_id)
        row = conn.execute(
            "SELECT * FROM character_aliases WHERE id=? AND game_id=? AND character_id=?",
            (alias_id, game_id, character_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="别名不存在")
        conn.execute("DELETE FROM character_aliases WHERE id=?", (alias_id,))
        refresh_character_search(conn, game_id, character_id)
        store.commit()
        return _one_character(conn, game_id, character_id)

    @app.get("/api/games/{game_id}/characters/{character_id}/lines")
    def character_lines(
        game_id: str,
        character_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=300),
        q: str = Query(""),
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _one_character(conn, game_id, character_id)
        keyword = q.strip()
        where = f"game_id=? AND speaker_id=? AND {not_hidden('lines')}"
        params: List[Any] = [game_id, character_id]
        if keyword:
            escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += " AND text LIKE ? ESCAPE '\\'"
            params.append(f"%{escaped}%")
        total = int(
            conn.execute("SELECT COUNT(*) FROM lines WHERE " + where, params).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT * FROM lines WHERE " + where + " ORDER BY gidx LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return {"total": total, "offset": offset, "limit": limit, "q": keyword, "items": fetch_lines_public(conn, rows)}

    @app.get("/api/search")
    def api_search(
        q: str = "",
        mode: str = "text",
        game_id: Optional[str] = None,
        speaker_id: Optional[str] = None,
        scene_id: Optional[str] = None,
        route_id: Optional[str] = None,
        custom_scene_id: Optional[str] = None,
        kind: Optional[str] = None,
        bookmark_tag: Optional[str] = None,
        folder: Optional[str] = None,
        needs_review: Optional[bool] = None,
        page: int = Query(1, ge=1),
        page_size: int = Query(30, ge=1, le=200),
        store=Depends(get_store),
    ):
        try:
            result = search_lines(
                store, q=q, mode=mode, game_id=game_id, speaker_id=speaker_id, scene_id=scene_id,
                route_id=route_id, custom_scene_id=custom_scene_id, kind=kind, bookmark_tag=bookmark_tag,
                folder=folder, needs_review=needs_review, page=page, page_size=page_size,
            )
            # 搜索历史可能写入共享库；FastAPI 0.86 的 yield 依赖清理晚于响应，先提交再返回。
            store.commit()
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/search/history")
    def search_history(limit: int = Query(12, ge=1, le=40), conn=Depends(get_conn)):
        rows = conn.execute("SELECT * FROM search_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return {
            "items": [
                {"id": r["id"], "query": r["query"], "mode": r["mode"], "filters": jload(r["filters"], {}), "created_at": r["created_at"]}
                for r in rows
            ]
        }

    @app.delete("/api/search/history")
    def clear_search_history(conn=Depends(get_conn)):
        conn.execute("DELETE FROM search_history")
        return {"ok": True}

    @app.get("/api/search/saved")
    def saved_searches(conn=Depends(get_conn)):
        rows = conn.execute("SELECT * FROM saved_searches ORDER BY created_at DESC").fetchall()
        return {"items": [{"id": r["id"], "name": r["name"], "params": jload(r["params"], {}), "created_at": r["created_at"]} for r in rows]}

    @app.post("/api/search/saved")
    def save_search(payload: Dict[str, Any] = Body(...), conn=Depends(get_conn)):
        name = str(payload.get("name") or "").strip()[:80]
        if not name:
            raise HTTPException(status_code=422, detail="请给保存的搜索起一个名字")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        sid = "sv_" + uuid.uuid4().hex[:10]
        conn.execute(
            "INSERT INTO saved_searches(id,name,params,created_at) VALUES (?,?,?,?)",
            (sid, name, json.dumps(params, ensure_ascii=False), utcnow()),
        )
        return {"id": sid, "name": name, "params": params}

    @app.delete("/api/search/saved/{saved_id}")
    def delete_saved_search(saved_id: str, conn=Depends(get_conn)):
        cur = conn.execute("DELETE FROM saved_searches WHERE id=?", (saved_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="保存的搜索不存在")
        return {"deleted": saved_id}

    @app.get("/api/bookmarks")
    def bookmarks(
        folder: Optional[str] = None, tag: Optional[str] = None, q: Optional[str] = None,
        limit: Optional[int] = Query(None, ge=1, le=500), store=Depends(get_store)
    ):
        return get_bookmarks(store, folder=folder, tag=tag, q=q, _limit=limit)

    @app.get("/api/bookmarks/export")
    def bookmark_export(
        format: str = "md", folder: Optional[str] = None, tag: Optional[str] = None, store=Depends(get_store)
    ):
        try:
            content, media, filename = export_bookmarks(store, format, folder=folder, tag=tag)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _download(content, media, filename)

    @app.post("/api/bookmarks")
    def bookmark_create(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        line_uid = str(payload.get("line_uid") or "")
        conn = _line_conn(store, line_uid)
        line = _require_line(conn, line_uid)
        shared = store.shared
        if shared.execute("SELECT 1 FROM bookmarks WHERE line_uid=?", (line_uid,)).fetchone():
            raise HTTPException(status_code=409, detail="这句台词已经收藏")
        now = utcnow()
        bid = "bm_" + uuid.uuid4().hex[:10]
        folder = ""
        note = str(payload.get("note") or "")[:2000]
        tags = clean_tags(payload.get("tags"))
        shared.execute(
            """
            INSERT INTO bookmarks
              (id, game_id, line_uid, folder, note, tags, fallback, anchor_status, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                bid, line["game_id"], line_uid, folder, note,
                json.dumps(tags, ensure_ascii=False), json.dumps(fallback_for_line(dict(line)), ensure_ascii=False),
                "ok", now, now,
            ),
        )
        store.commit()
        return next(x for x in get_bookmarks(store)["items"] if x["id"] == bid)

    @app.patch("/api/bookmarks/{bookmark_id}")
    def bookmark_update(bookmark_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        conn = store.shared
        row = conn.execute("SELECT * FROM bookmarks WHERE id=?", (bookmark_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="收藏不存在")
        fields: List[str] = []
        params: List[Any] = []
        if "note" in payload:
            fields.append("note=?")
            params.append(str(payload["note"] or "")[:2000])
        if "tags" in payload:
            fields.append("tags=?")
            params.append(json.dumps(clean_tags(payload["tags"]), ensure_ascii=False))
        if "pinned" in payload:
            fields.append("pinned=?")
            params.append(1 if payload["pinned"] else 0)
        if fields:
            fields.append("updated_at=?")
            params.extend([utcnow(), bookmark_id])
            conn.execute(f"UPDATE bookmarks SET {', '.join(fields)} WHERE id=?", params)
        store.commit()
        return next(x for x in get_bookmarks(store)["items"] if x["id"] == bookmark_id)

    @app.delete("/api/bookmarks/{bookmark_id}")
    def bookmark_delete(bookmark_id: str, conn=Depends(get_conn)):
        row = conn.execute("SELECT line_uid FROM bookmarks WHERE id=?", (bookmark_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="收藏不存在")
        conn.execute("DELETE FROM bookmarks WHERE id=?", (bookmark_id,))
        conn.execute("DELETE FROM bookmark_line_cache WHERE line_uid=?", (row["line_uid"],))
        conn.commit()
        return {"deleted": bookmark_id}

    @app.get("/api/custom-scenes")
    def custom_scenes(
        game_id: Optional[str] = None,
        q: Optional[str] = None,
        tag: Optional[str] = None,
        pinned: Optional[bool] = None,
        limit: Optional[int] = Query(None, ge=1, le=500),
        offset: int = Query(0, ge=0),
        store=Depends(get_store),
    ):
        if (limit is not None or offset) and not q and tag is None and pinned is None:
            return {"items": get_custom_scenes(store, game_id, _limit=limit, _offset=offset)}
        items = get_custom_scenes(store, game_id)
        if q:
            n = q.casefold()
            items = [x for x in items if n in (x["name"] + " " + x["note"] + " " + " ".join(x["tags"])).casefold()]
        if tag:
            items = [x for x in items if tag in x["tags"]]
        if pinned is not None:
            items = [x for x in items if x["pinned"] is pinned]
        if offset or limit is not None:
            start = max(0, offset)
            items = items[start:start + limit] if limit is not None else items[start:]
        return {"items": items}

    @app.get("/api/custom-scenes/{scene_id}")
    def custom_scene_get(scene_id: str, store=Depends(get_store)):
        row = store.shared.execute("SELECT * FROM custom_scenes WHERE id=?", (scene_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="自定义场景不存在")
        return custom_scene_public(store, row)

    @app.post("/api/custom-scenes")
    def custom_scene_create(payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        game_id = str(payload.get("game_id") or "")
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        name = str(payload.get("name") or "").strip()[:80]
        if not name:
            raise HTTPException(status_code=422, detail="请给场景命名")
        start_uid = str(payload.get("start_line_uid") or "")
        end_uid = payload.get("end_line_uid") or None
        scope = str(payload.get("end_scope") or "scene")
        if scope not in ("scene", "game"):
            raise HTTPException(status_code=422, detail="end_scope 只能是 scene 或 game")
        start_line, end_line = _validate_scene_bounds(conn, game_id, start_uid, end_uid)
        _assert_no_scene_overlap(conn, game_id, start_line, end_line, scope)
        color = str(payload.get("color") or "#c15f3f")
        if not _COLOR_RE.match(color):
            raise HTTPException(status_code=422, detail="颜色请使用 #RRGGBB")
        sid = "cs_" + uuid.uuid4().hex[:10]
        now = utcnow()
        conn.execute(
            """
            INSERT INTO custom_scenes
              (id, game_id, name, note, tags, color, start_line_uid, end_line_uid, end_scope,
               start_fallback, end_fallback, pinned, anchor_status, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid, game_id, name, str(payload.get("note") or "")[:2000], json.dumps(clean_tags(payload.get("tags")), ensure_ascii=False),
                color, start_uid, end_uid, scope, json.dumps(fallback_for_line(dict(start_line)), ensure_ascii=False),
                json.dumps(fallback_for_line(dict(end_line)), ensure_ascii=False) if end_line else None,
                1 if payload.get("pinned") else 0, "ok", now, now,
            ),
        )
        store.commit()
        return custom_scene_public(conn, conn.execute("SELECT * FROM custom_scenes WHERE id=?", (sid,)).fetchone())

    @app.patch("/api/custom-scenes/{scene_id}")
    def custom_scene_update(scene_id: str, payload: Dict[str, Any] = Body(...), store=Depends(get_store)):
        existing = store.shared.execute("SELECT * FROM custom_scenes WHERE id=?", (scene_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="自定义场景不存在")
        gid = str(existing["game_id"])
        conn = store.for_game(gid)
        fields: List[str] = []
        params: List[Any] = []
        if "name" in payload:
            name = str(payload["name"] or "").strip()[:80]
            if not name:
                raise HTTPException(status_code=422, detail="场景名不能为空")
            fields.append("name=?")
            params.append(name)
        if "note" in payload:
            fields.append("note=?")
            params.append(str(payload["note"] or "")[:2000])
        if "tags" in payload:
            fields.append("tags=?")
            params.append(json.dumps(clean_tags(payload["tags"]), ensure_ascii=False))
        if "color" in payload:
            color = str(payload["color"] or "")
            if not _COLOR_RE.match(color):
                raise HTTPException(status_code=422, detail="颜色请使用 #RRGGBB")
            fields.append("color=?")
            params.append(color)
        if "pinned" in payload:
            fields.append("pinned=?")
            params.append(1 if payload["pinned"] else 0)
        scope = str(payload.get("end_scope", existing["end_scope"]))
        if scope not in ("scene", "game"):
            raise HTTPException(status_code=422, detail="end_scope 只能是 scene 或 game")
        new_start_uid = str(payload.get("start_line_uid", existing["start_line_uid"]) or "")
        new_end_uid = (payload.get("end_line_uid") if "end_line_uid" in payload else existing["end_line_uid"]) or None
        if "start_line_uid" in payload or "end_line_uid" in payload or (not existing["end_line_uid"] and scope != existing["end_scope"]):
            start_line, end_line = _validate_scene_bounds(conn, gid, new_start_uid, new_end_uid)
            _assert_no_scene_overlap(conn, gid, start_line, end_line, scope, exclude_id=scene_id)
            fields += ["start_line_uid=?", "end_line_uid=?", "end_scope=?", "anchor_status=?"]
            params += [new_start_uid, new_end_uid, scope, "ok"]
            if "start_line_uid" in payload:
                fields.append("start_fallback=?")
                params.append(json.dumps(fallback_for_line(dict(start_line)), ensure_ascii=False))
            if "end_line_uid" in payload:
                fields.append("end_fallback=?")
                params.append(json.dumps(fallback_for_line(dict(end_line)), ensure_ascii=False) if end_line else None)
        elif scope != existing["end_scope"]:
            start_line, end_line = _validate_scene_bounds(conn, gid, new_start_uid, new_end_uid)
            _assert_no_scene_overlap(conn, gid, start_line, end_line, scope, exclude_id=scene_id)
            fields.append("end_scope=?")
            params.append(scope)
        if fields:
            fields.append("updated_at=?")
            params.extend([utcnow(), scene_id])
            conn.execute(f"UPDATE custom_scenes SET {', '.join(fields)} WHERE id=?", params)
            if ("start_line_uid" in payload or "end_line_uid" in payload or scope != existing["end_scope"]):
                conn.execute("DELETE FROM custom_scene_index WHERE scene_id=?", (scene_id,))
        store.commit()
        return custom_scene_public(conn, conn.execute("SELECT * FROM custom_scenes WHERE id=?", (scene_id,)).fetchone())

    @app.delete("/api/custom-scenes/{scene_id}")
    def custom_scene_delete(scene_id: str, conn=Depends(get_conn)):
        cur = conn.execute("DELETE FROM custom_scenes WHERE id=?", (scene_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="自定义场景不存在")
        conn.execute("DELETE FROM custom_scene_index WHERE scene_id=?", (scene_id,))
        conn.commit()
        return {"deleted": scene_id, "lines_deleted": 0, "bookmarks_deleted": 0}

    @app.post("/api/custom-scenes/{scene_id}/duplicate")
    def custom_scene_duplicate(scene_id: str, conn=Depends(get_conn)):
        row = conn.execute("SELECT * FROM custom_scenes WHERE id=?", (scene_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="自定义场景不存在")
        raise HTTPException(status_code=409, detail="场景不能重复或与其他场景重叠；每句台词只能属于一个场景")
        d = dict(row)
        new_id = "cs_" + uuid.uuid4().hex[:10]
        now = utcnow()
        new_name = (str(d["name"]) + "（副本）")[:80]
        conn.execute(
            """
            INSERT INTO custom_scenes
              (id, game_id, name, note, tags, color, start_line_uid, end_line_uid, end_scope,
               start_fallback, end_fallback, pinned, anchor_status, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id, d["game_id"], new_name, d["note"], d["tags"], d["color"], d["start_line_uid"],
                d["end_line_uid"], d["end_scope"], d["start_fallback"], d["end_fallback"], 0,
                d["anchor_status"], now, now,
            ),
        )
        return custom_scene_public(conn, conn.execute("SELECT * FROM custom_scenes WHERE id=?", (new_id,)).fetchone())

    @app.get("/api/custom-scenes/{scene_id}/export")
    def custom_scene_export(scene_id: str, format: str = "txt", store=Depends(get_store)):
        try:
            content, media, filename = _scene_export_rows(store, scene_id, format)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ScopeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _download(content, media, filename)

    @app.get("/api/analysis")
    def analysis(
        game_id: str,
        scope_type: str = "game",
        scope_id: Optional[str] = None,
        buckets: int = Query(10, ge=1, le=50),
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        try:
            payload = cached_analysis_payload(conn, game_id, scope_type, scope_id, requested_buckets=buckets)
            store.commit()
            return payload
        except ScopeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.get("/api/analysis/range-lines")
    def analysis_range_lines(
        game_id: str,
        scope_type: str = "game",
        scope_id: Optional[str] = None,
        start_index: int = Query(0, ge=0),
        end_index: int = Query(0, ge=0),
        character_id: Optional[str] = None,
        store=Depends(get_store),
    ):
        _require_game(store.shared, game_id)
        conn = store.for_game(game_id)
        _require_game(conn, game_id)
        try:
            rows = line_ids_in_index_range(
                conn, game_id, scope_type, scope_id, start_index, end_index, character_id=character_id
            )
        except ScopeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        items = fetch_lines_public(conn, rows)
        return {"total": len(items), "lines": items}

    # 启动时的锚点恢复汇总也随时可查。
    @app.post("/api/rebind")
    def rebind_now(store=Depends(get_store)):
        report = rebind_user_anchors(store)
        report["at"] = utcnow()
        store.shared.execute(
            "INSERT INTO meta(key,value) VALUES('last_rebind_report',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(report, ensure_ascii=False),),
        )
        store.commit()
        return report

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="接口不存在")
        index = web_root / "index.html"
        if full_path:
            candidate = (web_root / full_path).resolve()
            try:
                inside = candidate == web_root or web_root in candidate.parents
            except Exception:
                inside = False
            if inside and candidate.is_file():
                return FileResponse(str(candidate))
        if index.exists():
            return FileResponse(str(index), media_type="text/html; charset=utf-8")
        return HTMLResponse(
            "<!doctype html><meta charset='utf-8'><title>幕间</title>"
            "<body style='font-family:Georgia,serif;padding:48px;background:#f4f0e6;color:#202b28'>"
            "<h1>幕间 API 已启动</h1><p>前端尚未构建。请在 <code>frontend/</code> 运行 "
            "<code>npm install && npm run build</code>，然后重启服务。</p>"
            "<p><a href='/docs'>查看 API 文档</a></p></body>",
            status_code=200,
        )

    return app


def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: Optional[str] = None,
    dist_dir: Optional[str] = None,
    open_browser: bool = True,
) -> int:
    app = create_app(data_dir=data_dir, dist_dir=dist_dir)
    url = f"http://{host}:{port}"
    print(f"幕间已启动：{url}  （Ctrl+C 退出）")
    startup = app.state.startup_info.get("import") or {}
    for err in startup.get("errors", []):
        print(f"文本包导入提示：{err.get('package')} → {err.get('error')}")
    if open_browser:
        threading.Timer(1.1, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_server())
