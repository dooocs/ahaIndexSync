"""Schedule seven Shanghai dates independently from the AI news edition."""
import argparse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from infra.db import get_supabase


def next_monday(today: date) -> date:
    return today + timedelta(days=7 - today.weekday())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, help="First date; defaults to next Monday")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start = args.start or next_monday(today)
    result = get_supabase().rpc("sync_plan_break_week", {"p_start": start.isoformat()}).execute().data
    if not isinstance(result, list) or len(result) != 7:
        raise RuntimeError("Incomplete weekly planner receipt")
    for row in result:
        print(row["date"], row["status"], ", ".join(row.get("missing", [])))
    if any(row["status"] == "shortage" for row in result):
        raise SystemExit("Insufficient editorial stock; completed dates were retained.")


if __name__ == "__main__":
    main()
