#!/usr/bin/env python3
"""Server Disk Capacity Monitor: python alerts.py disk_usage.csv rules.json"""
import csv
import json
import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import NamedTuple

COLUMNS = ["date", "host", "used_gb", "total_gb", "inode_pct"]
ONE_DAY = timedelta(days=1)


class InputError(Exception):
    """A problem in an input file, with a message meant for the user."""


class Snapshot(NamedTuple):
    day: date
    used: Fraction
    total: Fraction
    inode: Fraction


# ---------- input: disk usage CSV ----------

def parse_number(text, name, where):
    """Exact value of a plain decimal such as 740 or 62.5 (no nan, inf or 1e3).

    Floats are not used: 57 / 100 * 100 gives 56.99999999999999, which would
    miss an alert at a threshold of exactly 57.
    """
    if not re.fullmatch(r"-?\d+(\.\d+)?", text, re.ASCII):
        raise InputError(f"{where}: {name} is not a number: {text!r}")
    return Fraction(text)


def parse_row(row, where):
    # Strict YYYY-MM-DD; fromisoformat alone accepts other layouts on new Pythons.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"], re.ASCII):
        raise InputError(f"{where}: date must be YYYY-MM-DD, got {row['date']!r}")
    try:
        day = date.fromisoformat(row["date"])
    except ValueError:
        raise InputError(f"{where}: no such date: {row['date']!r}")
    if not row["host"]:
        raise InputError(f"{where}: host is empty")
    used, total, inode = (parse_number(row[c], c, where) for c in COLUMNS[2:])
    if total <= 0:
        raise InputError(f"{where}: total_gb must be greater than 0")
    if not 0 <= used <= total:
        raise InputError(f"{where}: used_gb must be between 0 and total_gb")
    if not 0 <= inode <= 100:
        raise InputError(f"{where}: inode_pct must be between 0 and 100")
    return row["host"], Snapshot(day, used, total, inode)


def load_usage(path):
    """Return {host: [Snapshot, ...]} with each list sorted by date."""
    history = {}
    # utf-8-sig also accepts the byte-order mark that Excel adds.
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        header = [name.strip() for name in next(reader, [])]
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise InputError(f"{path}: missing column(s): {', '.join(missing)}")
        if len(set(header)) != len(header):
            raise InputError(f"{path}: duplicate column name in header")
        for values in reader:
            if not any(v.strip() for v in values):
                continue  # blank line
            where = f"{path} line {reader.line_num}"
            if len(values) != len(header):
                raise InputError(f"{where}: expected {len(header)} fields, got {len(values)}")
            row = {name: value.strip() for name, value in zip(header, values)}
            host, snap = parse_row(row, where)
            days = history.setdefault(host, {})
            if snap.day in days:
                raise InputError(f"{where}: duplicate record for {host} on {snap.day}")
            days[snap.day] = snap
    if not history:
        raise InputError(f"{path}: no data rows")
    return {host: [days[d] for d in sorted(days)] for host, days in history.items()}


# ---------- input: rules JSON ----------

# parameter name -> (must be a whole number, lowest allowed, highest allowed)
PARAMS = {
    "utilization_pct": {"threshold_pct": (False, 0, 100), "hysteresis_pct": (False, 0, 100)},
    "daily_growth_gb": {"min_delta_gb": (False, 0, None), "streak_days": (True, 1, None)},
    "days_to_full": {"lookback_days": (True, 1, None), "max_days_left": (False, 0, None)},
    "inode_divergence": {"min_gap_pct": (False, 0, 100)},
}


def validate_rule(rule, where):
    if not isinstance(rule, dict):
        raise InputError(f"{where}: must be a JSON object")
    rule = dict(rule)
    for key in ("id", "host", "type"):
        if key not in rule:
            raise InputError(f"{where}: missing '{key}'")
    if type(rule["id"]) is int:
        rule["id"] = str(rule["id"])
    for key in ("id", "host", "type"):
        if not isinstance(rule[key], str) or not rule[key].strip():
            raise InputError(f"{where}: '{key}' must be a non-empty string")
        rule[key] = rule[key].strip()
    if rule["type"] not in PARAMS:
        raise InputError(f"{where}: unknown rule type {rule['type']!r}")
    for name, (whole, low, high) in PARAMS[rule["type"]].items():
        if name not in rule:
            raise InputError(f"{where}: missing '{name}'")
        value = rule[name]
        # type() rather than isinstance(): true/false must not count as 1/0.
        if type(value) not in ((int,) if whole else (int, Decimal)):
            raise InputError(f"{where}: '{name}' must be a {'whole ' if whole else ''}number")
        if value < low or (high is not None and value > high):
            limit = f"at least {low}" if high is None else f"between {low} and {high}"
            raise InputError(f"{where}: '{name}' must be {limit}")
    return rule


