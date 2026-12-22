"""V0.9 清洗包 .scc（ZIP）管理、模板导出和阅读器内置清洗。"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional

from ..pipeline import CleanError, clean_directory, discover_text_files, slugify
from ..package_validator import PackageValidationError, validate_package_dir
from ..rulepacks import RulepackError, validate_rulepack_data
from .containers import ContainerError, write_directory_zip
from .library import LibraryError, import_standard_package


class CleaningError(ValueError):
    pass


_SAFE_UID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _root(data_root: Path | str) -> Path:
    p = Path(data_root) / "cleaning-packs"
    (p / "packs").mkdir(parents=True, exist_ok=True)
    return p


def _index_path(data_root: Path | str) -> Path:
    return _root(data_root) / "index.json"


def _read_index(data_root: Path | str) -> list[dict]:
    try:
        data = json.loads(_index_path(data_root).read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        out = []
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                out.append({"id": item["id"], "is_new": bool(item.get("is_new"))})
        return out
    except Exception:
        return []


def _write_index(data_root: Path | str, entries: list[dict]) -> None:
    _index_path(data_root).write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _pack_file(data_root: Path | str, pack_id: str) -> Optional[Path]:
    if not _SAFE_UID.fullmatch(str(pack_id or "")):
        return None
    p = _root(data_root) / "packs" / f"{pack_id}.scc"
    return p if p.is_file() else None


def _read_scc_data(path: Path) -> Dict[str, Any]:
    if not zipfile.is_zipfile(path):
        raise CleaningError("清洗包不是有效的 .scc ZIP 文件")
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if "rulepack.json" not in names:
                raise CleaningError("清洗包内缺少 rulepack.json")
            data = json.loads(zf.read("rulepack.json").decode("utf-8"))
            if "manifest.json" in names:
                try:
                    manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                    if manifest.get("format") not in (None, "mujian.cleaning-pack"):
                        raise CleaningError("清洗包 manifest.format 不正确")
                except CleaningError:
                    raise
                except Exception:
                    pass
    except CleaningError:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CleaningError(f"清洗包读取失败：{exc}")
    if not isinstance(data, dict):
        raise CleaningError("清洗包 rulepack.json 顶层必须是对象")
    issues = validate_rulepack_data(data)
    if issues:
        first = issues[0]
        raise CleaningError(f"清洗包校验失败：{first.path}：{first.message}（共 {len(issues)} 个问题）")
    return data


def _write_scc(path: Path, data: Dict[str, Any], original_bytes: Optional[bytes] = None) -> None:
    tmp = path.with_name(path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    if original_bytes is not None:
        tmp.write_bytes(original_bytes)
        tmp.replace(path)
        return
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("rulepack.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            zf.writestr("manifest.json", json.dumps({
                "format": "mujian.cleaning-pack", "format_version": 1,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            }, ensure_ascii=False, indent=2) + "\n")
        tmp.replace(path)
    finally:
        if tmp.exists():
            try: tmp.unlink()
            except OSError: pass


def _replace_scc_rulepack(path: Path, data: Dict[str, Any]) -> None:
    entries: Dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    entries[info.filename] = zf.read(info)
    except (zipfile.BadZipFile, OSError) as exc:
        raise CleaningError(f"清洗包读取失败：{exc}")
    entries["rulepack.json"] = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    entries.setdefault("manifest.json", (json.dumps({
        "format": "mujian.cleaning-pack", "format_version": 1,
    }, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    tmp = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, raw in entries.items():
                zf.writestr(name, raw)
        tmp.replace(path)
    except OSError as exc:
        raise CleaningError(f"清洗包写回失败：{exc}")
    finally:
        if tmp.exists():
            try: tmp.unlink()
            except OSError: pass


def _summary(uid: str, path: Path, is_new: bool) -> Dict[str, Any]:
    data = _read_scc_data(path)
    return {
        "id": uid,
        "rulepack_id": str(data.get("id") or ""),
        "name": str(data.get("name") or data.get("id") or uid),
        "description": str(data.get("description") or ""),
        "layout": str(data.get("layout") or ""),
        "for_work": str(data.get("for_work") or ""),
        "steps_count": len(data.get("steps") or []),
        "is_new": bool(is_new),
        "file_name": path.name,
    }


def list_cleaning_packs(data_root: Path | str) -> list[Dict[str, Any]]:
    root = _root(data_root)
    packs_dir = root / "packs"
    entries = _read_index(data_root)
    known = {e["id"] for e in entries}
    for path in sorted(packs_dir.glob("*.scc")):
        uid = path.name[:-4]
        if uid not in known:
            entries.append({"id": uid, "is_new": False})
    out: list[Dict[str, Any]] = []
    kept: list[dict] = []
    for e in entries:
        uid = e["id"]
        path = _pack_file(data_root, uid)
        if path is None:
            continue
        try:
            out.append(_summary(uid, path, bool(e.get("is_new"))))
            kept.append(e)
        except CleaningError:
            continue
    if kept != entries:
        _write_index(data_root, kept)
    return out


def add_cleaning_pack(data_root: Path | str, *, source_path: Optional[str] = None, content_base64: Optional[str] = None) -> Dict[str, Any]:
    raw_bytes: Optional[bytes] = None
    if content_base64 is not None:
        try:
            raw_bytes = base64.b64decode(str(content_base64), validate=True)
        except (binascii.Error, ValueError):
            raise CleaningError("清洗包内容不是有效的 base64")
    elif source_path:
        src = Path(str(source_path)).expanduser()
        if not src.is_file():
            raise CleaningError("清洗包文件不存在")
        if src.suffix.lower() != ".scc":
            raise CleaningError("请选择 .scc 清洗包文件")
        try:
            raw_bytes = src.read_bytes()
        except OSError as exc:
            raise CleaningError(f"清洗包读取失败：{exc}")
    else:
        raise CleaningError("请提供清洗包文件")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "rulepack.json" not in zf.namelist():
                raise CleaningError("清洗包内缺少 rulepack.json")
            data = json.loads(zf.read("rulepack.json").decode("utf-8"))
    except CleaningError:
        raise
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        raise CleaningError(f"清洗包不是有效的 .scc ZIP 文件：{exc}")
    if not isinstance(data, dict):
        raise CleaningError("清洗包 rulepack.json 顶层必须是对象")
    issues = validate_rulepack_data(data)
    if issues:
        first = issues[0]
        raise CleaningError(f"清洗包校验失败：{first.path}：{first.message}（共 {len(issues)} 个问题）")
    uid = "cp_" + uuid.uuid4().hex[:12]
    dest = _root(data_root) / "packs" / f"{uid}.scc"
    _write_scc(dest, data, original_bytes=raw_bytes)
    entries = _read_index(data_root)
    entries.append({"id": uid, "is_new": True})
    _write_index(data_root, entries)
    return _summary(uid, dest, True)


def delete_cleaning_pack(data_root: Path | str, pack_id: str) -> Dict[str, Any]:
    p = _pack_file(data_root, pack_id)
    if p is None:
        raise CleaningError("清洗包不存在")
    p.unlink()
    _write_index(data_root, [e for e in _read_index(data_root) if e["id"] != pack_id])
    return {"deleted": pack_id}


def update_cleaning_pack(data_root: Path | str, pack_id: str, *, name: Optional[str] = None, seen: Optional[bool] = None) -> Dict[str, Any]:
    p = _pack_file(data_root, pack_id)
    if p is None:
        raise CleaningError("清洗包不存在")
    entries = _read_index(data_root)
    if not any(e["id"] == pack_id for e in entries):
        entries.append({"id": pack_id, "is_new": False})
    if name is not None:
        new_name = str(name).strip()
        if not new_name:
            raise CleaningError("清洗包名称不能为空")
        if len(new_name) > 120:
            raise CleaningError("清洗包名称不能超过 120 个字符")
        data = _read_scc_data(p)
        data["name"] = new_name
        _replace_scc_rulepack(p, data)
    if seen is not None:
        for e in entries:
            if e["id"] == pack_id:
                e["is_new"] = not bool(seen)
    _write_index(data_root, entries)
    return _summary(pack_id, p, next((bool(e.get("is_new")) for e in entries if e["id"] == pack_id), False))


def reorder_cleaning_packs(data_root: Path | str, ids: Any) -> list[Dict[str, Any]]:
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise CleaningError("排序参数必须是清洗包 id 数组")
    items = {item["id"]: item for item in list_cleaning_packs(data_root)}
    if set(ids) != set(items) or len(ids) != len(set(ids)):
        raise CleaningError("清洗包排序列表与当前列表不一致")
    old = {e["id"]: bool(e.get("is_new")) for e in _read_index(data_root)}
    _write_index(data_root, [{"id": i, "is_new": old.get(i, bool(items[i].get("is_new")))} for i in ids])
    return list_cleaning_packs(data_root)


def _template_source() -> Path:
    override = os.environ.get("MUJIAN_TEMPLATES_DIR")
    if override and Path(override).is_dir():
        return Path(override)
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "assets" / "templates" / "cleaning-pack-base"
    return Path(__file__).resolve().parents[3] / "assets" / "templates" / "cleaning-pack-base"


def export_cleaning_template(target_dir: Path | str) -> Dict[str, Any]:
    raw = str(target_dir or "").strip()
    if not raw:
        raise CleaningError("请选择导出文件夹")
    root = Path(raw).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise CleaningError("导出文件夹不存在，请选择已存在的文件夹")
    src = _template_source()
    if not src.is_dir():
        raise CleaningError("清洗包基础模板文件缺失，请重新安装")
    name = "清洗包基础模板"
    dest = root / f"{name}.zip"
    n = 2
    while dest.exists():
        dest = root / f"{name}-{n}.zip"
        n += 1
    try:
        write_directory_zip(src, dest, arc_prefix=name)
    except OSError as exc:
        raise CleaningError(f"导出模板失败：{exc}")
    return {"export_path": str(dest), "file_count": sum(1 for p in src.rglob("*") if p.is_file())}


def discover_cleaning_input(input_dir: Path | str) -> Dict[str, Any]:
    raw = str(input_dir or "").strip()
    if not raw:
        raise CleaningError("请选择脏文本目录")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise CleaningError("脏文本目录不存在，请选择已存在的文件夹")
    try:
        files = discover_text_files(root, recursive=False)
    except CleanError as exc:
        raise CleaningError(str(exc))
    return {
        "input_dir": str(root),
        "display_name": root.name,
        "output_name": f"{root.name}.sct",
        "files": [{"rel_path": p.relative_to(root).as_posix(), "name": p.stem} for p in files],
    }


@contextmanager
def _temp_rulepack(data_root: Path | str, path: Path) -> Iterator[Path]:
    tmp_root = Path(data_root) / "cleaning-staging"
    tmp_root.mkdir(parents=True, exist_ok=True)
    rp = tmp_root / f"rulepack-{uuid.uuid4().hex}.json"
    rp.write_text(json.dumps(_read_scc_data(path), ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        yield rp
    finally:
        rp.unlink(missing_ok=True)


def run_cleaning(conn, data_root: Path | str, library_root: Path | str, config_root: Path | str, payload: Dict[str, Any]) -> Dict[str, Any]:
    pack_id = str(payload.get("pack_id") or "").strip()
    pack = _pack_file(data_root, pack_id)
    if pack is None:
        raise CleaningError("请先选择清洗包")
    raw_input = str(payload.get("input_dir") or "").strip()
    if not raw_input:
        raise CleaningError("请选择脏文本目录")
    input_dir = Path(raw_input).expanduser().resolve()
    if not input_dir.is_dir():
        raise CleaningError("脏文本目录不存在，请选择已存在的文件夹")
    mode = str(payload.get("mode") or "clean")
    if mode not in ("clean", "clean_and_load"):
        raise CleaningError("mode 只能是 clean 或 clean_and_load")
    display_name = str(payload.get("display_name") or "").strip() or input_dir.name
    slug_raw = str(payload.get("slug") or "").strip()
    scene_names = payload.get("scene_names") if isinstance(payload.get("scene_names"), dict) else None
    if scene_names:
        scene_names = {str(k): str(v).strip()[:80] for k, v in scene_names.items() if str(v).strip()}
    raw_included = payload.get("included_files")
    included_files = [str(x) for x in raw_included if isinstance(x, str)] if isinstance(raw_included, list) else None
    try:
        with _temp_rulepack(data_root, pack) as rp:
            if mode == "clean":
                raw_out = str(payload.get("output_path") or "").strip()
                out_path = Path(raw_out).expanduser().resolve() if raw_out else input_dir / f"{input_dir.name}.sct"
                if out_path.suffix.lower() != ".sct":
                    out_path = Path(str(out_path) + ".sct")
                if out_path.exists() and out_path.is_dir():
                    raise CleaningError("输出路径是一个文件夹，请指定 .sct 文件名")
                if not out_path.parent.is_dir():
                    raise CleaningError("输出位置不存在，请选择已存在的文件夹")
                if out_path.exists():
                    raise CleaningError("输出文件已存在，请换一个新文件名，避免覆盖现有文件")
                temp_parent = Path(data_root) / "cleaning-staging" / f"single-{uuid.uuid4().hex[:10]}"
                temp_parent.mkdir(parents=True, exist_ok=True)
                try:
                    result = clean_directory(
                        input_dir, temp_parent, rulepack=rp, display_name=display_name, slug="package", recursive=False,
                        scene_names=scene_names, include_paths=included_files,
                    )
                    built_dir = Path(result["out_dir"])
                    issues = validate_package_dir(built_dir)
                    if issues:
                        first = issues[0]
                        raise CleaningError(f"清洗结果标准包校验失败：{first.get('file')}：{first.get('message')}")
                    write_directory_zip(built_dir, out_path)
                finally:
                    shutil.rmtree(temp_parent, ignore_errors=True)
                return {
                    "mode": "clean", "out_dir": str(out_path), "out_file": str(out_path), "display_name": result["display_name"],
                    "lines": int(result["counts"].get("lines") or 0), "scenes": int(result["counts"].get("scenes") or 0),
                    "review_lines": int(result.get("review_lines") or 0), "warnings": result.get("warnings") or [],
                }
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            staging_parent = Path(data_root) / "cleaning-staging" / f"{stamp}-{uuid.uuid4().hex[:8]}"
            staging_parent.mkdir(parents=True, exist_ok=True)
            # 客户端 slug 不能直接作为目录名：统一 slugify 后再交给 clean_directory。
            run_slug = slugify(slug_raw or display_name, fallback=slugify(input_dir.name, fallback="cleaned"))
            try:
                result = clean_directory(
                    input_dir, staging_parent, rulepack=rp, display_name=display_name, slug=run_slug, recursive=False,
                    scene_names=scene_names, include_paths=included_files,
                )
                built_dir = Path(result["out_dir"])
                issues = validate_package_dir(built_dir)
                if issues:
                    first = issues[0]
                    raise CleaningError(f"清洗结果标准包校验失败：{first.get('file')}：{first.get('message')}")
                sct = staging_parent / "package.sct"
                write_directory_zip(built_dir, sct)
                imported = import_standard_package(conn, library_root, config_root, sct)
                shutil.rmtree(staging_parent, ignore_errors=True)
            finally:
                shutil.rmtree(staging_parent, ignore_errors=True)
            return {
                "mode": "clean_and_load", "game_id": imported["game_id"], "display_name": imported["display_name"],
                "lines": int(imported.get("lines") or 0), "scenes": int(imported.get("scenes") or 0),
                "library_path": imported.get("library_path"), "warnings": result.get("warnings") or [],
            }
    except (CleaningError, CleanError, RulepackError, PackageValidationError, LibraryError) as exc:
        if isinstance(exc, CleaningError):
            raise
        raise CleaningError(str(exc))
    except Exception as exc:
        raise CleaningError(f"清洗失败：{exc}")
