import unittest
from datetime import date
from unittest.mock import Mock, patch
from pipeline import daily_break


class DailyBreakPlannerTest(unittest.TestCase):
    def test_calendar_handles_year_boundary_and_monday(self):
        self.assertEqual(daily_break.next_monday(date(2026, 12, 31)), date(2027, 1, 4))
        self.assertEqual(daily_break.next_monday(date(2027, 1, 4)), date(2027, 1, 11))

    def test_reports_shortage_without_retrying_completed_dates(self):
        db = Mock()
        days = [{"date": f"2026-12-{i}", "status": "retained"} for i in range(10, 16)]
        days.append({"date": "2026-12-16", "status": "shortage", "missing": ["pet"]})
        db.rpc.return_value.execute.return_value.data = days
        with patch.object(daily_break, "get_supabase", return_value=db), patch("sys.argv", ["plan", "--start", "2026-12-10"]):
            with self.assertRaisesRegex(SystemExit, "Insufficient"):
                daily_break.main()
        db.rpc.assert_called_once_with("sync_plan_break_week", {"p_start": "2026-12-10"})