def load_rules(path):
    def reject(constant):
        raise InputError(f"{path}: {constant} is not allowed")

    with open(path, encoding="utf-8-sig") as handle:
        try:
            data = json.load(handle, parse_float=Decimal, parse_constant=reject)
        except json.JSONDecodeError as error:
            raise InputError(f"{path}: invalid JSON: {error}")
    if not isinstance(data, list):
        raise InputError(f"{path}: top level must be an array of rules")
    rules = [validate_rule(r, f"{path} rule #{i}") for i, r in enumerate(data, 1)]
    ids = [r["id"] for r in rules]
    if len(set(ids)) != len(ids):
        raise InputError(f"{path}: rule ids must be unique")
    return rules


# ---------- the four rules ----------
# Each takes one host's date-sorted snapshots and returns the dates that fire.
# All alert state is in local variables, so rules cannot affect one another.

def utilization(snap):
    return snap.used / snap.total * 100


def check_utilization(snaps, rule):
    threshold = Fraction(rule["threshold_pct"])
    reset_below = threshold - Fraction(rule["hysteresis_pct"])
    fired, armed = [], True
    for snap in snaps:
        pct = utilization(snap)
        if armed and pct >= threshold:
            fired.append(snap.day)
            armed = False
        elif not armed and pct < reset_below:
            armed = True
    return fired


def check_daily_growth(snaps, rule):
    minimum = Fraction(rule["min_delta_gb"])
    fired, streak, previous = [], 0, None
    for snap in snaps:
        # Growth is only "daily" between adjacent calendar days; a gap resets.
        adjacent = previous is not None and snap.day - previous.day == ONE_DAY
        if adjacent and snap.used - previous.used >= minimum:
            streak += 1
        else:
            streak = 0
        if streak == rule["streak_days"]:  # only the day it becomes active
            fired.append(snap.day)
        previous = snap
    return fired


def check_days_to_full(snaps, rule):
    lookback = rule["lookback_days"]
    max_days = Fraction(rule["max_days_left"])
    fired, was_true = [], False
    for i, snap in enumerate(snaps):
        is_true = False
        if i >= lookback:  # N transitions need N + 1 records
            start = snaps[i - lookback]
            # Per calendar day, so a gap does not inflate the growth rate.
            growth = (snap.used - start.used) / (snap.day - start.day).days
            if growth > 0:
                is_true = (snap.total - snap.used) / growth <= max_days
        if is_true and not was_true:
            fired.append(snap.day)
        was_true = is_true
    return fired


def check_inode_divergence(snaps, rule):
    min_gap = Fraction(rule["min_gap_pct"])
    fired, previous = [], None  # previous = (day, was at or above the gap)
    for snap in snaps:
        above = snap.inode - utilization(snap) >= min_gap
        # The brief requires the previous day to exist and be below.
        if above and previous == (snap.day - ONE_DAY, False):
            fired.append(snap.day)
        previous = (snap.day, above)
    return fired


CHECKS = {
    "utilization_pct": (check_utilization, "utilization_pct >= {threshold_pct}%"),
    "daily_growth_gb": (check_daily_growth, "daily_growth_gb >= {min_delta_gb}GB ({streak_days}d)"),
    "days_to_full": (check_days_to_full, "days_to_full <= {max_days_left}d ({lookback_days}d)"),
    "inode_divergence": (check_inode_divergence, "inode_divergence >= {min_gap_pct}%"),
}


# ---------- evaluation and output ----------

def id_key(rule_id):
    """Numeric ids sort as numbers (2 before 10), then other ids as text."""
    return (0, int(rule_id), rule_id) if rule_id.isdecimal() else (1, 0, rule_id)


def evaluate(history, rules):
    """Return output lines ordered by date, then rule id."""
    alerts = []
    for rule in rules:
        check, template = CHECKS[rule["type"]]
        for day in check(history.get(rule["host"], []), rule):
            line = f"{day}      {rule['id']:<3} {rule['host']:<16} {template.format(**rule)}"
            alerts.append((day, id_key(rule["id"]), line))
    return [line for _, _, line in sorted(alerts)]


def main(argv):
    if len(argv) != 2:
        print("usage: python alerts.py disk_usage.csv rules.json", file=sys.stderr)
        return 2
    try:
        history = load_usage(argv[0])
        rules = load_rules(argv[1])
    except (InputError, OSError, UnicodeDecodeError, csv.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for rule in rules:
        if rule["host"] not in history:  # stderr, so stdout stays alerts only
            print(f"warning: rule {rule['id']}: no data for host {rule['host']!r}", file=sys.stderr)
    for line in evaluate(history, rules):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
