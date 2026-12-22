"""阅读器本地服务入口（桌面 sidecar 用；不包含清洗器入口）。"""

from __future__ import annotations

import argparse
from typing import Optional, Sequence

from .server.app import run_server


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="mujian-reader-server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir")
    parser.add_argument("--seed-dir", dest="dist_dir", help="首次启动时复制进库的示例标准包目录")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    return run_server(host=args.host, port=args.port, data_dir=args.data_dir, dist_dir=args.dist_dir, open_browser=False)


if __name__ == "__main__":
    raise SystemExit(main())

