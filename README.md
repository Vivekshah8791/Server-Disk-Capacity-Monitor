# Server Disk Capacity Monitor

A zero-dependency Python 3 CLI tool that reads daily disk and inode usage snapshots (CSV) and alert rules (JSON), evaluates capacity-exhaustion rules per host in chronological order, and prints one line per triggered alert ordered by `date` then `rule_id`.

## Requirements & Installation
- **Python Version:** Python 3.8 or newer (verified on Python 3.12.3).
- **Dependencies:** None. Uses only the Python standard library (`csv`, `json`, `re`, `sys`, `datetime`, `decimal`, `fractions`, `typing`, `unittest`) — no `pip install` required.

## How to Run
Run from the project root directory with a single command:
```bash
python alerts.py disk_usage.csv rules.json
```
Run with the included sample files:
```bash
python alerts.py examples/disk_usage.csv examples/rules.json
```
Run the automated test suite (38 unit and CLI integration tests):
```bash
python -m unittest discover -s tests -v
```
- **Inputs:** CSV with header `date,host,used_gb,total_gb,inode_pct` (rows may be in any order) and a JSON array of rules (`utilization_pct`, `daily_growth_gb`, `days_to_full`, `inode_divergence`).
- **Output & Exit Codes:** Prints alerts to `stdout` (silent when no rule fires; warnings for hosts absent from the CSV go to `stderr`). Exits with `0` on success, or `2` with an error message on `stderr` for invalid input/configuration.

## Core Alert Formulas & Trigger Logic
- **`utilization_pct`**: `disk_util_pct = (used_gb / total_gb) * 100` — fires when `disk_util_pct >= threshold_pct`; remains suppressed until utilization drops strictly below `threshold_pct - hysteresis_pct`.
- **`daily_growth_gb`**: `daily_increase = current_used_gb - previous_used_gb` (consecutive calendar days) — fires on the exact day `daily_increase >= min_delta_gb` reaches `streak_days` consecutive days; resets if growth slows or a date is missing.
- **`days_to_full`**: `days_left = (total_gb - used_gb) / avg_daily_growth` over the last `lookback_days` transitions — evaluates only when `avg_daily_growth > 0` and fires on the first day `days_left <= max_days_left`; re-arms once the condition becomes false.
- **`inode_divergence`**: `divergence = inode_pct - disk_util_pct` — fires on the first day `divergence >= min_gap_pct` after the immediately preceding calendar day existed and was strictly below `min_gap_pct`.

## Edge-Case & Design Decisions
- **Out-of-order & multi-host data:** Rows are grouped by `host` and sorted ascending by `date`; each rule keeps state in local variables so hosts and rules never interfere.
- **Missing calendar dates:** A date gap resets a `daily_growth_gb` streak to `0`. `inode_divergence` requires yesterday's record (`day - 1`) to exist and be strictly below `min_gap_pct`. `days_to_full` uses the last `N` transitions (`N + 1` records), dividing total GB change by calendar days spanned so gaps do not inflate daily growth. `utilization_pct` state is unaffected by date gaps.
- **Strict validation:** Rejects missing/duplicate headers, invalid `YYYY-MM-DD` dates, scientific notation (`1e3`), `NaN`/`Inf`, `total_gb <= 0`, `used_gb > total_gb`, duplicate `(host, date)` rows, boolean values passed as numbers, and duplicate rule IDs.

## AI Assistance Used (Prompts in Brief)
1. **Requirement & Edge-Case Analysis:** Provided the assessment brief to analyze ambiguities around unsorted CSV rows, missing calendar dates, hysteresis re-arm boundaries, and state isolation.
2. **Implementation & Testing:** Prompted for a standard-library Python CLI (`alerts.py`) separating validation, rule logic, and output sorting, plus a `unittest` suite (`tests/test_alerts.py`) verified against hand-worked expected values.
3. **Audit & Verification:** Executed the test suite and sample datasets, audited boundary arithmetic, and refined the documentation.

## What the AI Assistant Got Wrong & What I Changed
- **Floating-Point Boundary Errors:** The initial draft used binary `float` math, causing three boundary bugs caught by hand-calculated tests: `57 / 100 * 100` evaluated to `56.99999999999999` (missing a `57%` threshold), a reset threshold of `60 - 3 = 57` re-armed prematurely, and `32.3 - 7.3` evaluated to `24.999999999999996` (missing a `25%` inode gap). **Fix:** Parsed CSV numbers as exact `fractions.Fraction` values and JSON numbers with `parse_float=Decimal`, verified by `test_float_trap_*` tests.
- **Invalid Test Fixture:** One initial test case used `120 GB` used on a `100 GB` disk, which failed our own input validator. **Fix:** Corrected the fixture to valid capacity bounds and expanded `tests/test_alerts.py` to 38 passing tests.
````[cite: 5, 7]
