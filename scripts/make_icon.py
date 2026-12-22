"""从 256px 原图生成 Electron / Windows 用的多尺寸 ICO。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "desktop" / "reader" / "assets"
SOURCE = ASSETS / "icon-256.png"
TARGET = ASSETS / "icon.ico"
SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (72, 72), (96, 96), (128, 128), (256, 256)]


def main() -> None:
    image = Image.open(SOURCE).convert("RGBA")
    if image.size != (256, 256):
        raise SystemExit(f"icon-256.png 应为 256×256，实际 {image.size}")
    image.save(TARGET, format="ICO", sizes=SIZES)
    print(f"generated {TARGET} ({TARGET.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
