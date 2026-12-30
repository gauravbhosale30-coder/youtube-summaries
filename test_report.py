"""python test_report.py: no network, no keys."""
import datetime as dt
import os

for k in ("GEMINI_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"):
    os.environ.setdefault(k, "x")
import due
import report

T = lambda s: dt.datetime.fromisoformat(s + "+00:00")
D = lambda s: str(due.session(T(s)))
assert D("2026-12-22T21:05") == "2026-12-22"   # 4:05 PM New York
assert D("2026-12-22T20:55") == "2026-12-21"   # before the close
assert D("2026-12-23T07:53") == "2026-12-22"   # the late daily run
assert D("2026-12-27T07:00") == "2026-12-25"   # weekend: Friday
assert D("2026-12-28T15:00") == "2026-12-25"   # Monday before the close
assert D("2026-07-01T20:05") == "2026-07-01"   # summer time

op = ("o", "JOBS DATA | MARKET OPEN", 11000, False)
cl = ("c", "SPACEX LAUNCH | MARKET.CLOSE", 4500, False)
tt = ("t", "ORACLE EARNINGS, TECHNICAL TUESDAY", 11000, False)
fed = ("f", "FED LIVE FOMC MEETING", 16000, False)
short = ("s", "QUICK UPDATE", 600, False)
f = report.closing_show
assert report.is_close("MARKETS TRY TO REBOUND | MARKE T CLOSE") and not report.is_close("X | MARKET OPEN")
assert f([cl, op], []) == cl and f([tt, op], []) == tt
assert f([cl, op], ["c"]) is None                 # never falls back to the open show
assert f([op, cl], []) is None                    # today's open show is newer: yesterday's close is over
assert f([fed, op], []) == fed and f([fed, op], [], titled_only=True) is None
assert f([fed, cl, op], []) == cl
assert f([short, op], []) is None
assert f([short, cl, op], ["c"]) is None          # a side stream is not a second closing show
assert f([("c", "X | MARKET CLOSE", None, True), op], []) is None   # live

ny = lambda s: T(s).astimezone(due.NY)
new = ("n", "NEW DAY | MARKET OPEN", 9000, True)
assert report.drop_todays_open([new, cl, op], ny("2026-12-23T16:00")) == [cl, op]
assert report.drop_todays_open([cl, op], ny("2026-12-23T16:00")) == [cl, op]
assert report.drop_todays_open([op, cl], ny("2026-12-23T07:00")) == [op, cl]
print("ok")
