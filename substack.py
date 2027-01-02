"""
Substack reader: every Substack post that reached Gmail (label "Substack") since the last saved day, summarised by
Gemini's free tier. Read over IMAP with the same app password the YouTube reports are emailed with.
Summaries go to $DATA_DIR (a checkout of the private data repo's data/substack), never to this repo:
  <IST date>.json  one JSON array per day, appended to, never overwritten
  seen.txt         Gmail message ids (hex) already read
Logs print counts only: no senders, subjects or summaries.
"""
import datetime as dt
import email
import html
import imaplib
import json
import os
import re
import time
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime, parseaddr

import report  # run_interaction, NOTE_MODELS, GAP, GMAIL_USER, GMAIL_PASS

DATA = os.environ.get("DATA_DIR", "store/data/substack")
SEEN = os.path.join(DATA, "seen.txt")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SKIP_FROM = ("no-reply@substack.com", "macrostomarkets@substack.com")  # Substack notices; his own newsletter
NOTICE = re.compile(r"^welcome to|confirm your|subscription plan|you're unsubscribed|shareable assets|your receipt", re.I)
GAP = 6  # seconds between Gemini calls, well inside the free per-minute limit

PROMPT = """Below is an email from a Substack newsletter. If it is not an article (a welcome, subscription or payment
notice, a promotion with no article, or a digest of other posts), answer only {{"post": false}}.
Otherwise answer only JSON: {{"post": true, "summary": "2-3 plain sentences on what the post argues, with its key
numbers", "why": "one line on why it matters for markets", "preview_only": true if this is a paid post that shows
only part of the article, else false}}. Use only what the email says. Do not invent numbers.

Subject: {subject}

{body}"""


def text(h):
    return str(make_header(decode_header(h or "")))


def body_of(msg):
    plain, rich = "", ""
    for part in msg.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html") or part.get_filename():
            continue
        s = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        if kind == "text/plain":
            plain += s
        else:
            rich += html.unescape(re.sub(r"(?s)<(style|script).*?</\1>|<[^>]+>", " ", s))
    return re.sub(r"\s+", " ", plain if len(plain) > 500 else rich or plain)[:40000]


def summarise(subject, body):
    for model in report.NOTE_MODELS:
        try:
            out = report.run_interaction(model, PROMPT.format(subject=subject, body=body))
            return json.loads(re.search(r"\{.*\}", out, re.S).group())
        except Exception as e:
            print(f"Summary with {model} failed: {type(e).__name__}")
            time.sleep(GAP)
    return None


def main():
    os.makedirs(DATA, exist_ok=True)
    seen = set(open(SEEN).read().split()) if os.path.exists(SEEN) else set()
    days = sorted(f[:10] for f in os.listdir(DATA) if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", f))
    since = dt.date.fromisoformat(days[-1]) - dt.timedelta(days=2) if days else dt.date.today() - dt.timedelta(days=2)
    since = max(since, dt.date.today() - dt.timedelta(days=14))  # never reach back more than two weeks
    query = f"(label:Substack OR from:substack.com) after:{since:%Y/%m/%d} " + " ".join(f"-from:{a}" for a in SKIP_FROM)

    imap = imaplib.IMAP4_SSL("imap.gmail.com")
    imap.login(report.GMAIL_USER, report.GMAIL_PASS)
    allmail = next(re.search(r'"([^"]+)"$', b.decode()).group(1) for b in imap.list()[1] if b"\\All" in b)
    imap.select(f'"{allmail}"', readonly=True)  # read only: nothing is marked read, moved or labelled
    uids = imap.uid("SEARCH", "X-GM-RAW", f'"{query}"')[1][0].split()
    print(f"{len(uids)} emails since {since}")

    today = dt.datetime.now(IST).strftime("%Y-%m-%d")
    path = os.path.join(DATA, today + ".json")
    saved = json.load(open(path)) if os.path.exists(path) else []
    new_ids, added, skipped, failed = [], 0, 0, 0
    for uid in uids:
        meta = imap.uid("FETCH", uid, "(X-GM-MSGID X-GM-THRID)")[1][0].decode()
        msgid = format(int(re.search(r"X-GM-MSGID (\d+)", meta).group(1)), "x")
        thrid = re.search(r"X-GM-THRID (\d+)", meta).group(1)
        if msgid in seen:
            continue
        msg = email.message_from_bytes(imap.uid("FETCH", uid, "(BODY.PEEK[])")[1][0][1])
        subject = text(msg["Subject"])
        if NOTICE.search(subject):
            new_ids.append(msgid); skipped += 1
            continue
        s = summarise(subject, body_of(msg))
        if s is None:
            failed += 1  # left unseen, so the next run tries again
            continue
        new_ids.append(msgid)
        if not s.get("post"):
            skipped += 1
            continue
        saved.append({"pub": text(parseaddr(msg["From"])[0]) or parseaddr(msg["From"])[1],
                      "title": subject,
                      "date": parsedate_to_datetime(msg["Date"]).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "gmail": f"https://mail.google.com/mail/?authuser={report.GMAIL_USER}#all/thread-f:{thrid}",
                      "summary": s.get("summary", ""), "why": s.get("why", ""),
                      "preview_only": bool(s.get("preview_only")),
                      "saved_at": dt.datetime.now(dt.timezone.utc).isoformat()})
        added += 1
        time.sleep(GAP)
    imap.logout()

    if added:
        json.dump(saved, open(path, "w"), ensure_ascii=False, indent=1)
    if new_ids:
        lead = "\n" if os.path.exists(SEEN) and not open(SEEN).read().endswith("\n") else ""
        with open(SEEN, "a") as f:
            f.write(lead + "".join(i + "\n" for i in new_ids))
    print(f"{added} posts saved, {skipped} notices skipped, {failed} failed (retried next run)")
    if failed and not added:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
