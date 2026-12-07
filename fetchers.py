# fetchers.py
"""
Fetch layer for Darpan.

Every fetcher returns (candidates, report). A candidate is a plain dict:

    {
      "title":       str,
      "link":        str,
      "source":      str,    display name
      "source_key":  str,    registry key
      "source_kind": str,    primary_gov | regulator | wire | outlet
      "published":   datetime (UTC aware),
      "weight":      float,
      "body":        str,    may be "" when the source has no body text
      "primary_url": str or None,  canonical government URL where one exists
    }

A candidate with an empty body is normal, not an error. Reuters and every
Google News relay return headline, link, and timestamp only. Nothing
downstream may assume body text is present.

A FetchReport records what happened per source so that a source returning
zero items is a loud failure rather than a silent gap. See docs/sources.md.
"""

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, date, timedelta
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import feedparser
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sources import SOURCES

# A browser user agent is required. Several of these hosts return 403 to the
# default python-requests agent.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

REQUEST_TIMEOUT = 30
PIB_BASE = "https://www.pib.gov.in/allRel.aspx?reg=3&lang=1"

# PIB prints release times in India Standard Time.
IST_OFFSET = timedelta(hours=5, minutes=30)


@dataclass
class FetchReport:
    """What a single source did on this run."""

    source_key: str
    display: str
    route: str = ""                      # which URL or fallback actually resolved
    count: int = 0                       # items inside the lookback window
    raw_count: int = 0                   # items the source returned before windowing
    ok: bool = False
    error: str = ""
    unreachable: List[str] = field(default_factory=list)
    samples: List[str] = field(default_factory=list)

    @property
    def broken(self) -> bool:
        """
        The source could not be read at all: it errored, or it resolved but
        returned nothing whatsoever. This is a broken integration.
        """
        return not self.ok or self.raw_count == 0

    @property
    def empty(self) -> bool:
        """
        The source was read fine but published nothing inside the lookback
        window. A quiet day, or a relay whose index lags. Still reported, but
        it is not the same problem as a broken selector.
        """
        return self.ok and self.raw_count > 0 and self.count == 0

    @property
    def failed(self) -> bool:
        """Zero items reaching the briefing, for whatever reason. Always loud."""
        return self.count == 0

    @property
    def status(self) -> str:
        if self.broken:
            return "BROKEN"
        if self.empty:
            return "EMPTY"
        return "OK"

    def summary(self) -> str:
        line = f"{self.status:6s} {self.display:32s} items={self.count:4d}"
        if self.raw_count and self.raw_count != self.count:
            line += f" (of {self.raw_count} returned)"
        line += f"  via {self.route}"
        if self.error:
            line += f"\n        error: {self.error}"
        if self.unreachable:
            line += f"\n        unreachable releases: {len(self.unreachable)}"
            for url in self.unreachable:
                line += f"\n          - {url}"
        return line


# Every relayed source rides news.google.com, which sheds load with a 503 for
# a few seconds at a time. With no retry, one blip took out six of the seven
# sources in the 2026-09-01 run at once: MEA, MEA bilateral, RBI, SEBI,
# Business Standard, and Reuters all report "zero entries (HTTP 503)" because
# they share that one host. A single fetch is therefore not enough evidence
# that a source is down. These are the codes worth retrying: everything else,
# including the 403 blocks below, is a settled answer that a retry cannot move.
RETRY_STATUSES = (429, 500, 502, 503, 504)
RETRY_TOTAL = 3
RETRY_BACKOFF = 1.5  # 0s, 1.5s, 3s, 6s between attempts


