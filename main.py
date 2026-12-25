#!/usr/bin/env python3
"""
AhaIndexSync Pipeline 统一入口

用法:
    python main.py                          # 默认 daily 模式
    python main.py --mode test --suffix _test
"""

import argparse
import os
from datetime import date
from pipeline.runner import run_pipeline


def main():
    parser = argparse.ArgumentParser(description="AhaIndexSync Pipeline")
    parser.add_argument("--mode", default=os.getenv("RUN_MODE", "daily"), help="运行模式: daily / test / manual")
    parser.add_argument("--suffix", default=os.getenv("TABLE_SUFFIX", ""), help="表后缀，如 _test")
    parser.add_argument("--date", default="", help="指定 snapshot_date（如 2026-05-03），用于回补历史数据")
    parser.add_argument("--check-input", action="store_true", help="只读核对指定日期的日报输入")
    parser.add_argument("--topics", action="store_true", help="运行新版命题专题研判引擎（命题一：SaaS 化机会）")
    parser.add_argument("--dry-run", action="store_true", help="命题模式下仅本地推演不写库")
    args = parser.parse_args()
    if args.topics:
        from pipeline.topic_daily import main as run_topic_cli

        cli_args = ["--suffix", args.suffix]
        if args.date:
            cli_args.extend(["--date", args.date])
        if args.dry_run or args.mode == "test":
            if args.dry_run:
                cli_args.append("--dry-run")
        run_topic_cli(cli_args)
        return
    if args.check_input:
        from pipeline.octopus_input import prepare_daily_input
        from pipeline.runner import get_supabase
        from infra.time_utils import get_today_str
        day = args.date or get_today_str()
        receipt = prepare_daily_input(get_supabase(), day, args.suffix, preview=True)
        print(f"{day} · {receipt['collection_status']} · {receipt['count']} 条订阅素材")
        return

    publish_ready = run_pipeline(
        mode=args.mode,
        table_suffix=args.suffix,
        override_date=args.date or date.today().isoformat(),
    )
    if publish_ready and (output := os.environ.get("GITHUB_OUTPUT")):
        with open(output, "a", encoding="utf-8") as stream:
            stream.write("publish_ready=true\n")


if __name__ == "__main__":
    main()
