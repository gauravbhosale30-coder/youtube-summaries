"""
Detailed reports on two YouTube channels, read by Gemini straight from YouTube (free tier) in 30-minute parts:
- Amit Investing: the market CLOSING show only. Emailed to your Gmail as soon as the show is over.
- SOIC: every new video.
Every report is also saved in $DATA_DIR/reports/ (DATA_DIR is a checkout of the private data repo; see the workflow).
Logs print counts and steps only: no titles, summaries or error text from the model.

GitHub starts timers hours late, so several early timers fire each evening (SLOT=first): each one stops at once if the
session is already reported or the show is still live, and reports it if it is over. The daily timer (SLOT=last) is
the final try: it sends what it has, or says plainly that there was no closing show.

Free-tier protection:
- Each Gemini model has its OWN daily limit, so parts are read with
  Flash-Lite models (500 requests/day each) and fall back to other models.
- Notes are saved after every part, so a later run resumes, never restarts.
- YouTube video hours used per day are tracked so the 8-hour free cap is
  never blown on retries.
"""
import datetime
import json
import os
import re
import subprocess
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import markdown
import requests

import due

USAGE_FILE = os.path.join(due.DATA, "usage.json")
API = "https://generativelanguage.googleapis.com/v1beta/interactions"

GEMINI_KEY = os.environ["GEMINI_API_KEY"]
GMAIL_USER = os.environ["GMAIL_ADDRESS"]
GMAIL_PASS = os.environ["GMAIL_APP_PASSWORD"].replace(" ", "")
SLOT = os.environ.get("SLOT") or "last"  # first: an early timer, leaves anything unfinished to the next one; last: final try
HEADERS = {"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"}

# Models that take notes on each part, in order of preference. Each has its
# own free daily quota, so if one runs out the next one takes over.
NOTE_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
               "gemini-3.8-flash", "gemini-3.6-flash"]
# Models that write the final report from the notes (text only, 1 request).
REPORT_MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash",
                 "gemini-3.6-flash", "gemini-3.5-flash-lite"]

CHUNK = 1800             # 30 minutes of audio per request (~58K tokens; limit 250K/min)
GAP = 25                 # seconds between requests
TRIES_PER_PART = 8 if SLOT == "last" else 4   # attempts per part; Google's YouTube reader fails ~half the time, randomly
YOUTUBE_DAILY = 8 * 3600 # free-tier YouTube video seconds per day


# ---------- 1. Decide which video to report on ----------
AMIT = "https://www.youtube.com/@amitinvesting"
SOIC = {"soic": "https://www.youtube.com/@SOICfinance",      # sent.json key -> channel
        "soic_clips": "https://www.youtube.com/@SOICClips"}  # its second channel, full-length company videos too
SENT_FILE = os.path.join(due.DATA, "sent.json")
LONG = 3600              # an untitled stream this long, after the open show, is taken as that day's closing show


def is_close(title):
    """Letters only, because he types titles by hand: "MARKET.CLOSE", "MARKE T CLOSE"."""
    t = re.sub(r"[^A-Z]", "", title.upper())
    return "MARKETCLOSE" in t or "TECHNICALTUESDAY" in t


def is_open(title):
    return "MARKETOPEN" in re.sub(r"[^A-Z]", "", title.upper())


def list_tab(channel, tab, n=10):
    """Newest-first uploads on a channel tab: (id, title, duration, live). Duration is None until YouTube has processed it."""
    result = subprocess.run(
        ["yt-dlp", "--flat-playlist", "--playlist-end", str(n),
         "--print", "%(id)s\t%(title)s\t%(live_status)s\t%(duration)s", f"{channel}/{tab}"],
        capture_output=True, text=True,
    )
    items = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or parts[2] == "is_upcoming":
            continue
        try:
            duration = int(float(parts[3]))
        except ValueError:
            duration = None
        items.append((parts[0], parts[1], duration, parts[2] == "is_live"))
    if not items:
        print(f"yt-dlp found nothing on {tab} tab (exit {result.returncode})")
    return items