def _status_error(status_code: int) -> str:
    """
    What to record when a feed answers with a non-200 the session let through.

    401, 403, and 404 are not in RETRY_STATUSES. A block or a missing URL is a
    settled answer, and the message has to say that. Calling a 403 "after 3
    retries" sends the next reader looking at the backoff. 429 and 5xx are
    retried, so those still name the attempts.
    """
    if status_code in (401, 403):
        return f"HTTP {status_code} (blocked from this network; not retried)"
    if status_code == 404:
        return f"HTTP {status_code} (not found; not retried)"
    return f"HTTP {status_code} after {RETRY_TOTAL} retries (host unavailable)"


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)
    retry = Retry(
        total=RETRY_TOTAL,
        connect=RETRY_TOTAL,
        read=RETRY_TOTAL,
        status=RETRY_TOTAL,
        backoff_factor=RETRY_BACKOFF,
        status_forcelist=RETRY_STATUSES,
        allowed_methods=frozenset({"GET", "POST"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


def _entry_datetime(entry) -> Optional[datetime]:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime(*parsed[:6], tzinfo=timezone.utc)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# ========= Generic RSS fetcher =========

# A relayed feed is indexed a day or more behind its publisher, so holding a
# fallback to the same window as the direct feed drops real stories and reports
# a false empty. The registry widens the standing relays with `lookback_hours`;
# a fallback is decided mid-run, after the cutoff has been fixed, so it widens
# its own here by the same margin.
RELAY_FALLBACK_EXTRA_HOURS = 24


def fetch_rss(source_key: str, meta: Dict, cutoff: datetime) -> Tuple[List[Dict], FetchReport]:
    """
    Standard feedparser path. Used by most outlets and the Google News relays.

    Where the registry gives a source a `relay_url`, the direct feed is tried
    first and the relay is used only if the direct feed cannot be read at all.
    Some publishers serve their feed normally to an ordinary connection and
    return HTTP 403 to a datacentre IP, so the nightly job fails in GitHub
    Actions while the same URL works from a laptop. Direct is always preferred:
    it carries real article URLs and several times the item count, while a
    relay gives headline and link only, lags the publisher by a day or more,
    and its links are Google News redirects that do not resolve server-side.
    """
    candidates, report = _read_feed(
        source_key, meta, cutoff,
        url=meta["url"],
        route=meta["url"],
        body_available=meta.get("body_available", True),
    )

    relay_url = meta.get("relay_url")
    if not relay_url or not report.broken:
        return candidates, report

    blocked_reason = report.error or "returned zero entries"
    relayed, relay_report = _read_feed(
        source_key, meta,
        cutoff - timedelta(hours=RELAY_FALLBACK_EXTRA_HOURS),
        url=relay_url,
        route="fallback: Google News relay (direct feed unreachable)",
        body_available=False,
    )
    relay_report.error = (
        f"direct feed unavailable from this network ({blocked_reason}); "
        f"relayed instead, headline and link only, window widened "
        f"{RELAY_FALLBACK_EXTRA_HOURS}h for the relay's indexing lag"
        + (f". RELAY ALSO FAILED: {relay_report.error}" if relay_report.broken else "")
    )
    return relayed, relay_report


def _read_feed(
    source_key: str,
    meta: Dict,
    cutoff: datetime,
    url: str,
    route: str,
    body_available: bool,
) -> Tuple[List[Dict], FetchReport]:
    """One feed fetch, windowed to the cutoff."""
    report = FetchReport(source_key=source_key, display=meta["display"], route=route)
    candidates: List[Dict] = []

    try:
        resp = _session().get(url, timeout=REQUEST_TIMEOUT)
        feed = feedparser.parse(resp.content)
    except Exception as exc:
        report.error = f"{type(exc).__name__}: {exc}"
        return [], report

    entries = getattr(feed, "entries", []) or []
    report.raw_count = len(entries)
    if not entries:
        # Separate the two failures that used to read the same. A non-200 that
        # survived the retry above is the host refusing us, and the status code
        # says which kind: 403 is a network block to route around, 503 is an
        # outage that outlasted every retry. A 200 with no items is a feed that
        # answered and had nothing, which is a selector or a URL problem.
        if resp.status_code != 200:
            report.error = _status_error(resp.status_code)
        else:
            report.error = "HTTP 200 but the feed carried zero entries (dead or moved URL)"
        return [], report

    undated = 0
    for entry in entries:
        published = _entry_datetime(entry)
        if published is None:
            undated += 1
            continue
        if published < cutoff:
            continue
        title = _strip_relay_suffix(_clean(entry.get("title", "")), meta["display"])
        if not title:
            continue
        candidates.append(
            {
                "title": title,
                "link": entry.get("link"),
                "source": meta["display"],
                "source_key": source_key,
                "source_kind": meta["kind"],
                "published": published,
                "weight": meta["weight"],
                "body": _clean(BeautifulSoup(str(entry.get("summary", "")), "lxml").get_text(" "))
                if body_available
                else "",
                "primary_url": _relay_primary_url(entry, meta),
            }
        )

    report.count = len(candidates)
    report.ok = True
    if undated:
        report.error = (
            f"{undated} of {len(entries)} entries carried no timestamp and were skipped"
        )
    elif report.empty:
        report.error = (
            f"reachable, but none of its {len(entries)} items fall inside the "
            f"lookback window"
        )
    report.samples = [c["title"] for c in candidates[:3]]
    return candidates, report


def _strip_relay_suffix(title: str, display: str) -> str:
    """
    Google News appends " - Publisher" to every headline. Drop it.

    An entry whose upstream title is empty reaches the relay as the suffix on
    its own, "- The Hindu", which is a publisher name and not a headline.
    Returning empty makes the caller skip the entry, rather than spending a
    scoring slot on it and printing it in the briefing as a story.
    """
    return re.sub(r"\s*-\s+[^-]{2,40}$", "", title or "").strip()


def _relay_primary_url(entry, meta: Dict) -> Optional[str]:
    """
    Google News links are opaque redirects that do not resolve server-side, so
    the canonical article URL is not recoverable. Where the relay is scoped to a
    government domain the publisher host is still worth recording as the
    citation of record for a human editor to open.
    """
    src = entry.get("source") or {}
    href = src.get("href") if isinstance(src, dict) else None
    if href and meta["kind"] == "primary_gov":
        return href
    return None


# ========= PIB =========

def _pib_hidden_fields(soup: BeautifulSoup) -> Dict[str, str]:
    """ASP.NET postback state. All hidden inputs are required or the form ignores us."""
    form = soup.find("form")
    if not form:
        return {}
    return {
        inp.get("name"): (inp.get("value") or "")
        for inp in form.find_all("input")
        if inp.get("name") and inp.get("type") == "hidden"
    }


def _pib_listing(session: requests.Session, target_date: Optional[date]) -> BeautifulSoup:
    """
    Return the PIB English release listing. With no date, this is today's
    listing as served. With a date, it posts the date dropdowns back, which is
    the only way the site will serve a past day.
    """
    resp = session.get(PIB_BASE, timeout=REQUEST_TIMEOUT)
    soup = BeautifulSoup(resp.text, "lxml")
    if target_date is None:
        return soup

    form = _pib_hidden_fields(soup)
    form.update(
        {
            "__EVENTTARGET": "ctl00$ContentPlaceHolder1$ddlday",
            "__EVENTARGUMENT": "",
            "ctl00$Bar1$ddlregion": "3",
            "ctl00$Bar1$ddlLang": "1",
            "ctl00$ContentPlaceHolder1$ddlMinistry": "0",
            "ctl00$ContentPlaceHolder1$ddlday": str(target_date.day),
            "ctl00$ContentPlaceHolder1$ddlMonth": str(target_date.month),
            "ctl00$ContentPlaceHolder1$ddlYear": str(target_date.year),
        }
    )
    resp = session.post(
        PIB_BASE, data=form, timeout=REQUEST_TIMEOUT, headers={"Referer": PIB_BASE}
    )
    return BeautifulSoup(resp.text, "lxml")


# A last-resort PRID source for the case where every dated listing comes back
# empty. Two things about this URL are load-bearing:
#
#   - `reg=3` in lower case must be present. Without it the site 302s to
#     `Lang=2&reg=48` and serves the whole feed in Hindi, whatever `Lang=1`
#     says. `Lang=1&Regid=3&ModId=6&reg=3` returns HTTP 200 with no redirect.
#   - A PRID is language-specific, not a translation key. The Hindi feed and
#     the English feed cite different PRIDs for the same release, so an English
#     briefing has to take its IDs from the English feed. Appending `lang=1` to
#     a Hindi PRID does not produce the English text.
#
# ModId 6 and 8 are both live and currently return the same 20 releases, so
# they are unioned rather than picked between. The feed is capped at 20 items
# with no page-size parameter (count, num, and PageSize are all ignored), and
# it serves the current day only, so it is strictly worse than the dated
# listing and is never used while the listing returns anything.
PIB_RSS_FEEDS = [
    "https://www.pib.gov.in/RssMain.aspx?Lang=1&Regid=3&ModId=6&reg=3",
    "https://www.pib.gov.in/RssMain.aspx?Lang=1&Regid=3&ModId=8&reg=3",
]


def _pib_prids_from_rss(session: requests.Session) -> Tuple[List[str], List[str]]:
    """PRIDs from PIB's English RSS. Returns (prids, per-feed status notes)."""
    prids: List[str] = []
    notes: List[str] = []
    for url in PIB_RSS_FEEDS:
        mod = re.search(r"ModId=(\d+)", url)
        label = f"ModId={mod.group(1)}" if mod else url
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT)
        except Exception as exc:
            notes.append(f"{label}: {type(exc).__name__}")
            continue
        if resp.status_code != 200:
            notes.append(f"{label}: HTTP {resp.status_code}")
            continue
        found = 0
        for entry in getattr(feedparser.parse(resp.content), "entries", []) or []:
            match = re.search(r"PRID=(\d+)", entry.get("link", ""))
            if match and match.group(1) not in prids:
                prids.append(match.group(1))
                found += 1
        notes.append(f"{label}: {found} new")
    return prids, notes


# PIB publishes ministers' written answers to Parliament through the same feed
# as real announcements. They read as substantial because they are full of
# figures, but they usually restate a scheme already running rather than
# announcing anything. Every one of them closes with this formula.
PARLIAMENTARY_REPLY_RE = re.compile(
    r"in a written reply|in a reply to a question|replying to a question|"
    r"in a written answer",
    re.I,
)

# Boilerplate that is identical across PIB releases and would otherwise make
# unrelated written answers look similar to each other.
PIB_BOILERPLATE_RE = re.compile(
    r"This information was given by.*$|\*{3,}.*$|\(Release ID:.*$|Visitor Counter.*$|"
    r"Read this release in:.*$",
    re.I | re.S,
)

PIB_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})\s+(\d{1,2}):(\d{2})\s*([AP]M)")
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def _parse_pib_timestamp(text: str) -> Optional[datetime]:
    """
    PIB release pages print 'Posted On: 30 JUL 2026 12:09PM by PIB Delhi'.
    Times are India Standard Time (UTC+5:30).
    """
    match = PIB_DATE_RE.search(text or "")
    if not match:
        return None
    day, mon, year, hour, minute, meridiem = match.groups()
    month = _MONTHS.get(mon.upper())
    if not month:
        return None
    hour = int(hour) % 12
    if meridiem.upper() == "PM":
        hour += 12
    try:
        ist = datetime(int(year), month, int(day), hour, int(minute))
    except ValueError:
        return None
    return (ist - IST_OFFSET).replace(tzinfo=timezone.utc)


