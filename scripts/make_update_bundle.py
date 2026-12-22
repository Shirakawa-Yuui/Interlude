"""生成 Interlude 发行包结构：完整 ZIP、组件 ZIP 与更新清单（暂不含客户端更新器）。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import zipfile


COMPONENTS = {
    "shell": ["resources/app", "Interlude.exe", "resources/update-config.json"],
    "web": ["resources/web"],
    "templates": ["resources/templates"],
    "backend": ["resources/backend/mujian-reader-server.exe"],
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def add_path(zf: zipfile.ZipFile, app_dir: Path, rel: str, arc_prefix: str = "") -> None:
    src = app_dir / rel
    if src.is_file():
        zf.write(src, f"{arc_prefix}/{rel}" if arc_prefix else rel)
        return
    if not src.exists():
        raise FileNotFoundError(f"缺少组件路径：{src}")
    for p in sorted(src.rglob("*")):
        if p.is_file():
            relname = p.relative_to(app_dir).as_posix()
            zf.write(p, f"{arc_prefix}/{relname}" if arc_prefix else relname)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-dir", required=True)
    ap.add_argument("--project-root", required=True)
    ap.add_argument("--output-root", required=True)
    args = ap.parse_args()

    project_root = Path(args.project_root).resolve()
    app_dir = Path(args.app_dir).resolve()
    output_root = Path(args.output_root).resolve()
    info = json.loads((project_root / "version.json").read_text(encoding="utf-8"))
    version = str(info["version"])
    channel = str(info.get("channel") or "stable")
    name_en = str(info.get("name_en") or "Interlude")
    channel_dir = output_root / channel
    version_dir = channel_dir / version
    if version_dir.exists():
        shutil.rmtree(version_dir)
    components_dir = version_dir / "components"
    components_dir.mkdir(parents=True, exist_ok=True)
    channel_dir.mkdir(parents=True, exist_ok=True)

    components_meta: dict[str, dict] = {}
    for name, paths in COMPONENTS.items():
        archive_name = f"{name}-{version}-win-x64.zip"
        archive = components_dir / archive_name
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel in paths:
                add_path(zf, app_dir, rel)
        components_meta[name] = {
            "version": version,
            "sha256": sha256_file(archive),
            "size": archive.stat().st_size,
            "url": f"{version}/components/{archive_name}",
            "target": paths[0],
            "targets": paths,
        }
        print(f"component {name}: {archive_name} ({archive.stat().st_size} bytes)")

    local_components = {
        "format": "interlude.components",
        "format_version": 1,
        "name": name_en,
        "version": version,
        "channel": channel,
        "components": {
            name: {"version": meta["version"], "sha256": meta["sha256"], "size": meta["size"]}
            for name, meta in components_meta.items()
        },
    }
    (app_dir / "resources" / "components.json").write_text(
        json.dumps(local_components, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    full_name = f"{name_en}-{version}-win-x64-full.zip"
    full_zip = version_dir / full_name
    with zipfile.ZipFile(full_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        add_path(zf, app_dir, ".", arc_prefix=app_dir.name)
    print(f"full package: {full_name} ({full_zip.stat().st_size} bytes)")

    manifest = {
        "format": "interlude.release",
        "format_version": 1,
        "name": name_en,
        "name_zh": info.get("name") or "幕间",
        "channel": channel,
        "version": version,
        "platform": "win32",
        "arch": "x64",
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "url_base": "channel-root",
        "components": components_meta,
        "full": {
            "url": f"{version}/{full_name}",
            "sha256": sha256_file(full_zip),
            "size": full_zip.stat().st_size,
        },
    }
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    (version_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")
    (channel_dir / "latest.json").write_text(manifest_text, encoding="utf-8")
    print(f"manifest: {channel_dir / 'latest.json'}")

    update = info.get("update") if isinstance(info.get("update"), dict) else {}
    if update.get("provider") == "github" and update.get("repository"):
        repository = str(update["repository"]).strip("/")
        tag_prefix = str(update.get("tag_prefix") or "v")
        tag = f"{tag_prefix}{version}"
        manifest_asset = str(update.get("manifest_asset") or "latest.json")
        github_dir = output_root.parent / "github-release" / tag
        if github_dir.exists():
            shutil.rmtree(github_dir)
        github_dir.mkdir(parents=True, exist_ok=True)
        github_components: dict[str, dict] = {}
        for name, meta in components_meta.items():
            asset_name = f"{name}-{version}-win-x64.zip"
            shutil.copy2(version_dir / "components" / asset_name, github_dir / asset_name)
            github_components[name] = {
                **meta,
                "url": f"https://github.com/{repository}/releases/download/{tag}/{asset_name}",
            }
        shutil.copy2(full_zip, github_dir / full_name)
        github_manifest = {
            **manifest,
            "components": github_components,
            "full": {
                **manifest["full"],
                "url": f"https://github.com/{repository}/releases/download/{tag}/{full_name}",
            },
            "github": {
                "repository": repository,
                "tag": tag,
                "manifest_asset": manifest_asset,
                "check_url": f"https://github.com/{repository}/releases/latest/download/{manifest_asset}",
            },
        }
        (github_dir / manifest_asset).write_text(
            json.dumps(github_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"github release assets: {github_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
