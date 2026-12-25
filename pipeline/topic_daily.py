"""CLI entrypoint for the Proposition-Driven Daily Report Engine.

Examples:
    # Run live against Octopus observations for today and persist to Supabase:
    python3 -m pipeline.topic_daily

    # Backtest on a specific historical date in dry-run mode and export Markdown + JSON:
    python3 -m pipeline.topic_daily --date 2026-12-20 --dry-run --output-dir ./out_topics

    # Offline evaluation from a local fixture JSON file:
    python3 -m pipeline.topic_daily --input-file ./fixture_repos.json --dry-run --no-network --output-dir ./out_topics
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from infra.time_utils import get_today_str
from pipeline.topic_engine import run_all_topics


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run Proposition-Driven Daily Report Engine")
    parser.add_argument("--date", default="", help="业务日期 YYYY-MM-DD（默认北京时间今天）")
    parser.add_argument("--suffix", default=os.getenv("TABLE_SUFFIX", ""), help="表后缀，如 _test")
    parser.add_argument("--dry-run", action="store_true", help="仅计算与输出产物，不写 Supabase")
    parser.add_argument("--no-network", action="store_true", help="禁用外部 GitHub API 与网页探测（离线夹具回测）")
    parser.add_argument("--input-file", type=Path, default=None, help="使用本地 JSON 观察记录文件替代数据库读取")
    parser.add_argument("--output-dir", type=Path, default=None, help="将产出的 JSON 与 Markdown 写入指定目录")
    parser.add_argument("--max-candidates", type=int, default=12, help="单日进入 Stage 3/4 深度推理的最大仓库数")
    args = parser.parse_args(argv)

    report_date = args.date.strip() or get_today_str()
    observations: list[dict] | None = None
    sb = None

    if args.input_file is not None:
        raw = json.loads(args.input_file.read_text(encoding="utf-8"))
        observations = raw if isinstance(raw, list) else raw.get("observations", [])
    else:
        from pipeline.runner import get_supabase

        sb = get_supabase()

    reports = run_all_topics(
        report_date=report_date,
        sb=sb,
        observations=observations,
        table_suffix=args.suffix,
        dry_run=args.dry_run,
        enable_network_probes=not args.no_network,
        max_deep_candidates=args.max_candidates,
        output_dir=args.output_dir,
    )

    publish_ready = bool(reports) and not args.dry_run and args.suffix == ""
    if publish_ready and (gh_out := os.environ.get("GITHUB_OUTPUT")):
        with open(gh_out, "a", encoding="utf-8") as stream:
            stream.write("publish_ready=true\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
