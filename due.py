"""Which US session is this run about, and is its report still missing? Standard library only, so the early timers
can stop within seconds, before anything is installed. Prints "due" or "skip: <why>"."""
import datetime as dt
import glob
import os
import sys
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
DATA = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))  # the workflow points this at the private data repo
REPORTS = os.path.join(DATA, "reports")


def session(now):
    """Date of the last weekday whose 4 PM New York close has passed."""
    ny = now.astimezone(NY)
    day = ny.date() if ny.hour >= 16 else ny.date() - dt.timedelta(days=1)
    while day.weekday() > 4:
        day -= dt.timedelta(days=1)
    return day


def reported(day):
    """True once the session has a report, or a note that there was no closing show."""
    return bool(glob.glob(os.path.join(REPORTS, f"{day}-amit*.json")))


def verdict(now, slot):
    day = session(now)
    if slot == "first" and reported(day):
        return f"skip: {day} is already reported"
    return "due"


if __name__ == "__main__":
    print(verdict(dt.datetime.now(dt.timezone.utc), sys.argv[1] if len(sys.argv) > 1 else "last"))