def load_sent():
    sent = json.load(open(SENT_FILE)) if os.path.exists(SENT_FILE) else {"ids": []}
    for key, channel in SOIC.items():
        if key not in sent:
            # First run with this channel: report its newest video, treat the older ones as done.
            videos = list_tab(channel, "videos", 30)
            if videos:
                sent[key] = [v[0] for v in videos[1:]]
                save_sent(sent)
        if key + "_live" not in sent:
            # 25 Dec: past live streams too, which the Videos tab leaves out. First listing: the 3 newest are read.
            streams = list_tab(channel, "streams", 30)
            if streams:
                sent[key + "_live"] = [v[0] for v in streams[3:]]
                save_sent(sent)
    if os.path.isdir(due.REPORTS):  # a show with a saved report is never reported again, whatever sent.json says
        for name in sorted(os.listdir(due.REPORTS)):
            with open(os.path.join(due.REPORTS, name)) as f:
                vid = json.load(f)["url"].split("v=")[-1]
            if "-amit" in name and vid not in sent["ids"]:
                sent["ids"].append(vid)
    return sent


def save_sent(sent):
    sent["ids"] = sent["ids"][-300:]
    for key in list(SOIC) + [k + "_live" for k in SOIC]:
        if key in sent:
            sent[key] = sent[key][-300:]
    json.dump(sent, open(SENT_FILE, "w"))


def drop_todays_open(streams, now):
    """A run this late (7 AM-4 PM New York) still owes the previous session: look behind today's open show."""
    if now.weekday() < 5 and 7 <= now.hour < 16:
        for n, item in enumerate(streams):
            if is_close(item[1]):
                break
            if is_open(item[1]):
                return streams[n + 1:]
    return streams


def closing_show(streams, sent, titled_only=False):
    """The newest finished, unreported closing show, or None. Never the open show.
    A stream titled MARKET CLOSE / TECHNICAL TUESDAY wins; otherwise the longest one after the open show, if it ran an
    hour or more (on Fed days he runs one long stream through the close). titled_only skips that second choice."""
    since_open = []
    for item in streams:
        if is_open(item[1]):
            break
        since_open.append(item)
    if any(item[0] in sent for item in since_open):
        return None  # this session's show is already reported; what is left is a side stream
    done = [i for i in since_open if not i[3] and i[2]]
    for item in done:
        if is_close(item[1]):
            return item
    long = [] if titled_only else [i for i in done if i[2] >= LONG]
    return max(long, key=lambda i: i[2]) if long else None


# ---------- 2. Free-tier bookkeeping ----------
def quota_day():
    """Google resets free quotas at midnight Pacific time (1:30 PM IST)."""
    pacific = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=8)
    return pacific.strftime("%Y-%m-%d")


def load_usage():
    u = json.load(open(USAGE_FILE)) if os.path.exists(USAGE_FILE) else {}
    if u.get("day") != quota_day():
        u = {"day": quota_day(), "video_seconds": 0, "exhausted": []}
    return u


def save_usage(u):
    json.dump(u, open(USAGE_FILE, "w"))


# ---------- 3. Gemini ----------
PROMPT = """This is a video from Amit Kukreja's YouTube channel (Amit Investing):
his US market close live stream, titled "{title}". Summarise it for a busy reader in India who wants
to understand the US market without watching it.

Write in plain, simple English. Use only what is said in the video. Do not
invent numbers. Mark anything you are unsure of with (?).

Use exactly these sections in Markdown:

## The day in 5 lines
What the market did and the single biggest reason why.

## Index and macro moves
S&P 500, Nasdaq, Dow, Russell, yields, dollar, oil, gold, Bitcoin, Fed or
economic data — only what he mentions, with numbers he gave.

## Companies discussed
A table: | Company (ticker) | What happened | Amit's take |
Cover every company he spent real time on, biggest first.

## Big themes and stories
The 3-6 main narratives of the day, a short paragraph each.

## Coming up
Earnings, data releases or events he flagged for the next days.

## Worth noting
Any strong opinions, predictions or changes in his view. Keep it factual.
"""

SOIC_PROMPT = """This is a video from SOIC (SOIC Finance), a YouTube channel on Indian
small and mid-cap companies, titled "{title}". Write a detailed brief for an investor
who will not watch it.

Write in plain, simple English and explain any technical term in brackets. Use only
what is said in the video. Do not invent numbers. Mark anything you are unsure of
with (?). Report the channel's views as its views; do not tell the reader to buy or sell.

Use exactly these sections in Markdown:

## The video in 5 lines
The main argument and why it matters now.

## How the industry works
The value chain, who earns the money, demand drivers, size and growth, with the numbers given.

## Companies discussed
A table: | Company | What it does here | Numbers given | SOIC's view |
Cover every company named, the most discussed first.

## Main arguments
The 3-6 main points, a short paragraph each, with the evidence offered.

## Risks and what could go wrong
Every risk, weak point or doubt raised.

## What to track
Orders, dates, policy decisions or numbers to watch next.
"""

