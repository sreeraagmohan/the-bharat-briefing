"""
Darpan: nightly pipeline behind The Bharat Briefing.

  fetch -> deduplicate -> rank against docs/placement-rules.md -> draft -> email

Modes:
  python app.py                     nightly run, drafts and emails
  python app.py --dry-run           hits every source, prints counts and
                                    sample headlines, sends nothing
  python app.py --backfill 2026-07-28
                                    runs the full pipeline for a past day and
                                    prints the ranked list, sends nothing
  python app.py --no-draft          rank only, skip the drafting model
  python app.py --preview           print the email instead of sending it
  python app.py --to me@example.com send to one address only
  python app.py --weekend           Friday through Sunday evening window
                                    for the Monday issue

The failure mode this is designed against is a job that runs, sends an email,
and quietly omits half the news. Every source reports its item count, and a
source returning zero items is a loud failure in both the log and the email.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication

from dotenv import load_dotenv
from openai import OpenAI

from archive import ARCHIVE_STATUS, load_prior_coverage
from dedupe import deduplicate, filter_out_of_scope
from drafting import generate_draft, select_for_drafting
from fetchers import fetch_all
from ranker import (
    PLACEMENT_LABELS,
    PLACEMENT_ORDER,
    group_by_placement,
    rank,
    render_scorecard,
)
from rubric import (
    AUTHORITY_WEIGHT,
    CORROBORATION_WEIGHT,
    MAX_STORIES_SCORED,
    RECENCY_WEIGHT,
    RESERVED_PRIMARY_SLOTS,
    SHOW_REJECTED,
)
from sources import SOURCES

load_dotenv()

# ========= BASIC CONFIG =========

# Look back this many hours from "now" to collect headlines.
#
# Two hours more than the daily cadence, deliberately. Each run covers
# [now - LOOKBACK_HOURS, now], so consecutive runs only tile perfectly if they
# start exactly 24 hours apart. GitHub Actions cron drifts under load, and a
# run starting 40 minutes late would leave a 40 minute hole in the record that
# nothing would ever report. The overlap closes it.
#
# Re-seeing a story is harmless: the prior-coverage check demotes anything TBB
# has already published, and anything it has not published is worth seeing
# again.
LOOKBACK_HOURS = 26

# Weekday issues go out at 09:00 in this timezone. A Friday issue therefore
# stops covering around then; the Monday issue has to pick up Friday through
# Sunday evening, which a 26-hour window cannot. --weekend measures from that
# Friday 09:00, minus the same two-hour overlap the daily cadence uses.
ISSUE_TZ = ZoneInfo("Asia/Shanghai")
ISSUE_HOUR = 9
WEEKDAY_OVERLAP_HOURS = LOOKBACK_HOURS - 24


def weekend_lookback_hours(now: Optional[datetime] = None) -> int:
    """
    Hours from the most recent Friday issue to now.

    Fired on Sunday evening or Monday morning this spans Friday through
    Sunday evening. The floor is LOOKBACK_HOURS so an accidental weekday
    dispatch still covers a full daily window.
    """
    if now is None:
        now = datetime.now(ISSUE_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ISSUE_TZ)
    else:
        now = now.astimezone(ISSUE_TZ)

    days_since_friday = (now.weekday() - 4) % 7
    friday_issue = (now - timedelta(days=days_since_friday)).replace(
        hour=ISSUE_HOUR, minute=0, second=0, microsecond=0
    )
    if friday_issue > now:
        friday_issue -= timedelta(days=7)

    window_start = friday_issue - timedelta(hours=WEEKDAY_OVERLAP_HOURS)
    hours = int((now - window_start).total_seconds() // 3600)
    return max(hours, LOOKBACK_HOURS)

RECIPIENTS = [
    "sreeraagmohan@gmail.com",
    "janzchng@gmail.com",
    "katrina1216@gmail.com",
]

client = OpenAI()


# ========= REPORTING =========

def render_source_report(reports: List) -> str:
    """
    Per-source counts for the run. A source returning zero items is a loud
    failure here, not a silent gap.
    """
    lines = ["SOURCE REPORT", "=" * 60]
    healthy = [r for r in reports if not r.failed]
    broken = [r for r in reports if r.broken]
    empty = [r for r in reports if r.empty]

    for report in reports:
        lines.append(report.summary())

    lines.append("")
    lines.append(f"{len(healthy)} of {len(reports)} sources contributed items.")

    if broken:
        lines.append("")
        lines.append(f"!! BROKEN SOURCES ({len(broken)}): could not be read at all !!")
        for report in broken:
            lines.append(f"  - {report.display}: {report.error or 'returned zero items'}")
        lines.append(
            "  These are integration failures, not quiet news days. Treat the "
            "issue as incomplete until they are fixed."
        )

    if empty:
        lines.append("")
        lines.append(f"Sources read fine but with nothing in the window ({len(empty)}):")
        for report in empty:
            lines.append(f"  - {report.display}: {report.error or 'no items in window'}")

    unreachable = [(r.display, url) for r in reports for url in r.unreachable]
    if unreachable:
        lines.append("")
        lines.append(f"UNREACHABLE INDIVIDUAL RELEASES ({len(unreachable)}), logged not dropped:")
        for display, url in unreachable:
            lines.append(f"  - {display}: {url}")

    return "\n".join(lines)


def render_scope_filter(dropped: List) -> str:
    """
    What the scope filter removed, and which pattern caught it. A filter that
    silently eats a real story is worse than no filter, so every drop is shown.
    """
    if not dropped:
        return "SCOPE FILTER\n" + "=" * 60 + "\nNothing dropped as off-beat."

    lines = ["SCOPE FILTER", "=" * 60,
             f"{len(dropped)} candidate(s) dropped as off TBB's beat "
             f"(investor relations, markets, sport, entertainment).",
             "Tune the patterns in rubric.py OUT_OF_SCOPE_PATTERNS.", ""]
    by_pattern: Dict[str, List[str]] = {}
    for candidate, pattern in dropped:
        by_pattern.setdefault(pattern, []).append(
            f"[{candidate['source']}] {candidate['title']}"
        )
    for pattern, titles in sorted(by_pattern.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"  {pattern}  ({len(titles)})")
        for title in titles[:6]:
            lines.append(f"    - {title[:110]}")
        if len(titles) > 6:
            lines.append(f"    ... and {len(titles) - 6} more")
    return "\n".join(lines)


def render_ranked_output(
    drafted: Dict[str, List],
    grouped: Dict[str, List],
    merge_log: List,
    will_draft: bool = True,
) -> str:
    """
    The ranked list, grouped by placement: leads first, then AITN, then the
    stories that cleared a threshold without being drafted, then fold and skip
    collapsed under their own heading.

    The lead and AITN sections carry exactly the stories the draft above them
    was written from. Ranking routinely returns three times as many leads as
    the issue has room for, and listing all of them under a heading the editor
    reads as "today's leads" meant reconciling two lists by hand to find which
    ones had copy.
    """
    lines: List[str] = ["RANKED STORIES", "=" * 60]
    lines.append(
        "The lead and Also in the News sections below are the stories drafted "
        "above, in the order they were written."
        if will_draft else
        "The lead and Also in the News sections below are the stories that "
        "would have been drafted. No drafting ran for this output."
    )

    for placement in PLACEMENT_ORDER:
        if placement in ("fold", "skip"):
            continue
        entries = drafted.get(placement, [])
        lines.append("")
        lines.append(f"--- {PLACEMENT_LABELS[placement].upper()} ({len(entries)}) ---")
        if not entries:
            lines.append("  (none)")
        for index, scored in enumerate(entries, start=1):
            lines.append(f"{index}. {render_scorecard(scored)}")
            lines.append("")

    # Everything that cleared a threshold and still did not make the issue.
    # Shown, because a story that scored 30 and was never written is a fact the
    # editor needs, and because it is the signal that the caps are set wrong.
    overflow = [
        (placement, scored)
        for placement in ("lead", "aitn")
        for scored in grouped.get(placement, [])[len(drafted.get(placement, [])):]
    ]
    if overflow:
        lines.append("")
        lines.append(f"--- SELECTED BUT NOT DRAFTED ({len(overflow)}) ---")
        lines.append(
            "These cleared their placement threshold and were cut by the "
            "MAX_LEADS_DRAFTED and MAX_AITN_DRAFTED caps in rubric.py. "
            "No copy was written for them."
        )
        lines.append("")
        for index, (placement, scored) in enumerate(overflow, start=1):
            lines.append(
                f"{index}. [{PLACEMENT_LABELS[placement]}] {scored.title}"
            )
            lines.append(f"   Score {scored.total}  Why: {scored.reason}")
            if scored.canonical_url:
                lines.append(f"   {scored.canonical_url}")
            lines.append("")

    if SHOW_REJECTED:
        rejected = grouped.get("fold", []) + grouped.get("skip", [])
        lines.append("")
        lines.append(f"--- REJECTED: FOLD AND SKIP ({len(rejected)}) ---")
        lines.append("What was considered and left out, and why.")
        lines.append("")
        for index, scored in enumerate(rejected, start=1):
            lines.append(
                f"{index}. [{PLACEMENT_LABELS[scored.placement]}] {scored.title}"
            )
            lines.append(f"   Score {scored.total}  Why: {scored.reason}")
            # A story demoted by an override scores in one band and lands in
            # another. Without this line the editor sees "Skip, score 18" and
            # has no way to tell whether the rubric or the override did it.
            for override in scored.overrides_applied:
                lines.append(f"   Override: {override}")
            if scored.canonical_url:
                lines.append(f"   {scored.canonical_url}")
            lines.append("")

    if merge_log:
        lines.append("")
        lines.append(f"--- DEDUPLICATION LOG ({len(merge_log)} merges) ---")
        lines.append("Every merge, so a wrong one is visible rather than silent.")
        lines.append("")
        for entry in merge_log:
            lines.append(entry.render())
            lines.append("")

    return "\n".join(lines)


# ========= EMAIL =========

def send_email(
    subject: str, body: str, recipients: list, attachments: Optional[List[str]] = None
) -> None:
    """
    Send the The Bharat Briefing draft via Gmail SMTP to the contributor list.
    Uses credentials from environment variables. Optionally attaches a file.
    """
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME")
    password = os.getenv("SMTP_PASSWORD")

    if not username or not password:
        print("SMTP credentials missing; skipping email send.")
        return

    msg = MIMEMultipart()
    msg["Subject"] = subject
    msg["From"] = username
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(body, "plain", "utf-8"))

    if attachments:
        for attachment_path in attachments:
            if attachment_path and os.path.exists(attachment_path):
                try:
                    with open(attachment_path, "rb") as f:
                        part = MIMEApplication(f.read(), Name=os.path.basename(attachment_path))
                    part["Content-Disposition"] = (
                        f'attachment; filename="{os.path.basename(attachment_path)}"'
                    )
                    msg.attach(part)
                    print(f"Attached file: {attachment_path}")
                except Exception as e:
                    print(f"Error attaching file {attachment_path}: {e}")

    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(username, password)
            server.sendmail(username, recipients, msg.as_string())
        print(f"Email sent to: {', '.join(recipients)}")
    except Exception as e:
        print(f"Error sending email: {e}")


def build_email_body(
    draft: str, source_report: str, ranked: str, broken_count: int, scope_report: str = ""
) -> str:
    """
    The nightly email. The draft leads, as before. The source report and the
    ranked list with scores, reasons, and rejects sit underneath it.
    """
    banner = ""
    if broken_count:
        banner = (
            f"!! {broken_count} SOURCE(S) COULD NOT BE READ AT ALL. "
            f"THIS BRIEFING IS INCOMPLETE. See the source report below. !!\n\n"
            + "=" * 60 + "\n\n"
        )

    return (
        banner
        + "=== THE BHARAT BRIEFING NEWSLETTER DRAFT ===\n\n"
        + draft
        + "\n\n"
        + "=" * 60
        + "\n\n"
        + ranked
        + "\n\n"
        + "=" * 60
        + "\n\n"
        + source_report
        + ("\n\n" + "=" * 60 + "\n\n" + scope_report if scope_report else "")
    )


# ========= ARTEFACTS =========

def save_fetched_headlines(candidates: List[Dict], date_str: str) -> str:
    """Everything fetched, grouped and numbered by source. Unchanged format."""
    filename = f"bharat_briefing_fetched_headlines_{date_str}.txt"
    source_map: Dict[str, List[Dict]] = {}
    for item in candidates:
        source_map.setdefault(item.get("source", "Unknown"), []).append(item)

    with open(filename, "w", encoding="utf-8") as f:
        for src in sorted(source_map.keys()):
            f.write(f"<h3>{src}</h3>\n")
            items = sorted(source_map[src], key=lambda x: x["published"], reverse=True)
            for i, item in enumerate(items, start=1):
                f.write(f"{i}. {item['title']}\n")
                if item.get("link"):
                    f.write(f"Link: {item['link']}\n")
            f.write("\n")
    print(f"Saved fetched headlines to {filename}")
    return filename


def save_raw_ranking(text: str, date_str: str) -> str:
    filename = f"bharat_briefing_raw_{date_str}.txt"
    with open(filename, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"Saved raw ranking to {filename}")
    return filename


# ========= PIPELINE =========

def select_for_scoring(stories: List, lookback_hours: int = LOOKBACK_HOURS) -> List:
    """
    Narrow the deduplicated pool to what the model will score.

    This is a cheap prior on attention, not a judgement on placement. The
    ranking rubric decides where a story goes; this only decides which stories
    get looked at, and it is deliberately biased towards corroboration, since a
    story eight outlets ran is almost always the day's news.

    Single-source primary documents get reserved slots, so a gazette
    notification or court order that no outlet has picked up yet still reaches
    the scorer.
    """
    # No cap: everything inside the lookback window is scored. See rubric.py.
    if not MAX_STORIES_SCORED or len(stories) <= MAX_STORIES_SCORED:
        return stories

    now = datetime.now(timezone.utc)

    def prior(story) -> float:
        distinct_outlets = len({s["source"] for s in story.sources})
        authority = max((s.get("weight", 1.0) for s in story.sources), default=1.0)
        age_hours = max(0.0, (now - story.published).total_seconds() / 3600.0)
        recency = max(0.0, 1.0 - age_hours / max(lookback_hours, 1))
        return (
            CORROBORATION_WEIGHT * (distinct_outlets - 1)
            + AUTHORITY_WEIGHT * authority
            + RECENCY_WEIGHT * recency
        )

    ranked = sorted(stories, key=prior, reverse=True)

    primary_kinds = {"primary_gov", "regulator"}
    selected = ranked[:MAX_STORIES_SCORED - RESERVED_PRIMARY_SLOTS]
    chosen = {id(s) for s in selected}

    reserved = [
        s for s in ranked
        if id(s) not in chosen and s.source_kinds & primary_kinds
    ][:RESERVED_PRIMARY_SLOTS]
    selected.extend(reserved)

    # Backfill if there were not enough primary documents to fill the reserve.
    if len(selected) < MAX_STORIES_SCORED:
        chosen = {id(s) for s in selected}
        for story in ranked:
            if id(story) not in chosen:
                selected.append(story)
            if len(selected) >= MAX_STORIES_SCORED:
                break

    return selected


def collect(target_date=None, lookback_hours: int = LOOKBACK_HOURS):
    """Fetch every source and report what each one returned."""
    if target_date is not None:
        window_end = datetime(
            target_date.year, target_date.month, target_date.day,
            23, 59, 59, tzinfo=timezone.utc,
        )
        cutoff = window_end - timedelta(hours=lookback_hours)
    else:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        window_end = None

    candidates, reports = fetch_all(
        cutoff, target_date=target_date, base_lookback_hours=lookback_hours
    )

    if window_end is not None:
        candidates = [c for c in candidates if c["published"] <= window_end]

    return candidates, reports


def run(
    dry_run: bool = False,
    target_date=None,
    draft: bool = True,
    lookback_hours: int = LOOKBACK_HOURS,
    preview: bool = False,
    recipients: Optional[List[str]] = None,
    weekend: bool = False,
) -> int:
    if target_date:
        label = f"backfill {target_date}"
    elif weekend:
        label = "weekend run"
    else:
        label = "nightly run"
    print(f"=== The Bharat Briefing: {label} ===\n")
    if weekend or lookback_hours != LOOKBACK_HOURS:
        print(f"Lookback window: {lookback_hours} hours\n")

    candidates, reports = collect(target_date=target_date, lookback_hours=lookback_hours)

    source_report = render_source_report(reports)
    print("\n" + source_report + "\n")

    broken_count = sum(1 for r in reports if r.broken)

    if dry_run:
        print("\n=== DRY RUN: sample headlines per source ===")
        for report in reports:
            print(f"\n{report.display} ({report.count} items)")
            if report.failed:
                print(f"  {report.status}: {report.error or 'zero items'}")
            for sample in report.samples:
                print(f"  - {sample}")
        print(f"\nTotal candidates: {len(candidates)}")
        print("Dry run: no deduplication, no scoring, no email sent.")
        return 1 if broken_count else 0

    if not candidates:
        print("No candidates fetched. Nothing to rank. Check the source report above.")
        return 1

    candidates, dropped = filter_out_of_scope(candidates)
    scope_report = render_scope_filter(dropped)
    print("\n" + scope_report)

    # Deduplicate the whole pool before narrowing it. Merging is what turns
    # "eight outlets ran this" into a usable signal, so it has to happen while
    # every outlet is still in the pool.
    print(f"\n--- Deduplicating {len(candidates)} candidates ---")
    stories, merge_log = deduplicate(candidates, client)
    print(f"  {len(candidates)} candidates -> {len(stories)} stories")

    before = len(stories)
    stories = select_for_scoring(stories)
    cut = before - len(stories)
    cut_note = ""
    if cut:
        cut_note = (
            f"\n\n!! {cut} STORY(IES) WERE CUT BEFORE SCORING by the "
            f"MAX_STORIES_SCORED cap in rubric.py. They were never judged "
            f"against the rubric. Raise or clear the cap to cover the full day. !!"
        )
        print(cut_note)
    print(f"  {len(stories)} stories carried into scoring")

    print(f"\n--- Loading prior TBB coverage ---")
    prior_issues = load_prior_coverage()
    if not ARCHIVE_STATUS["ok"]:
        source_report += (
            f"\n\n!! PRIOR COVERAGE INCOMPLETE: {ARCHIVE_STATUS['error']} !!\n"
            f"  Only {ARCHIVE_STATUS['issues']} published issue(s) loaded. Novelty "
            f"scores and the already-published check are degraded for this run, so "
            f"a repeat may have slipped through."
        )

    print(f"\n--- Scoring against docs/placement-rules.md ---")
    results = rank(stories, client, prior_issues=prior_issues)
    grouped = group_by_placement(results)

    # Settled here rather than inside the drafting step, so the ranked list and
    # the draft are the same set of stories in the same order.
    drafted = select_for_drafting(grouped)

    will_draft = draft and target_date is None
    ranked_output = render_ranked_output(
        drafted, grouped, merge_log, will_draft=will_draft
    ) + cut_note
    print("\n" + ranked_output)

    if target_date is not None:
        print(f"\nBackfill for {target_date} complete. No email sent.")
        print(
            "\nREAD THIS BEFORE COMPARING AGAINST A PUBLISHED ISSUE.\n"
            "  Only PIB can genuinely be replayed: its listing takes a date, so a\n"
            "  backfill returns exactly what it carried that day. Every RSS source\n"
            "  serves its current window only, so the newspapers, wires, and relays\n"
            "  above contribute whatever they hold today, filtered to the target\n"
            "  date, which on an older day means close to nothing.\n"
            "  A backfill is therefore a fair test of the ranker on a PIB-heavy\n"
            "  pool, and not a reconstruction of that day's full candidate set.\n"
            "  Calibrating the rubric against a published issue is only sound for\n"
            "  the last day or two, while the feeds still hold those items."
        )
        return 0

    date_str = datetime.now().strftime("%Y-%m-%d")
    fetched_file = save_fetched_headlines(candidates, date_str)
    raw_file = save_raw_ranking(ranked_output + "\n\n" + source_report, date_str)

    draft_text = "Drafting skipped (--no-draft)."
    if draft:
        print("\n--- Drafting selected stories against docs/editorial-prompt.md ---")
        draft_text = generate_draft(drafted, client)
        print("\n=== THE BHARAT BRIEFING NEWSLETTER DRAFT ===\n")
        print(draft_text)

    today_str = datetime.now().strftime("%d %B %Y")
    subject = f"The Bharat Briefing – India Newsletter Draft – {today_str}"
    if broken_count:
        subject = f"[{broken_count} BROKEN SOURCE(S)] " + subject

    body = build_email_body(
        draft_text, source_report, ranked_output, broken_count, scope_report
    )

    if preview:
        print("\n" + "=" * 60)
        print("PREVIEW MODE: the email below was NOT sent.")
        print("=" * 60 + "\n")
        print(f"Subject: {subject}")
        print(f"Would go to: {', '.join(recipients or RECIPIENTS)}")
        print(f"Attachments: {raw_file}, {fetched_file}\n")
        print(body)
    else:
        send_email(subject, body, recipients or RECIPIENTS,
                   attachments=[raw_file, fetched_file])

    return 1 if broken_count else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Darpan nightly briefing pipeline")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="hit every source, print per-source counts and sample headlines, send nothing",
    )
    parser.add_argument(
        "--backfill",
        metavar="YYYY-MM-DD",
        help="run the full pipeline for a past day and print the ranked list, send nothing",
    )
    parser.add_argument(
        "--no-draft", action="store_true", help="rank only, skip the drafting model"
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="print the email that would be sent, and send nothing",
    )
    parser.add_argument(
        "--to",
        metavar="EMAIL",
        action="append",
        help="override the recipient list; repeat for several addresses",
    )
    parser.add_argument(
        "--lookback",
        type=int,
        default=None,
        help=f"hours to look back (default {LOOKBACK_HOURS}, which overlaps the daily cadence by two hours so no gap opens between runs)",
    )
    parser.add_argument(
        "--weekend",
        action="store_true",
        help=(
            "look back from the Friday 09:00 issue (Asia/Shanghai, minus a "
            "two-hour overlap) so the Monday briefing covers Friday through "
            "Sunday evening"
        ),
    )
    args = parser.parse_args()

    target_date = None
    if args.backfill:
        try:
            target_date = datetime.strptime(args.backfill, "%Y-%m-%d").date()
        except ValueError:
            parser.error("--backfill expects YYYY-MM-DD")

    if args.lookback is not None:
        lookback_hours = args.lookback
    elif args.weekend:
        lookback_hours = weekend_lookback_hours()
    else:
        lookback_hours = LOOKBACK_HOURS

    return run(
        dry_run=args.dry_run,
        target_date=target_date,
        draft=not args.no_draft,
        lookback_hours=lookback_hours,
        preview=args.preview,
        recipients=args.to,
        weekend=args.weekend,
    )


if __name__ == "__main__":
    sys.exit(main())
