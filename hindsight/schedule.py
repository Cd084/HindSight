"""When runs happen: a time of day plus the days of the week."""

from __future__ import annotations

import datetime as dt

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ALIASES = {"": DAYS, "daily": DAYS, "everyday": DAYS, "weekdays": DAYS[:5], "weekends": DAYS[5:]}


def parse_days(text: str) -> list[int]:
    """'daily', 'weekdays', 'weekends', 'sun', 'mon,thu' or 'saturday, sunday' -> [0..6]."""
    text = (text or "").strip().lower()
    if text in ALIASES:
        return [DAYS.index(d) for d in ALIASES[text]]
    out = set()
    for part in text.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()[:3]
        if not part:
            continue
        if part not in DAYS:
            raise ValueError(f"Unknown day '{part}' (use mon,tue,... or daily/weekdays/weekends)")
        out.add(DAYS.index(part))
    if not out:
        raise ValueError("Pick at least one day")
    return sorted(out)


def parse_time(text: str) -> tuple[int, int] | None:
    """'03:00' -> (3, 0); '' -> None (manual runs only)."""
    text = (text or "").strip()
    if not text:
        return None
    hh, mm = text.split(":")
    h, m = int(hh), int(mm)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("Time must be HH:MM, 00:00 to 23:59")
    return h, m


def next_run(now: dt.datetime, run_at: str, days: str) -> dt.datetime | None:
    t = parse_time(run_at)
    if t is None:
        return None
    wanted = set(parse_days(days))
    for add in range(8):
        cand = (now + dt.timedelta(days=add)).replace(hour=t[0], minute=t[1], second=0, microsecond=0)
        if cand > now and cand.weekday() in wanted:
            return cand
    return None


def describe(run_at: str, days: str) -> str:
    """Words for users, e.g. 'every night', 'every Sunday', 'every Monday and Thursday'."""
    if parse_time(run_at) is None:
        return "from time to time"
    d = parse_days(days)
    if len(d) == 7:
        return "every night"
    if d == [0, 1, 2, 3, 4]:
        return "every weekday"
    if d == [5, 6]:
        return "every weekend"
    names = [NAMES[i] for i in d]
    return "every " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])