CHUNK_PROMPT = """This is one part (from {start} to {end} minutes) of a video from
{channel}. Write detailed notes on this part only:
every market move and number mentioned, every company or ticker talked
about and what is said about it, the opinions and reasons given, and any upcoming events.
Use only what is said. Plain bullet points. If this part is just chat,
ads or Q&A with nothing market-related, say so in one line."""


class PastEnd(Exception):
    """Part start is beyond the end of the video."""


class QuotaHit(Exception):
    """Free limits reached for today: stop, keep notes, resume after reset."""


def collect_text(data):
    if isinstance(data.get("output_text"), str) and data["output_text"].strip():
        return data["output_text"]
    texts = []
    for step in data.get("steps", []) or data.get("outputs", []):
        if step.get("type") in ("model_output", "text", None):
            content = step.get("content", step)
            if isinstance(content, list):
                texts += [c.get("text", "") for c in content if c.get("type") == "text"]
            elif isinstance(content, dict) and content.get("text"):
                texts.append(content["text"])
    return "".join(texts)


def run_interaction(model, input_value):
    body = {"model": model, "background": True, "input": input_value}
    r = requests.post(API, headers=HEADERS, json=body, timeout=120)
    if r.status_code == 400 and "offset" in r.text.lower():
        raise PastEnd(r.text[:300])
    if r.status_code != 200:
        raise RuntimeError(f"{model} HTTP {r.status_code}: {r.text[:500]}")
    data = r.json()
    started = time.time()
    while data.get("status") in ("in_progress", "queued", "pending") and time.time() - started < 1500:
        time.sleep(10)
        g = requests.get(f"{API}/{data['id']}", headers=HEADERS, timeout=60)
        if g.status_code != 200:
            raise RuntimeError(f"{model} poll HTTP {g.status_code}: {g.text[:500]}")
        data = g.json()
    if data.get("status") not in (None, "completed"):
        errs = data.get("errors") or data.get("error") or data.get("status")
        raise RuntimeError(f"{model} {data.get('status')}: {json.dumps(errs)[:500]}")
    text = collect_text(data)
    if not text.strip():
        raise RuntimeError(f"{model} returned no text")
    return text


def is_quota(err):
    s = str(err)
    return "RESOURCE_EXHAUSTED" in s or "429" in s or "quota" in s.lower()