def _devanagari_share(text: str) -> float:
    """Fraction of a string's letters that are Devanagari."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if "ऀ" <= c <= "ॿ") / len(letters)


# A headline over this is a Hindi page, not an English one with a Hindi name in
# it. English releases routinely quote a scheme name in Devanagari, so the test
# has to be a share rather than the presence of a single character.
HINDI_HEADLINE_THRESHOLD = 0.5


def _fetch_pib_release(session: requests.Session, prid: str) -> Tuple[Optional[Dict], Optional[str]]:
    """
    Fetch one PIB release, trying both documented parameter variants in order.

    docs/sources.md: individual release pages redirect on first fetch unless the
    parameters are right. A release is marked unreachable only after BOTH
    variants fail, and unreachable releases are logged with their URLs rather
    than dropped. Skipping this retry is the single most likely cause of a thin
    briefing.

    Returns (release_dict, None) on success, or (None, url) on failure.

    English is tried first. The previous order put `reg=48&lang=2` first, which
    is PIB's Hindi view: it returns HTTP 200 with a full headline and body, so
    it always won and the English variant below it was never reached. Every
    PIB release the briefing scored was Devanagari, which reads downstream as a
    valid story with an unusable headline. See _devanagari_share.
    """
    variants = [
        f"https://www.pib.gov.in/PressReleasePage.aspx?PRID={prid}&lang=1&reg=3",
        f"https://www.pib.gov.in/PressReleasePage.aspx?PRID={prid}&reg=48&lang=2",
    ]

    for url in variants:
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT)
        except Exception:
            continue
        if resp.status_code != 200:
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        heading = soup.find(["h2", "h1"])
        title = _clean(heading.get_text(" ")) if heading else ""
        body_el = soup.select_one("#PdfDiv, .innner-page-main-about-us-content-right-part")
        raw_body = _clean(body_el.get_text(" ")) if body_el else ""
        is_reply = bool(PARLIAMENTARY_REPLY_RE.search(raw_body))
        body = _clean(PIB_BOILERPLATE_RE.sub("", raw_body))
        published = _parse_pib_timestamp(soup.get_text(" ", strip=True))

        # A page that resolved but carries no headline is a redirect to the
        # listing, which is exactly the failure the retry exists for.
        if not title or published is None:
            continue

        # A PRID belongs to one language edition, so a Hindi page here is a
        # Hindi PRID and no parameter will translate it. Skip to the next
        # variant, and if none is English let the caller log it unreachable.
        # Dropping it is right: a Devanagari headline scored against an English
        # rubric and printed in an English briefing is worse than a gap.
        if _devanagari_share(title) > HINDI_HEADLINE_THRESHOLD:
            continue

        return (
            {
                "title": title,
                "body": body,
                "published": published,
                "parliamentary_reply": is_reply,
                # Carry the English parameters into the citation. A bare PRID
                # URL renders in whatever language the site last decided on.
                "url": (
                    f"https://www.pib.gov.in/PressReleasePage.aspx"
                    f"?PRID={prid}&lang=1&reg=3"
                ),
            },
            None,
        )

    return None, variants[-1]


def fetch_pib(
    source_key: str,
    meta: Dict,
    cutoff: datetime,
    target_date: Optional[date] = None,
    # A nightly run now walks two IST dates, so the cap has to clear two full
    # days of releases or it truncates the older one. PIB runs ~20-55 a day.
    max_releases: int = 120,
) -> Tuple[List[Dict], FetchReport]:
    """
    PIB fetcher.

    PIB RSS carries title and link only, with no pubDate on any item, so the
    RSS path would drop every release once a lookback window is applied. This
    reads the dated listing page for the day's release IDs and then each
    release page for its timestamp and body.
    """
    report = FetchReport(
        source_key=source_key,
        display=meta["display"],
        route=f"{PIB_BASE} (dated listing + per-release retry)",
    )
    session = _session()

    # The listing must be asked for an explicit date. Its default view, the one
    # a plain GET returns and the one the day dropdown calls "All", answers
    # "Displaying 0 Press Releases / ***No Release Found***" and always has;
    # posting a real date to the same page returns that day in full. Reading
    # the default view was the whole of the September 1, 2026 PIB outage, and
    # it looked like a site-wide break because the first date anyone checks is
    # today, and early in the IST day today is legitimately empty.
    #
    # So walk the IST dates the lookback window actually covers rather than
    # asking for one. A run just after IST midnight needs yesterday's releases,
    # and yesterday is the day that has them.
    if target_date is not None:
        wanted_dates = [target_date]
    else:
        now_ist = datetime.now(timezone.utc) + IST_OFFSET
        span_days = int((now_ist - (cutoff + IST_OFFSET)).days) + 1
        wanted_dates = [
            (now_ist - timedelta(days=offset)).date()
            for offset in range(max(1, span_days))
        ]

    prids: List[str] = []
    notes: List[str] = []
    for day in wanted_dates:
        try:
            soup = _pib_listing(session, day)
        except Exception as exc:
            notes.append(f"{day}: {type(exc).__name__}: {exc}")
            continue
        found = 0
        for anchor in soup.find_all("a", href=True):
            match = re.search(r"PRID=(\d+)", anchor["href"])
            if match and match.group(1) not in prids:
                prids.append(match.group(1))
                found += 1
        notes.append(f"{day}: {found}")

    listing_note = "listing by date [" + "; ".join(notes) + "]"
    report.route = f"{PIB_BASE} (dated listing + per-release retry)"

    # Last resort only. RSS is capped at 20 releases against the listing's ~50,
    # and it serves the current day alone, so it cannot stand in for a backfill.
    if not prids and target_date is None:
        rss_prids, rss_notes = _pib_prids_from_rss(session)
        if rss_prids:
            prids = rss_prids
            report.route = "PIB English RSS (dated listing returned nothing)"
            listing_note += (
                f"; every date empty, fell back to English RSS "
                f"[{'; '.join(rss_notes)}], capped at 20 releases"
            )

    report.raw_count = len(prids)
    if not prids:
        report.error = f"no release IDs from any route: {listing_note}"
        return [], report

    candidates: List[Dict] = []
    for prid in prids[:max_releases]:
        release, failed_url = _fetch_pib_release(session, prid)
        if release is None:
            report.unreachable.append(failed_url)
            continue
        if release["published"] < cutoff:
            continue
        candidates.append(
            {
                "title": release["title"],
                "link": release["url"],
                "source": meta["display"],
                "source_key": source_key,
                "source_kind": meta["kind"],
                "published": release["published"],
                "weight": meta["weight"],
                "body": release["body"],
                "parliamentary_reply": release["parliamentary_reply"],
                "primary_url": release["url"],
            }
        )
        time.sleep(0.15)  # be polite to pib.gov.in

    report.count = len(candidates)
    report.ok = True
    report.samples = [c["title"] for c in candidates[:3]]
    notes = [n for n in (listing_note,) if n]
    if report.unreachable:
        notes.append(
            f"{len(report.unreachable)} release(s) unreachable in English after "
            f"both parameter variants; logged, not dropped"
        )
    report.error = "; ".join(notes)
    return candidates, report


# ========= MEA =========

# mea.gov.in was rebuilt some time before September 1, 2026. The old .htm
# listings 301 to new paths that render their chrome server-side and fetch the
# releases themselves from an endpoint, so scraping the page HTML returns a
# valid 200 with no releases in it. That is the worst shape a break can take:
# nothing errors, the report reads EMPTY rather than BROKEN, and MEA silently
# contributed nothing.
#
# This is the endpoint the new page calls. It answers a plain server-side GET,
# needs no token or session, and returns an HTML fragment whose release links
# still carry `?dtl/`, so the selector below spans both site versions.
# PageSize is honoured; the default of 10 is too short for a 48 hour window.
MEA_API = "https://www.mea.gov.in/FrontEnd/FetchPublicationListingData"
MEA_PAGE_SIZE = 40

# publicationId comes from the site's own nav, where each section links as
# /<section>?<id>/<Name>. Deliverables from a state visit land in bilateral
# documents rather than the press release, so all three are pulled.
MEA_LISTINGS = [
    ("press releases", 51),
    ("bilateral documents", 53),
    ("speeches and statements", 50),
]

# The rebuild also flipped the date format from "August 31, 2026" to
# "31 August, 2026". The old pattern matched month-first only, so after the
# rebuild every row parsed to None and every release was dropped as undated.
# Both orders are accepted so this survives the site changing its mind back.
_MEA_DATE_RE = re.compile(
    r"(?:([A-Z][a-z]{2,8})\s+(\d{1,2})|(\d{1,2})\s+([A-Z][a-z]{2,8})),?\s+(\d{4})"
)
_MEA_MONTHS = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
    "July": 7, "August": 8, "September": 9, "October": 10, "November": 11,
    "December": 12,
}


def fetch_mea(source_key: str, meta: Dict, cutoff: datetime) -> Tuple[List[Dict], FetchReport]:
    """
    MEA fetcher.

    mea.gov.in blocks datacentre traffic: every path returns HTTP 403 from a
    cloud runner or a VPN, while the same URLs load normally from an ordinary
    connection. PIB no longer carries MEA releases, so there is no primary
    route that works everywhere.

    This tries the site directly first, which succeeds when the job runs from a
    normal network, and falls back to the Google News relay when it does not.
    The relay gives headline, link, and timestamp only, with no body text.

    Deliverables from a state visit appear in the joint statement rather than
    the press release, so bilateral documents are pulled alongside.
    """
    direct, report = _fetch_mea_direct(source_key, meta, cutoff)
    # Fall back whenever direct yields no story, not only when it is BROKEN.
    # MEA is a top-weight primary source, and a run where it contributes
    # nothing is worth a relay attempt whether the cause was a block, a
    # rebuild, or a genuinely quiet day. The relay only ever runs when direct
    # has already produced zero, so it cannot displace the better route.
    if direct:
        return direct, report

    blocked_reason = report.error or "direct route returned no releases in window"
    relayed, relay_report = fetch_rss(source_key, meta, cutoff)
    relay_report.route = "fallback: Google News relay (mea.gov.in unreachable)"
    relay_report.error = (
        f"direct fetch unavailable from this network ({blocked_reason}); "
        f"relayed instead, headline and link only"
    )
    return relayed, relay_report


def _fetch_mea_direct(
    source_key: str, meta: Dict, cutoff: datetime
) -> Tuple[List[Dict], FetchReport]:
    report = FetchReport(
        source_key=source_key, display=meta["display"], route="mea.gov.in (direct)"
    )
    session = _session()
    candidates: List[Dict] = []
    statuses: List[str] = []

    for label, publication_id in MEA_LISTINGS:
        try:
            resp = session.get(
                MEA_API,
                params={
                    "publicationId": publication_id,
                    "KeywordName": "",
                    "SortBy": "new",
                    "page": 1,
                    "PageSize": MEA_PAGE_SIZE,
                    "DateRange": "",
                    "IsInternalMEA": "false",
                    "PLngId": 1,
                },
                timeout=REQUEST_TIMEOUT,
            )
        except Exception as exc:
            statuses.append(f"{label}: {type(exc).__name__}")
            continue
        if resp.status_code != 200:
            statuses.append(f"{label}: HTTP {resp.status_code}")
            continue

        soup = BeautifulSoup(resp.text, "lxml")
        anchors = soup.select("a[href*='dtl/'], a[href*='?dtl']")
        if not anchors:
            statuses.append(f"{label}: HTTP 200 but no release links")
        # Count release links, not listing pages that happened to answer.
        # raw_count used to be incremented once per HTTP 200, so three
        # listings that loaded and parsed to nothing reported raw_count=3.
        # That reads as EMPTY rather than BROKEN, and because the relay only
        # fires on BROKEN, MEA silently contributed zero stories with no
        # fallback attempted. It also hid a stale selector completely: if MEA
        # changes its markup, this is the counter that has to notice.
        report.raw_count += len(anchors)
        for anchor in anchors:
            title = _clean(anchor.get_text(" "))
            if len(title) < 15:
                continue
            href = anchor.get("href", "")
            link = href if href.startswith("http") else f"https://www.mea.gov.in/{href.lstrip('/')}"

            # The date sits in its own span in the card that wraps the link.
            # Fall back to the enclosing row so this still reads if the card
            # class is renamed again.
            card = anchor.find_parent(class_="pressRelesastBox")
            stamp = card.select_one("span.date") if card else None
            if stamp is None:
                row = anchor.find_parent(["li", "tr", "div"])
                stamp_text = row.get_text(" ", strip=True) if row else ""
            else:
                stamp_text = stamp.get_text(strip=True)
            published = _parse_mea_date(stamp_text)
            if published is None or published < cutoff:
                continue

            candidates.append(
                {
                    "title": title,
                    "link": link,
                    "source": meta["display"],
                    "source_key": source_key,
                    "source_kind": meta["kind"],
                    "published": published,
                    "weight": meta["weight"],
                    "body": "",
                    "primary_url": link,
                }
            )

    if not report.raw_count:
        report.error = (
            "; ".join(statuses)
            or "listings resolved but no release links matched the selector"
        )
        return [], report

    report.count = len(candidates)
    report.ok = True
    report.samples = [c["title"] for c in candidates[:3]]
    return candidates, report


def _parse_mea_date(text: str) -> Optional[datetime]:
    match = _MEA_DATE_RE.search(text or "")
    if not match:
        return None
    m_first, d_first, d_second, m_second, year = match.groups()
    month_name, day = (m_first, d_first) if m_first else (m_second, d_second)
    month = _MEA_MONTHS.get(month_name.capitalize())
    if not month:
        return None
    try:
        ist = datetime(int(year), month, int(day))
    except ValueError:
        return None
    return (ist - IST_OFFSET).replace(tzinfo=timezone.utc)


# ========= Reuters =========

def fetch_reuters(source_key: str, meta: Dict, cutoff: datetime) -> Tuple[List[Dict], FetchReport]:
    """
    Reuters fetcher with the fallback order from docs/sources.md:

      1. Google News RSS scoped with site:reuters.com plus India terms.
      2. The Reuters news sitemap XML.
      3. A paid news API. Not implemented: it needs a key and a budget
         decision, so it raises a clear failure instead of silently degrading.

    Whichever resolves, expect headline and URL only. Body text is never
    available, so candidates carry an empty body by design.
    """
    candidates, report = fetch_rss(source_key, meta, cutoff)
    if not report.failed:
        report.route = "fallback 1: Google News relay"
        return candidates, report

    first_error = report.error
    sitemap_candidates, sitemap_report = _fetch_reuters_sitemap(source_key, meta, cutoff)
    if not sitemap_report.failed:
        sitemap_report.route = "fallback 2: Reuters news sitemap"
        sitemap_report.error = f"fallback 1 (Google News relay) failed: {first_error}"
        return sitemap_candidates, sitemap_report

    report.error = (
        f"fallback 1 (Google News relay) failed: {first_error}; "
        f"fallback 2 (news sitemap) failed: {sitemap_report.error}; "
        f"fallback 3 (paid news API) not configured, needs an API key and budget approval"
    )
    return [], report


REUTERS_SITEMAP_INDEX = "https://www.reuters.com/arc/outboundfeeds/news-sitemap-index/?outputType=xml"
_INDIA_TERMS = re.compile(
    r"\b(india|indian|delhi|new-delhi|modi|mumbai|rbi|sebi|bharat)\b", re.I
)


def _fetch_reuters_sitemap(
    source_key: str, meta: Dict, cutoff: datetime, max_pages: int = 3
) -> Tuple[List[Dict], FetchReport]:
    """Reuters news sitemap: recent article URLs with publication dates."""
    report = FetchReport(source_key=source_key, display=meta["display"], route=REUTERS_SITEMAP_INDEX)
    session = _session()
    candidates: List[Dict] = []

    try:
        index = session.get(REUTERS_SITEMAP_INDEX, timeout=REQUEST_TIMEOUT)
        index_soup = BeautifulSoup(index.content, "xml")
        sitemap_urls = [loc.get_text(strip=True) for loc in index_soup.find_all("loc")][:max_pages]
    except Exception as exc:
        report.error = f"sitemap index failed: {type(exc).__name__}: {exc}"
        return [], report

    if not sitemap_urls:
        report.error = "sitemap index returned no sitemaps"
        return [], report

    for sitemap_url in sitemap_urls:
        try:
            page = session.get(sitemap_url, timeout=REQUEST_TIMEOUT)
            page_soup = BeautifulSoup(page.content, "xml")
        except Exception:
            continue

        for url_el in page_soup.find_all("url"):
            loc_el = url_el.find("loc")
            loc = loc_el.get_text(strip=True) if loc_el else ""
            title_el = url_el.find("news:title") or url_el.find("title")
            date_el = url_el.find("news:publication_date") or url_el.find("lastmod")
            if not loc or not date_el:
                continue

            raw_date = date_el.get_text(strip=True).replace("Z", "+00:00")
            try:
                published = datetime.fromisoformat(raw_date)
            except ValueError:
                continue
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            published = published.astimezone(timezone.utc)
            if published < cutoff:
                continue

            title = _clean(title_el.get_text(" ")) if title_el else _slug_to_title(loc)
            if not (_INDIA_TERMS.search(title) or _INDIA_TERMS.search(loc)):
                continue

            candidates.append(
                {
                    "title": title,
                    "link": loc,
                    "source": meta["display"],
                    "source_key": source_key,
                    "source_kind": meta["kind"],
                    "published": published,
                    "weight": meta["weight"],
                    "body": "",
                    "primary_url": None,
                }
            )

    report.count = len(candidates)
    report.ok = True
    report.samples = [c["title"] for c in candidates[:3]]
    if not candidates:
        report.error = "sitemap resolved but no India-relevant articles in the window"
    return candidates, report


def _slug_to_title(url: str) -> str:
    slug = urlparse(url).path.rstrip("/").split("/")[-1]
    slug = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", slug)
    return slug.replace("-", " ").strip().capitalize()


# ========= Dispatcher =========

FETCHERS = {
    "rss": fetch_rss,
    "pib": fetch_pib,
    "reuters": fetch_reuters,
    "mea": fetch_mea,
}


def fetch_all(
    cutoff: datetime,
    target_date: Optional[date] = None,
    only: Optional[List[str]] = None,
    base_lookback_hours: Optional[float] = None,
) -> Tuple[List[Dict], List[FetchReport]]:
    """
    Run every registered source. Returns all candidates plus one report per
    source. Nothing is allowed to fail quietly: a source that raises, or that
    returns zero items, comes back as a failed report for the caller to shout
    about.

    A source may widen its own window with `lookback_hours` in the registry.
    The Google News relays index their publishers with a lag of a day or more,
    so holding them to the same 24 hour window as a direct RSS feed drops real
    releases and reports a false failure.
    """
    all_candidates: List[Dict] = []
    reports: List[FetchReport] = []

    for source_key, meta in SOURCES.items():
        if only and source_key not in only:
            continue

        source_cutoff = cutoff
        override = meta.get("lookback_hours")
        if override and base_lookback_hours:
            source_cutoff = cutoff - timedelta(hours=max(0, override - base_lookback_hours))

        fetcher = FETCHERS.get(meta.get("fetcher", "rss"), fetch_rss)
        print(f"Fetching {meta['display']} ({source_key}) ...")
        try:
            if fetcher is fetch_pib:
                candidates, report = fetch_pib(
                    source_key, meta, source_cutoff, target_date=target_date
                )
            else:
                candidates, report = fetcher(source_key, meta, source_cutoff)
        except Exception as exc:
            report = FetchReport(
                source_key=source_key,
                display=meta["display"],
                route=meta["url"],
                error=f"unhandled {type(exc).__name__}: {exc}",
            )
            candidates = []

        all_candidates.extend(candidates)
        reports.append(report)
        print("  " + report.summary().strip())

    return all_candidates, reports
