"""V0.9 单文件容器：标准文本包 .sct / 清洗包 .scc（ZIP）。"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
import shutil
import uuid
import zipfile

SCT_SUFFIX = ".sct"
SCC_SUFFIX = ".scc"


class ContainerError(ValueError):
    pass


def write_directory_zip(
    src_dir: Path | str, dest_file: Path | str, arc_prefix: str = "", *, overwrite: bool = False
) -> Path:
    src = Path(src_dir).resolve()
    dest = Path(dest_file)
    if dest.exists() and not overwrite:
        raise ContainerError(f"目标文件已存在，拒绝覆盖：{dest.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # 唯一临时文件名，避免固定的 .tmp 名称被预先放置的文件干扰或删除。
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(src.rglob("*")):
                if not p.is_file():
                    continue
                relative = p.relative_to(src).as_posix()
                zf.write(p, f"{arc_prefix.strip('/')}/{relative}" if arc_prefix.strip('/') else relative)
        if dest.exists() and not overwrite:
            raise ContainerError(f"目标文件已存在，拒绝覆盖：{dest.name}")
        tmp.replace(dest)
    finally:
        if tmp.exists():
            try: tmp.unlink()
            except OSError: pass
    return dest


def extract_zip_safely(archive: Path | str, dest_dir: Path | str) -> Path:
    src = Path(archive)
    dest = Path(dest_dir)
    if not src.is_file() or not zipfile.is_zipfile(src):
        raise ContainerError(f"不是有效的 ZIP 容器：{src.name}")
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    try:
        with zipfile.ZipFile(src) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if not name or name.endswith("/"):
                    continue
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts:
                    raise ContainerError(f"容器内路径不安全：{name}")
                target = (root / Path(*pure.parts)).resolve()
                if target != root and root not in target.parents:
                    raise ContainerError(f"容器内路径不安全：{name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as zin, target.open("wb") as out:
                    shutil.copyfileobj(zin, out)
    except ContainerError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise ContainerError(f"读取 ZIP 容器失败：{exc}")
    return dest