def read_part(url, start, end, usage, channel):
    """Read one 30-minute part, rotating models on failure. Only successful
    reads count toward the 8-hour YouTube allowance; if Google itself says
    the limit is reached on every try, stop for the day."""
    errors = []
    for attempt in range(TRIES_PER_PART):
        if usage["video_seconds"] + (end - start) > YOUTUBE_DAILY:
            raise QuotaHit("Today's 8 hours of free YouTube reading are used up")
        model = NOTE_MODELS[0]
        try:
            text = run_interaction(model, [
                {"type": "video", "uri": url, "processing": {
                    "type": "static", "start_offset": f"{start}s",
                    "end_offset": f"{end}s", "content_layers": ["audio"]}},
                {"type": "text", "text": CHUNK_PROMPT.format(channel=channel, start=start // 60, end=end // 60)},
            ])
            usage["video_seconds"] += end - start
            save_usage(usage)
            return text
        except PastEnd:
            raise
        except Exception as e:
            print(f"Part {start // 60}-{end // 60} min, {model}, failed: {type(e).__name__}")
            errors.append(str(e))
            NOTE_MODELS.append(NOTE_MODELS.pop(0))
            time.sleep(65 if is_quota(e) else 40)
    if all(is_quota(e) for e in errors):
        raise QuotaHit("Google says today's free limit is reached")
    raise RuntimeError(f"{start // 60}-{end // 60} min: " + " | ".join(e[:150] for e in errors[-2:]))


def notes_path(vid):
    return os.path.join(due.DATA, f"notes_{vid}.json")


def read_stream(vid, duration, usage, channel):
    """Read every part not already saved. Returns (notes dict, failed list)."""
    url = f"https://www.youtube.com/watch?v={vid}"
    path = notes_path(vid)
    saved = json.load(open(path)) if os.path.exists(path) else {}
    total = duration or 6 * 3600
    failed = []
    for sweep in range(2):  # second sweep retries parts that failed in the first
        for start in range(0, total, CHUNK):
            end = min(start + CHUNK, total)
            if str(start) in saved or (sweep == 1 and str(start) not in failed):
                continue
            try:
                text = read_part(url, start, end, usage, channel)
            except PastEnd:
                total = start
                break
            except QuotaHit:
                raise
            except Exception as e:
                print("part failed:", type(e).__name__)
                if str(start) not in failed:
                    failed.append(str(start))
                if SLOT == "first":  # probably not readable yet: keep the notes, the next timer goes on from here
                    return saved, [int(f) for f in failed]
                continue
            saved[str(start)] = f"### {start // 60}-{end // 60} min\n" + text
            json.dump(saved, open(path, "w"))
            if str(start) in failed:
                failed.remove(str(start))
            print(f"Read {start // 60}-{end // 60} min")
            time.sleep(GAP)
        if not failed:
            break
        time.sleep(120)
    return saved, [int(f) for f in failed]


def write_report(saved, missing, ask, title):
    notes = "\n\n".join(saved[k] for k in sorted(saved, key=int))
    prompt = (ask.format(title=title) + "\n\nBelow are notes taken from each half hour of the video, "
              "in order. Combine them into one report.\n\n" + notes)
    errors = []
    for model in REPORT_MODELS:
        try:
            report = run_interaction(model, prompt)
            break
        except Exception as e:
            print(f"Report with {model} failed: {type(e).__name__}")
            errors.append(str(e))
            time.sleep(GAP)
    else:
        raise RuntimeError("Could not write the final report: " + " | ".join(e[:150] for e in errors))
    if missing:
        parts = ", ".join(f"{m // 60}-{m // 60 + CHUNK // 60} min" for m in missing)
        report += f"\n\n---\n_These parts of the video could not be read: {parts}_"
    return report


# ---------- 4. Email ----------
def send_email(subject, md_body):
    import smtplib
    html = markdown.markdown(md_body, extensions=["tables"])
    html = f"""<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;max-width:760px">
<style>table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:6px;vertical-align:top}}</style>
{html}</div>"""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = GMAIL_USER
    msg.attach(MIMEText(md_body, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(GMAIL_USER, GMAIL_PASS)
        s.send_message(msg)


def save_report(name, record):
    """reports/<US session or upload-seen date>-<amit|soic-id>.json, read by the dashboard's Daily Brief."""
    os.makedirs(due.REPORTS, exist_ok=True)
    record["made_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(os.path.join(due.REPORTS, name + ".json"), "w") as f:
        json.dump(record, f, ensure_ascii=False, indent=1)


def report_on(item, ask, channel, usage):
    """The finished report, or None when it should be left to a later run. Raises if the last run gets nothing."""
    vid, title, duration, _ = item
    print(f"Reporting on one video, {duration}s")
    try:
        saved, missing = read_stream(vid, duration, usage, channel)
    except QuotaHit as e:
        print("Free limit reached")
        saved = json.load(open(notes_path(vid))) if os.path.exists(notes_path(vid)) else {}
        missing = [s for s in range(0, duration or 0, CHUNK) if str(s) not in saved]
    if SLOT == "first" and (missing or not saved):
        print(f"Not complete yet; notes are kept for the next run. Parts missing: {len(missing)}")
        return None
    if not saved:
        raise RuntimeError("Gemini could not read any part of the video.")
    return write_report(saved, missing, ask, title)


def finish(vid):
    if os.path.exists(notes_path(vid)):
        os.remove(notes_path(vid))


WAIT_FOR_SHOW = 45 * 60   # the last run waits this long for a show that is still live or being processed
CHECK_EVERY = 10 * 60


def amit(sent, usage):
    now = datetime.datetime.now(datetime.timezone.utc)
    day = due.session(now)
    if due.reported(day):
        print(f"Amit: {day} is already reported")
        return
    waited = 0
    while True:
        streams = drop_todays_open(list_tab(AMIT, "streams"), now.astimezone(due.NY))
        # Before 7 PM New York only a show titled as the close counts: a long stream may still be followed by it.
        early = SLOT == "first" and 9 <= now.astimezone(due.NY).hour < 19
        pending = any(i[3] or not i[2] for i in streams[:3])
        pick = None if pending and SLOT == "first" else closing_show(streams, sent["ids"], titled_only=early)
        if pick:
            break
        if SLOT == "first":
            print("Amit: closing show not over yet" if pending else "Amit: no finished closing show yet")
            return
        if not pending or waited >= WAIT_FOR_SHOW:
            if not streams:  # not saved as "none": the next timer looks again
                send_email("US market report: Amit's channel could not be read",
                           f"YouTube did not list his streams, so the {day:%d %b} closing show is still missing.\n\n{AMIT}/streams")
                return
            if pending:  # not saved either: a later run reports it
                send_email(f"US market report: the {day:%d %b} closing show is not ready yet",
                           f"It is still live or being processed by YouTube.\n\n{AMIT}/streams")
                return
            why = "Amit did not post a market closing show for this session."
            send_email(f"US market report: no closing show for {day:%d %b}", why + f"\n\n{AMIT}/streams")
            save_report(f"{day}-amit-none", {"src": "@AmitInvesting", "kind": "none", "session": str(day),
                                             "title": f"No closing show for {day:%d %b}", "url": f"{AMIT}/streams", "md": why})
            return
        print(f"Closing show still live or being processed; checking again in {CHECK_EVERY // 60} min")
        time.sleep(CHECK_EVERY)
        waited += CHECK_EVERY

    vid, title = pick[:2]
    link = f"https://www.youtube.com/watch?v={vid}"
    try:
        summary = report_on(pick, PROMPT, "Amit Kukreja's US stock market YouTube channel", usage)
    except Exception as e:
        print("Amit report failed:", type(e).__name__)
        if SLOT == "last":
            send_email(f"US market report failed: {title}", f"{e}\n\n{link}")
        return
    if not summary:
        return
    send_email(f"US Market Close: {title}", f"**{title}**  \n{link}\n\n{summary}")
    save_report(f"{day}-amit", {"src": "@AmitInvesting", "kind": "close", "session": str(day), "title": title,
                                "url": link, "seconds": pick[2], "md": summary})
    sent["ids"].append(vid)
    save_sent(sent)
    finish(vid)
    print("Amit: sent and saved")


SOIC_PER_RUN = 2
SOIC_TRIES = 3


def soic(sent, usage):
    done = " ".join(os.listdir(due.REPORTS)) if os.path.isdir(due.REPORTS) else ""
    new = []
    for key, channel in SOIC.items():
        for tab, k in (("videos", key), ("streams", key + "_live")):  # Shorts are on their own tab and never read
            if k in sent:  # missing only if the tab has never been listed, so old and new can't be told apart yet
                new += [(k, v) for v in list_tab(channel, tab)
                        if v[0] not in sent[k] and v[0] not in done and v[2] and not v[3]]
    tries = sent.setdefault("soic_tries", {})
    for key, item in new[:SOIC_PER_RUN]:
        vid, title = item[:2]
        try:
            summary = report_on(item, SOIC_PROMPT, "SOIC, a YouTube channel on Indian small and mid-cap companies", usage)
        except Exception as e:
            print("SOIC report failed:", type(e).__name__)
            summary = None
        if summary:
            save_report(f"{datetime.date.today()}-soic-{vid}", {
                "src": "@" + SOIC[key.replace("_live", "")].split("@")[1], "kind": "video", "title": title,
                "url": f"https://www.youtube.com/watch?v={vid}", "seconds": item[2], "md": summary})
            print("SOIC: saved one report")
        elif SLOT == "last":
            tries[vid] = tries.get(vid, 0) + 1
        if summary or tries.get(vid, 0) >= SOIC_TRIES:  # members-only or unreadable videos are dropped after three days
            tries.pop(vid, None)
            sent[key].append(vid)
            finish(vid)
        save_sent(sent)


def main():
    sent = load_sent()
    usage = load_usage()
    try:
        amit(sent, usage)
    finally:
        soic(sent, usage)


if __name__ == "__main__":
    main()
