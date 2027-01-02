# youtube-summaries

Detailed reports on two public YouTube channels, read by Gemini's free tier:

- **Amit Investing, market closing show only.** Emailed when the show is over.
- **SOIC (@SOICfinance and @SOICClips), every new long video and past live stream.** Shorts are never read.
- **Substack posts (`substack.py`).** Read from Gmail label "Substack" over IMAP, summarised by Gemini, saved to the data repo's `data/substack/`.

This repo holds code only. Reports, notes and progress are written to a private data repo (`DATA_DIR`, checked out by the workflow). Logs print counts and steps only.

Secrets (Actions secrets, read by name): `GEMINI_API_KEY`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `DATA_REPO_TOKEN` (fine-grained token, Contents read and write on the data repo only).

`python test_report.py` checks the show-picking rules without network or keys.
