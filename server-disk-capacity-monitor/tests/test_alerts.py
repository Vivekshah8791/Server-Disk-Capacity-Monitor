"""Expected values are worked out by hand, never computed with the code under test."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import alerts

ROOT = Path(__file__).resolve().parent.parent
HEADER = "date,host,used_gb,total_gb,inode_pct\n"

UTIL = {"id": "1", "host": "h", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 3}
GROWTH = {"id": "2", "host": "h", "type": "daily_growth_gb", "min_delta_gb": 40, "streak_days": 2}
FULL = {"id": "3", "host": "h", "type": "days_to_full", "lookback_days": 1, "max_days_left": 5}
INODE = {"id": "4", "host": "h", "type": "inode_divergence", "min_gap_pct": 25}


def row(day, used, total=100, inode=0, host="h"):
    return f"2026-09-{day:02d},{host},{used},{total},{inode}\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_tool(self, csv_text, rules):
        rules_text = rules if isinstance(rules, str) else json.dumps(rules)
        return subprocess.run(
            [sys.executable, str(ROOT / "alerts.py"),
             self.write("u.csv", csv_text), self.write("r.json", rules_text)],
            capture_output=True, text=True)

    def lines(self, rows, rules):
        history = alerts.load_usage(self.write("u.csv", HEADER + "".join(rows)))
        return alerts.evaluate(history, alerts.load_rules(self.write("r.json", json.dumps(rules))))

    def days(self, rule, rows):
        """Days of September on which one rule fires."""
        return [int(line[8:10]) for line in self.lines(rows, [rule])]

    def used(self, rule, *values, **kw):
        """Same, for consecutive days starting on the 1st."""
        return self.days(rule, [row(d, v, **kw) for d, v in enumerate(values, 1)])


class Utilization(Base):
    def test_exactly_at_threshold_fires(self):
        self.assertEqual(self.used(UTIL, 84, 85), [2])

    def test_above_threshold_on_first_record_fires(self):
        self.assertEqual(self.used(UTIL, 90), [1])

    def test_hysteresis_suppresses_including_exact_reset_value(self):
        self.assertEqual(self.used(UTIL, 85, 90, 82, 85), [1])

    def test_rearms_strictly_below_reset_value(self):
        self.assertEqual(self.used(UTIL, 85, 81.9, 85), [1, 3])

    def test_float_trap_at_threshold(self):
        # 57/100*100 is 56.99999999999999 in binary floating point.
        self.assertEqual(self.used(dict(UTIL, threshold_pct=57), 57), [1])

    def test_float_trap_at_reset_value(self):
        # 57 is exactly 60 - 3, so it is not strictly below: no second alert.
        self.assertEqual(self.used(dict(UTIL, threshold_pct=60), 60, 57, 60), [1])


class DailyGrowth(Base):
    def test_below_minimum(self):
        self.assertEqual(self.used(GROWTH, 0, 39, 78, total=1000), [])

    def test_exactly_minimum_completes_streak(self):
        self.assertEqual(self.used(GROWTH, 0, 40, 80, total=1000), [3])

    def test_streak_too_short(self):
        self.assertEqual(self.used(GROWTH, 0, 40, total=1000), [])

    def test_continuing_streak_fires_once(self):
        self.assertEqual(self.used(GROWTH, 0, 50, 100, 150, 200, total=1000), [3])

    def test_broken_then_new_streak(self):
        self.assertEqual(self.used(GROWTH, 0, 50, 100, 100, 150, 200, total=1000), [3, 6])

    def test_missing_date_breaks_streak(self):
        rows = [row(d, u, 1000) for d, u in [(1, 0), (2, 50), (4, 150), (5, 200)]]
        self.assertEqual(self.days(GROWTH, rows), [])

    def test_new_streak_after_a_gap(self):
        rows = [row(d, u, 1000) for d, u in [(1, 0), (2, 50), (3, 100), (5, 200), (6, 250), (7, 300)]]
        self.assertEqual(self.days(GROWTH, rows), [3, 7])

    def test_one_day_streak(self):
        self.assertEqual(self.used(dict(GROWTH, streak_days=1), 0, 40, 80, 80, 120, total=1000), [2, 5])


class DaysToFull(Base):
    def test_exactly_at_limit(self):
        # growth 10, remaining 50 -> 5.0 days
        self.assertEqual(self.used(FULL, 40, 50), [2])

    def test_just_outside_limit(self):
        # growth 10, remaining 51 -> 5.1 days
        self.assertEqual(self.used(FULL, 39, 49), [])

    def test_zero_and_negative_growth(self):
        self.assertEqual(self.used(FULL, 99, 99, 98), [])

    def test_insufficient_history(self):
        self.assertEqual(self.used(dict(FULL, lookback_days=4), 60, 70, 80, 90), [])

    def test_average_uses_whole_lookback(self):
        # Day 3: (50-40)/2 = 5 per day, 50 left = 10 days. Last step alone would say 5.
        self.assertEqual(self.used(dict(FULL, lookback_days=2), 40, 40, 50), [])

    def test_fires_once_then_again_after_reset(self):
        self.assertEqual(self.used(FULL, 40, 50, 60, 60, 70), [2, 5])

    def test_gap_is_averaged_per_calendar_day(self):
        # +20 over 4 days = 5 per day, 40 left = 8 days (10 per record would give 4).
        self.assertEqual(self.days(FULL, [row(1, 40), row(5, 60)]), [])


class InodeDivergence(Base):
    def pct(self, *inodes):
        """Disk stays at 50%, so a gap of 25 means inode_pct 75."""
        return self.days(INODE, [row(d, 50, inode=i) for d, i in enumerate(inodes, 1)])

    def test_below(self):
        self.assertEqual(self.pct(50, 74.9), [])

    def test_exactly_at_gap(self):
        self.assertEqual(self.pct(74, 75), [2])

    def test_stays_above_then_crosses_again(self):
        self.assertEqual(self.pct(50, 80, 90, 74, 75), [2, 5])

    def test_first_record_has_no_previous_day(self):
        self.assertEqual(self.pct(90, 90), [])

    def test_missing_previous_day(self):
        rows = [row(1, 50, inode=50), row(3, 50, inode=90)]
        self.assertEqual(self.days(INODE, rows), [])

    def test_float_trap_at_gap(self):
        # 32.3 - 7.3 is exactly 25, but 24.999999999999996 in floating point.
        rows = [row(1, 73, 1000, 10), row(2, 73, 1000, 32.3)]
        self.assertEqual(self.days(INODE, rows), [2])


class Combined(Base):
    def test_input_order_does_not_matter(self):
        rows = [row(3, 90), row(1, 85), row(2, 70)]
        self.assertEqual(self.days(UTIL, rows), [1, 3])

    def test_hosts_keep_separate_state(self):
        rows = [row(1, 90, host="a"), row(1, 10, host="b"),
                row(2, 90, host="a"), row(2, 90, host="b")]
        rules = [dict(UTIL, id="1", host="a"), dict(UTIL, id="2", host="b")]
        got = [line.split()[:3] for line in self.lines(rows, rules)]
        self.assertEqual(got, [["2026-09-01", "1", "a"], ["2026-09-02", "2", "b"]])

    def test_two_rules_same_host_keep_separate_state(self):
        rules = [UTIL, dict(UTIL, id="2", threshold_pct=50)]
        got = [line.split()[:2] for line in self.lines([row(1, 60), row(2, 90)], rules)]
        self.assertEqual(got, [["2026-09-01", "2"], ["2026-09-02", "1"]])

    def test_same_day_sorted_by_numeric_then_text_id(self):
        rules = [dict(UTIL, id=i) for i in ("b", "10", "a", "2")]
        got = [line.split()[1] for line in self.lines([row(1, 90)], rules)]
        self.assertEqual(got, ["2", "10", "a", "b"])


class CommandLine(Base):
    def test_example_files_exact_output(self):
        result = subprocess.run(
            [sys.executable, "alerts.py", "examples/disk_usage.csv", "examples/rules.json"],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, (
            "2026-09-03      1   db-prod-01       utilization_pct >= 85%\n"
            "2026-09-05      2   app-node-02      daily_growth_gb >= 40GB (2d)\n"
            "2026-09-06      3   db-prod-01       days_to_full <= 5d (4d)\n"
            "2026-09-08      4   app-node-02      inode_divergence >= 25%\n"))

    def test_no_alerts_and_empty_rules_print_nothing(self):
        for rules in ([UTIL], []):
            result = self.run_tool(HEADER + row(1, 10), rules)
            self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_unknown_host_warns_on_stderr_only(self):
        result = self.run_tool(HEADER + row(1, 90), [dict(UTIL, host="typo")])
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertIn("typo", result.stderr)

    def assert_rejected(self, csv_text, rules, message):
        result = self.run_tool(csv_text, rules)
        self.assertEqual((result.returncode, result.stdout), (2, ""), message)
        self.assertIn(message, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_bad_csv(self):
        good = row(1, 10)
        cases = [
            ("", "missing column"),
            (HEADER, "no data rows"),
            ("date,host,used_gb,total_gb\n", "inode_pct"),
            (HEADER + "01-09-2026,h,1,100,0\n", "YYYY-MM-DD"),
            (HEADER + "2026-02-30,h,1,100,0\n", "no such date"),
            (HEADER + "2026-09-01,,1,100,0\n", "host is empty"),
            (HEADER + "2026-09-01,h,1,100\n", "expected 5 fields"),
            (HEADER + row(1, "abc"), "not a number"),
            (HEADER + row(1, "nan"), "used_gb"),
            (HEADER + row(1, "1e3"), "not a number"),
            (HEADER + row(1, 0, total=0), "greater than 0"),
            (HEADER + row(1, -1), "used_gb must be"),
            (HEADER + row(1, 101), "used_gb must be"),
            (HEADER + row(1, 1, inode=101), "inode_pct must be"),
            (HEADER + good + good, "line 3: duplicate record"),
        ]
        for text, message in cases:
            with self.subTest(message=message, text=text):
                self.assert_rejected(text, [UTIL], message)

    def test_bad_rules(self):
        no_param = {k: v for k, v in UTIL.items() if k != "threshold_pct"}
        cases = [
            ("[", "invalid JSON"),
            ("{}", "must be an array"),
            ([1], "must be a JSON object"),
            ([no_param], "missing 'threshold_pct'"),
            ([dict(UTIL, type="cpu")], "unknown rule type"),
            ([dict(UTIL, threshold_pct="85")], "must be a number"),
            ([dict(UTIL, threshold_pct=101)], "between 0 and 100"),
            ([dict(UTIL, hysteresis_pct=-1)], "between 0 and 100"),
            ([dict(GROWTH, streak_days=0)], "at least 1"),
            ([dict(FULL, lookback_days=1.5)], "whole number"),
            ([dict(GROWTH, streak_days=True)], "whole number"),
            ([UTIL, UTIL], "unique"),
        ]
        for rules, message in cases:
            with self.subTest(message=message):
                self.assert_rejected(HEADER + row(1, 10), rules, message)

    def test_missing_file_and_wrong_argument_count(self):
        for args in (["nope.csv", "nope.json"], []):
            result = subprocess.run([sys.executable, str(ROOT / "alerts.py"), *args],
                                    capture_output=True, text=True, cwd=self.dir)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

    def test_excel_bom_spaces_blank_lines_and_extra_column(self):
        text = "\ufeffdate, host, used_gb, total_gb, inode_pct, note\n\n2026-09-01, h, 90, 100, 0, x\n"
        result = self.run_tool(text, [UTIL])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("utilization_pct", result.stdout)


if __name__ == "__main__":
    unittest.main()
