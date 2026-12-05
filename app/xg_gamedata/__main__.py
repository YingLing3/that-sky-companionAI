# -*- coding: utf-8 -*-
"""命令行入口：python -m xg_gamedata <子命令>。"""
from __future__ import annotations

import argparse
import sys

from .common import GameDataError, final


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m xg_gamedata",
        description="小光游戏数据维护")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", default=None,
                        help="DATA 目录（默认 XG_DATA_DIR 或 xg_paths.DATA）")

    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("upgrade-0169", parents=[common],
                       help="把本机 0.16.8 账号地图目录一次性迁移到 0.16.9 tag")
    p.add_argument("--catalog", default=None, help="账号目录或包含多个账号目录的根；默认 DATA 下的 asset-catalog-acct")
    p.add_argument("--pins", default=None, help="catalog_account_pins.json；默认 DATA/runtime/private 下")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func="upgrade0169")

    p = sub.add_parser("status", parents=[common], help="哪些已完成")
    p.set_defaults(func="status")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "data", None):
            import os
            from pathlib import Path
            os.environ["XG_DATA_DIR"] = str(Path(args.data).expanduser().resolve())
        if args.func == "upgrade0169":
            from pathlib import Path
            from .common import resolve_data
            from . import upgrade0169
            import xg_paths
            data = Path(resolve_data(getattr(args, "data", None)))
            root = Path(args.catalog) if args.catalog else Path(xg_paths.ASSET_RELEASE) / "asset-catalog-acct"
            pins = Path(args.pins) if args.pins else data / "runtime/private/catalog_account_pins.json"
            target = root
            if (target / "manifest.json").is_file():
                reports = [upgrade0169.migrate_catalog(target, pins_path=pins, dry_run=args.dry_run)]
            else:
                reports = upgrade0169.migrate_all(target, pins_path=pins, dry_run=args.dry_run)
            final(True, kind="upgrade-0169", upgrade={"reports": reports,
                  "applied": sum(len(row.get("applied") or []) for row in reports),
                  "needs_regeneration": sum(len(row.get("needs_regeneration") or []) for row in reports)})
            return 0
        if args.func == "status":
            from .status import cmd_status
            return cmd_status(args)
        raise GameDataError("未知子命令：%s" % args.func, "unknown_command")
    except GameDataError as exc:
        extra = {key: getattr(exc, key) for key in ("stage", "child_code", "members", "difference_count")
                 if hasattr(exc, key)}
        final(False, error=exc.message, code=exc.code, **extra)
        return 1
    except KeyboardInterrupt:
        final(False, error="已中断；重新运行同一命令可以续跑。", code="interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - 给安装向导一行中文错误，不喷 traceback
        final(False, error="出错了：%s: %s" % (type(exc).__name__, str(exc)[:400]),
              code="unexpected")
        return 1


if __name__ == "__main__":
    sys.exit(main())
