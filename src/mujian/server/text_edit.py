"""对白正文编辑：同步阅读器库数据库与标准包副本，并保留可恢复的标准包原文。"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any, Dict

from ..normalization import count_chars, count_sentences
from ..reports import write_report
from .db import utcnow
from .game_catalog import refresh_game_catalog
from .importer import mark_package_imported
from .read_indexes import bump_game_revision

MAX_TEXT_LENGTH = 20000


class TextEditError(ValueError):
    pass


def _package_dir(library_root: Path | str, game_id: str) -> Path:
    p = (Path(library_root) / game_id).resolve()
    if not (p / "manifest.json").is_file() or not (p / "textpack.jsonl").is_file():
        raise TextEditError("阅读器库中的标准包副本不存在，无法修改台词")
    return p


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def _write_package_text(library_root: Path | str, game_id: str, line_uid: str, new_text: str) -> None:
    """把文本写回标准包 textpack，并同步包内场景 / 角色 / 质量报告的统计。"""
    pkg = _package_dir(library_root, game_id)
    textpack_path = pkg / "textpack.jsonl"
    lines = [json.loads(raw) for raw in textpack_path.read_text(encoding="utf-8").splitlines() if raw.strip()]
    rec = next((x for x in lines if x.get("line_uid") == line_uid), None)
    if rec is None:
        raise TextEditError("标准包副本中找不到这句台词")
    rec["text"] = new_text
    rec["char_count"] = count_chars(new_text)
    rec["sentence_count"] = count_sentences(new_text)
    rec["ruby"] = []
    tmp = textpack_path.with_name(textpack_path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for item in lines:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    tmp.replace(textpack_path)

    scenes_path = pkg / "scenes.json"
    if scenes_path.is_file():
        scenes_obj = json.loads(scenes_path.read_text(encoding="utf-8"))
        by_scene: Dict[str, int] = {}
        for item in lines:
            sid = str(item.get("scene_id") or "")
            by_scene[sid] = by_scene.get(sid, 0) + int(item.get("char_count") or 0)
        for sc in scenes_obj.get("scenes") or []:
            sc["char_count"] = by_scene.get(str(sc.get("id") or ""), 0)
        _write_json(scenes_path, scenes_obj)

    chars_path = pkg / "characters.json"
    if chars_path.is_file():
        chars_obj = json.loads(chars_path.read_text(encoding="utf-8"))
        by_char: Dict[str, int] = {}
        by_count: Dict[str, int] = {}
        for item in lines:
            sid = str(item.get("speaker_id") or "")
            by_char[sid] = by_char.get(sid, 0) + int(item.get("char_count") or 0)
            by_count[sid] = by_count.get(sid, 0) + 1
        for ch in chars_obj.get("characters") or []:
            cid = str(ch.get("id") or "")
            ch["char_count"] = by_char.get(cid, 0)
            ch["line_count"] = by_count.get(cid, 0)
        _write_json(chars_path, chars_obj)

    manifest_path = pkg / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    quality = manifest.get("quality")
    if isinstance(quality, dict):
        counts: Dict[str, int] = {}
        for item in lines:
            sid = str(item.get("speaker_id") or "")
            counts[sid] = counts.get(sid, 0) + int(item.get("char_count") or 0)
        for row in quality.get("speaker_counts") or []:
            cid = str(row.get("character_id") or "")
            if cid in counts:
                row["char_count"] = counts[cid]
    manifest_counts = manifest.get("counts")
    if isinstance(manifest_counts, dict) and "chars" in manifest_counts:
        manifest_counts["chars"] = sum(int(x.get("char_count") or 0) for x in lines)
    _write_json(manifest_path, manifest)
    try:
        write_report(pkg, manifest, lines)
    except Exception:
        pass


def _refresh_line_fts(conn: sqlite3.Connection, line_id: int, new_text: str) -> None:
    old = conn.execute("SELECT speaker_search FROM lines_fts WHERE rowid=?", (line_id,)).fetchone()
    speaker_search = str(old["speaker_search"]) if old and old["speaker_search"] else ""
    conn.execute("DELETE FROM lines_fts WHERE rowid=?", (line_id,))
    conn.execute("INSERT INTO lines_fts(rowid, text, speaker_search) VALUES (?,?,?)", (line_id, new_text, speaker_search))


def _recalc_stats(conn: sqlite3.Connection, game_id: str) -> None:
    conn.execute(
        "UPDATE scenes SET char_count=COALESCE((SELECT SUM(char_count) FROM lines WHERE game_id=scenes.game_id AND scene_id=scenes.id),0) WHERE game_id=?",
        (game_id,),
    )


def _base_text(conn: sqlite3.Connection, line_uid: str, current_text: str) -> tuple[str, Any]:
    ov = conn.execute("SELECT * FROM line_overrides WHERE line_uid=?", (line_uid,)).fetchone()
    if ov is not None and ov["base_text"] is not None:
        return str(ov["base_text"]), ov
    return current_text, ov


def line_text_meta(conn: sqlite3.Connection, line_uid: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM lines WHERE line_uid=?", (line_uid,)).fetchone()
    if not row:
        raise TextEditError("台词不存在")
    standard, ov = _base_text(conn, line_uid, str(row["text"]))
    has_text_override = ov is not None and ov["text"] is not None
    return {
        "standard_text": standard,
        "has_text_override": has_text_override,
        "can_restore": ov is not None and ov["base_text"] is not None and has_text_override,
    }


def save_line_text(conn: sqlite3.Connection, library_root: Path | str, line_uid: str, raw_text: Any) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM lines WHERE line_uid=?", (line_uid,)).fetchone()
    if not row:
        raise TextEditError("台词不存在")
    if not isinstance(raw_text, str):
        raise TextEditError("台词正文必须是文本")
    new_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if not new_text.strip():
        raise TextEditError("台词正文不能为空")
    if len(new_text) > MAX_TEXT_LENGTH:
        raise TextEditError(f"台词正文不能超过 {MAX_TEXT_LENGTH} 个字符")
    if new_text == str(row["text"]):
        return {"line": None, "changed": False, **line_text_meta(conn, line_uid)}
    gid = str(row["game_id"])
    ov = conn.execute("SELECT * FROM line_overrides WHERE line_uid=?", (line_uid,)).fetchone()
    base = str(ov["base_text"]) if ov is not None and ov["base_text"] is not None else str(row["text"])
    _write_package_text(library_root, gid, line_uid, new_text)
    now = utcnow()
    if ov is not None:
        conn.execute(
            "UPDATE line_overrides SET text=?, base_text=?, updated_at=? WHERE line_uid=?",
            (new_text, base, now, line_uid),
        )
    else:
        conn.execute(
            "INSERT INTO line_overrides(line_uid,game_id,speaker_id,kind,note,text,base_text,updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (line_uid, gid, row["speaker_id"], row["kind"], row["override_note"] or "", new_text, base, now),
        )
    conn.execute(
        "UPDATE lines SET text=?, char_count=?, sentence_count=?, ruby='[]', overridden=1 WHERE line_uid=?",
        (new_text, count_chars(new_text), count_sentences(new_text), line_uid),
    )
    _refresh_line_fts(conn, int(row["id"]), new_text)
    _recalc_stats(conn, gid)
    mark_package_imported(conn, _package_dir(library_root, gid), gid)
    refresh_game_catalog(conn, gid)
    bump_game_revision(conn, gid)
    return {"changed": True, "line_uid": line_uid, "text": new_text, "standard_text": base, "has_text_override": True, "can_restore": True}


def restore_line_text(conn: sqlite3.Connection, library_root: Path | str, line_uid: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM lines WHERE line_uid=?", (line_uid,)).fetchone()
    if not row:
        raise TextEditError("台词不存在")
    ov = conn.execute("SELECT * FROM line_overrides WHERE line_uid=?", (line_uid,)).fetchone()
    if ov is None or ov["base_text"] is None:
        return {"changed": False, **line_text_meta(conn, line_uid)}
    base = str(ov["base_text"])
    gid = str(row["game_id"])
    _write_package_text(library_root, gid, line_uid, base)
    conn.execute("UPDATE line_overrides SET text=NULL, base_text=NULL, updated_at=? WHERE line_uid=?", (utcnow(), line_uid))
    conn.execute(
        "UPDATE lines SET text=?, char_count=?, sentence_count=?, ruby='[]' WHERE line_uid=?",
        (base, count_chars(base), count_sentences(base), line_uid),
    )
    _refresh_line_fts(conn, int(row["id"]), base)
    _recalc_stats(conn, gid)
    mark_package_imported(conn, _package_dir(library_root, gid), gid)
    refresh_game_catalog(conn, gid)
    bump_game_revision(conn, gid)
    return {"changed": True, "line_uid": line_uid, "text": base, "standard_text": base, "has_text_override": False, "can_restore": False}
