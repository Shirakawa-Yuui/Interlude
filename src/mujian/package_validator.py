"""阅读器标准包（mujian.textpack / format_version 3）校验器。

只依赖标准库；不导入任何清洗实现，确保阅读器只认格式、不解析脏文本。
返回可定位到文件/记录/字段的错误列表。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .package_files import jsonl_exists, open_jsonl_text


STANDARD_FORMAT = "mujian.textpack"
STANDARD_VERSION = 3
REQUIRED_FILES = ("manifest.json", "characters.json", "scenes.json", "textpack.jsonl")
KINDS = {"dialogue", "narration", "choice", "system"}


class PackageValidationError(ValueError):
    def __init__(self, message: str, issues: List[Dict[str, Any]] | None = None):
        super().__init__(message)
        self.issues = issues or []

    def to_dict(self) -> Dict[str, Any]:
        return {"message": str(self), "issues": self.issues}


def _issue(file: str, message: str, line: int | None = None, field: str | None = None, expected: str = "", actual: Any = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"file": file, "message": message}
    if line is not None:
        out["line"] = line
    if field:
        out["field"] = field
    if expected:
        out["expected"] = expected
    if actual is not None:
        out["actual"] = actual
    return out


def _load_json(root: Path, name: str, issues: List[Dict[str, Any]]) -> Any:
    p = root / name
    if not p.exists():
        issues.append(_issue(name, "缺少标准包必需文件"))
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        issues.append(_issue(name, f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}", line=exc.lineno))
    except (UnicodeDecodeError, OSError) as exc:
        issues.append(_issue(name, f"无法读取：{exc}"))
    return None


def validate_package_dir(path: Path | str, max_issues: int = 80) -> List[Dict[str, Any]]:
    root = Path(path).expanduser().resolve()
    issues: List[Dict[str, Any]] = []
    if not root.exists() or not root.is_dir():
        return [_issue(str(root), "标准包路径不存在或不是目录")]
    for name in REQUIRED_FILES:
        exists = jsonl_exists(root / name) if name in ("textpack.jsonl", "line_uid_map.jsonl") else (root / name).is_file()
        if not exists:
            issues.append(_issue(name, "缺少标准包必需文件"))
    manifest = _load_json(root, "manifest.json", issues) if (root / "manifest.json").exists() else None
    chars_obj = _load_json(root, "characters.json", issues) if (root / "characters.json").exists() else None
    scenes_obj = _load_json(root, "scenes.json", issues) if (root / "scenes.json").exists() else None
    if manifest is not None:
        if not isinstance(manifest, dict):
            issues.append(_issue("manifest.json", "顶层必须是对象", field="$"))
        else:
            if manifest.get("format") != STANDARD_FORMAT:
                issues.append(_issue("manifest.json", "format 不符", field="format", expected=STANDARD_FORMAT, actual=manifest.get("format")))
            if manifest.get("format_version") != STANDARD_VERSION:
                issues.append(_issue("manifest.json", "标准包版本不受支持", field="format_version", expected=str(STANDARD_VERSION), actual=manifest.get("format_version")))
            game = manifest.get("game")
            if not isinstance(game, dict) or not game.get("id") or not game.get("display_name"):
                issues.append(_issue("manifest.json", "game.id 与 game.display_name 必填", field="game", expected="{id,display_name}"))
            counts = manifest.get("counts")
            if not isinstance(counts, dict) or not isinstance(counts.get("lines"), int):
                issues.append(_issue("manifest.json", "counts.lines 必填且为整数", field="counts.lines"))
    game_id = str((manifest or {}).get("game", {}).get("id", "")) if isinstance(manifest, dict) else ""
    character_ids: set[str] = set()
    if chars_obj is not None:
        if not isinstance(chars_obj, dict) or not isinstance(chars_obj.get("characters"), list):
            issues.append(_issue("characters.json", "必须包含 characters 数组", field="characters"))
        else:
            for i, c in enumerate(chars_obj["characters"]):
                if not isinstance(c, dict) or not c.get("id") or not c.get("canonical_name"):
                    issues.append(_issue("characters.json", "角色对象缺少 id 或 canonical_name", field=f"characters[{i}]", expected="{id,canonical_name}"))
                    continue
                cid = str(c["id"])
                if cid in character_ids:
                    issues.append(_issue("characters.json", f"角色 id 重复：{cid}", field=f"characters[{i}].id", actual=cid))
                character_ids.add(cid)
                if game_id and c.get("game_id") and c.get("game_id") != game_id:
                    issues.append(_issue("characters.json", "角色 game_id 与 manifest 不一致", field=f"characters[{i}].game_id", expected=game_id, actual=c.get("game_id")))
    chapter_ids: set[str] = set()
    if scenes_obj is not None:
        if not isinstance(scenes_obj, dict) or not isinstance(scenes_obj.get("scenes"), list):
            issues.append(_issue("scenes.json", "必须包含 scenes 数组（内置章节）", field="scenes"))
        else:
            for i, s in enumerate(scenes_obj["scenes"]):
                if not isinstance(s, dict) or not s.get("id"):
                    issues.append(_issue("scenes.json", "章节对象缺少 id", field=f"scenes[{i}]"))
                    continue
                sid = str(s["id"])
                if sid in chapter_ids:
                    issues.append(_issue("scenes.json", f"章节 id 重复：{sid}", field=f"scenes[{i}].id", actual=sid))
                chapter_ids.add(sid)
    lines_path = root / "textpack.jsonl"
    if jsonl_exists(lines_path):
        seen_uid: set[str] = set()
        count = 0
        try:
            with open_jsonl_text(lines_path) as f:
                for line_no, raw in enumerate(f, 1):
                    if not raw.strip():
                        continue
                    count += 1
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        issues.append(_issue("textpack.jsonl", f"JSON 解析失败：{exc.msg}", line=line_no, actual=raw[:80]))
                        if len(issues) >= max_issues:
                            break
                        continue
                    if not isinstance(obj, dict):
                        issues.append(_issue("textpack.jsonl", "每行必须是 JSON 对象", line=line_no))
                        continue
                    for field in ("line_uid", "game_id", "scene_id", "speaker_id", "text", "raw_text", "kind", "gidx", "order_in_file"):
                        if field not in obj:
                            issues.append(_issue("textpack.jsonl", f"缺少字段 {field}", line=line_no, field=field))
                    uid = str(obj.get("line_uid", ""))
                    if uid:
                        if uid in seen_uid:
                            issues.append(_issue("textpack.jsonl", f"line_uid 重复：{uid}", line=line_no, field="line_uid", actual=uid))
                        seen_uid.add(uid)
                    if game_id and obj.get("game_id") != game_id:
                        issues.append(_issue("textpack.jsonl", "game_id 与 manifest 不一致", line=line_no, field="game_id", expected=game_id, actual=obj.get("game_id")))
                    sid = str(obj.get("scene_id", ""))
                    if chapter_ids and sid not in chapter_ids:
                        issues.append(_issue("textpack.jsonl", "scene_id 未在 scenes.json 中定义", line=line_no, field="scene_id", actual=sid))
                    if character_ids and str(obj.get("speaker_id", "")) not in character_ids:
                        issues.append(_issue("textpack.jsonl", "speaker_id 未在 characters.json 中定义", line=line_no, field="speaker_id", actual=obj.get("speaker_id")))
                    if obj.get("kind") not in KINDS:
                        issues.append(_issue("textpack.jsonl", "kind 不在允许枚举中", line=line_no, field="kind", expected=" / ".join(sorted(KINDS)), actual=obj.get("kind")))
                    for field in ("gidx", "order_in_file"):
                        if not isinstance(obj.get(field), int):
                            issues.append(_issue("textpack.jsonl", f"{field} 必须是整数", line=line_no, field=field))
                    if not isinstance(obj.get("text"), str) or not isinstance(obj.get("raw_text"), str):
                        issues.append(_issue("textpack.jsonl", "text / raw_text 必须是字符串", line=line_no, field="text"))
                    if len(issues) >= max_issues:
                        break
        except (UnicodeDecodeError, OSError) as exc:
            issues.append(_issue("textpack.jsonl", f"无法读取：{exc}"))
        if isinstance(manifest, dict) and isinstance(manifest.get("counts"), dict):
            expected_count = manifest["counts"].get("lines")
            if isinstance(expected_count, int) and expected_count != count and len(issues) < max_issues:
                issues.append(_issue("manifest.json", "counts.lines 与实际行数不一致", field="counts.lines", expected=str(count), actual=expected_count))
    return issues


def validate_package_dir_or_raise(path: Path | str) -> None:
    issues = validate_package_dir(path)
    if issues:
        first = issues[0]
        where = f"{first.get('file', '')}" + (f":{first['line']}" if first.get("line") else "") + (f" [{first['field']}]" if first.get("field") else "")
        raise PackageValidationError(f"标准包校验失败：{where}：{first['message']}（共 {len(issues)} 个错误）", issues)
