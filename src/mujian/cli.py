"""幕间命令行入口：clean * 与 serve。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, List, Optional

from . import __version__
from .pipeline import (
    CleanError,
    clean_directory,
    detect_file,
    rebind_package,
    regenerate_report,
    review_queue,
    scan_directory,
)
from .profiles import ProfileError
from .rulepacks import RulepackError, load_rulepack, validate_rulepack_data
from .package_validator import PackageValidationError, validate_package_dir


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _cmd_scan(args: argparse.Namespace) -> int:
    result = scan_directory(
        args.dir,
        recursive=args.recursive,
        encoding_override=args.encoding,
        extra_profile_dir=args.profile_dir,
        profile_spec=args.profile,
    )
    if args.json:
        _print_json(result)
        return 0
    print(f"目录  {result['directory']}")
    print(f"文件  {result['file_count']} 个 · 适合的 Profile  {result['profile']['id'] if result['profile'] else '—'}")
    print()
    print("编码")
    for f in result["files"]:
        flags = "歧义" if f["ambiguous"] else "确定"
        print(f"  {f['file']:<28} {f['encoding']:<10} {f['confidence']:.2f} {flags:<4} {f['language']:<7} {f['text_lines']} 行")
    layout = result["layout"]
    print()
    print(f"布局  {layout['layout']}  ({layout['confidence'] * 100:.1f}%)  Profile: {layout['profile_id'] or '—'}")
    feats = "  ".join(f"{k}={v:.2f}" for k, v in layout["features"].items() if v)
    print(f"特征  {feats}")
    for s in layout["samples"][:5]:
        print(f"  样本  {s.get('file')}:{s.get('line')}  {s.get('text')}")
    for warning in result["warnings"]:
        print(f"注意  {warning}")
    return 0


def _cmd_detect(args: argparse.Namespace) -> int:
    result = detect_file(args.file, encoding_override=args.encoding, extra_profile_dir=args.profile_dir)
    if args.json:
        _print_json(result)
        return 0
    enc = result["encoding"]
    layout = result["layout"]
    print(f"文件  {result['file']}  ({result['size_bytes']} bytes, {result['text_lines']} 行)")
    print(f"编码  {enc['encoding']}  confidence={enc['confidence']:.3f}  语言={enc['language']}  歧义={'是' if enc['ambiguous'] else '否'}")
    print(f"布局  {layout['layout']}  confidence={layout['confidence']:.3f}  Profile={layout['profile_id'] or '—'}")
    print("特征  " + "  ".join(f"{k}={v:.2f}" for k, v in layout["features"].items() if v))
    for s in layout["samples"][:6]:
        print(f"  样本  {s.get('file')}:{s.get('line')}  {s.get('text')}")
    for warning in enc.get("warnings", []) + layout.get("warnings", []):
        print(f"注意  {warning}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    result = clean_directory(
        args.dir,
        args.out,
        profile_spec=args.profile,
        rulepack=args.rulepack,
        display_name=args.name,
        slug=args.slug,
        recursive=args.recursive,
        encoding_override=args.encoding,
        extra_profile_dir=args.profile_dir,
        developer=args.developer,
    )
    if args.json:
        _print_json(result)
        return 0
    c = result["counts"]
    print(f"已生成文本包  {result['out_dir']}")
    print(f"作品  {result['display_name']}  ({result['game_id']})")
    print(f"Profile  {result['profile']}")
    print(f"文件 {c['files']} · 标准化行 {c['lines']} · 角色 {c['characters']} · 章节 {c['scenes']} · 待复核 {c['review_lines']}")
    stages = result["rebind"]
    print(
        "锚点  "
        + "  ".join(f"{k}={v}" for k, v in stages.items())
        + f"  旧锚点待确认={result['old_missing']}"
    )
    for w in result["warnings"]:
        print(f"注意  {w}")
    print(f"质量报告  {Path(result['out_dir']) / 'report.html'}")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    result = review_queue(args.package)
    if args.json:
        _print_json(result)
        return 0
    print(f"待复核队列 · {result['game']} · {len(result['queue'])} / {result['total_lines']} 行")
    if not result["queue"]:
        print("没有待复核行。")
    for i, item in enumerate(result["queue"][: args.limit], 1):
        where = f"{item['source_path']}:{item['source_line_start']}"
        print(
            f"{i:>3}. {where:<16} conf={item['confidence']:.2f}  "
            f"{item['raw_speaker'] or '—':<10} {','.join(item['review_reasons'])}"
        )
        print(f"     {item['text']}")
    if len(result["queue"]) > args.limit:
        print(f"……其余 {len(result['queue']) - args.limit} 条请使用 --json 或服务端「校对台」查看。")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    result = regenerate_report(args.package)
    if args.json:
        _print_json(result)
    else:
        print(f"已重新生成质量报告  {result['report']}  ({result['lines']} 行，其中待复核 {result['review_lines']} 行)")
    return 0


def _cmd_rebind(args: argparse.Namespace) -> int:
    result = rebind_package(args.package)
    if args.json:
        _print_json(result)
    else:
        r = result["report"]
        print(f"锚点校验完成  {result['package']}")
        print("  " + "  ".join(f"{k}={v}" for k, v in r["stages"].items()) + f"  旧锚点待确认={r['old_missing']}")
    return 0


def _cmd_validate_rulepack(args: argparse.Namespace) -> int:
    try:
        profile = load_rulepack(args.file)
    except RulepackError as exc:
        if args.json:
            _print_json({"valid": False, "message": str(exc), "issues": [i.to_dict() for i in exc.issues]})
        else:
            print(f"规则包无效：{exc}", file=sys.stderr)
            for issue in exc.issues[:30]:
                print(f"  {issue.path}: {issue.message}（期望 {issue.expected}；实际 {issue.actual!r}）")
        return 2
    if args.json:
        _print_json({"valid": True, "id": profile.id, "name": profile.name, "layout": profile.layout, "steps": len(profile.steps)})
    else:
        print(f"规则包有效：{profile.id} · {profile.name} · {profile.layout} · {len(profile.steps)} 条规则")
    return 0


def _cmd_validate_package(args: argparse.Namespace) -> int:
    issues = validate_package_dir(args.package)
    if args.json:
        _print_json({"valid": not issues, "issues": issues})
    elif issues:
        print(f"标准包无效：{len(issues)} 个问题", file=sys.stderr)
        for item in issues[:30]:
            where = item.get("file", "") + (f":{item['line']}" if item.get("line") else "") + (f" [{item['field']}]" if item.get("field") else "")
            print(f"  {where}：{item['message']}" + (f"（期望 {item.get('expected')}；实际 {item.get('actual')!r}）" if item.get("expected") else ""))
    else:
        print(f"标准包有效：{Path(args.package).resolve()}")
    return 0 if not issues else 2


def _cmd_serve(args: argparse.Namespace) -> int:
    from .server.app import run_server
    return run_server(
        host=args.host,
        port=args.port,
        data_dir=args.data_dir,
        dist_dir=args.dist_dir,
        open_browser=not args.no_browser,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mujian",
        description="幕间（Interlude）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "常用：\n"
            "  python -m mujian clean run sample-data --out dist --name \"示例作品\"\n"
            "  python -m mujian serve\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"mujian {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    clean = sub.add_parser("clean", help="清洗管线")
    csub = clean.add_subparsers(dest="clean_command", required=True)

    p_scan = csub.add_parser("scan", help="扫描目录、编码与布局")
    p_scan.add_argument("dir")
    p_scan.add_argument("--recursive", action="store_true")
    p_scan.add_argument("--encoding", help="强制编码（如 gb18030 / cp932 / utf-8）")
    p_scan.add_argument("--profile", default="auto", help="auto 或 profile id / YAML")
    p_scan.add_argument("--profile-dir")
    p_scan.add_argument("--json", action="store_true")
    p_scan.set_defaults(func=_cmd_scan)

    p_detect = csub.add_parser("detect", help="检测单个文件的编码与布局")
    p_detect.add_argument("file")
    p_detect.add_argument("--encoding")
    p_detect.add_argument("--profile-dir")
    p_detect.add_argument("--json", action="store_true")
    p_detect.set_defaults(func=_cmd_detect)

    p_run = csub.add_parser("run", help="清洗并输出文本包")
    p_run.add_argument("dir")
    p_run.add_argument("--profile", default="auto", help="auto / 内置 id / YAML 路径")
    p_run.add_argument("--rulepack", help="版本化 JSON 规则包路径（mujian.rulepack/1）；不选则使用默认规则")
    p_run.add_argument("--out", default="dist", help="输出父目录；实际包位于 <out>/<slug>")
    p_run.add_argument("--name", help="显示名（默认取目录名，可后改且不影响目录）")
    p_run.add_argument("--slug", help="输出目录名；默认由显示名生成")
    p_run.add_argument("--developer")
    p_run.add_argument("--recursive", action="store_true")
    p_run.add_argument("--encoding", help="本次强制所有文件的编码（auto=按 Profile）")
    p_run.add_argument("--profile-dir", help="额外 Profile 目录")
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=_cmd_run)

    p_review = csub.add_parser("review", help="查看低置信度复核队列")
    p_review.add_argument("package")
    p_review.add_argument("--limit", type=int, default=30)
    p_review.add_argument("--json", action="store_true")
    p_review.set_defaults(func=_cmd_review)

    p_report = csub.add_parser("report", help="从文本包重新生成 HTML 质量报告")
    p_report.add_argument("package")
    p_report.add_argument("--json", action="store_true")
    p_report.set_defaults(func=_cmd_report)

    p_rebind = csub.add_parser("rebind", help="校验/恢复已有文本包的行锚点")
    p_rebind.add_argument("package")
    p_rebind.add_argument("--json", action="store_true")
    p_rebind.set_defaults(func=_cmd_rebind)

    p_validate_rp = csub.add_parser("validate-rulepack", help="校验 LLM 生成的规则包并定位错误")
    p_validate_rp.add_argument("file")
    p_validate_rp.add_argument("--json", action="store_true")
    p_validate_rp.set_defaults(func=_cmd_validate_rulepack)

    p_validate_pkg = csub.add_parser("validate-package", help="校验阅读器标准包格式")
    p_validate_pkg.add_argument("package")
    p_validate_pkg.add_argument("--json", action="store_true")
    p_validate_pkg.set_defaults(func=_cmd_validate_package)

    p_serve = sub.add_parser("serve", help="启动本地 Web 工作台（FastAPI + 已构建前端）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--data-dir", help="数据库与运行数据目录（默认 ./data）")
    p_serve.add_argument("--dist-dir", help="文本包父目录（默认 ./dist）")
    p_serve.add_argument("--no-browser", action="store_true")
    p_serve.set_defaults(func=_cmd_serve)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (CleanError, ProfileError, RulepackError, PackageValidationError, FileNotFoundError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
