# archive.py
"""
Prior TBB coverage, for the novelty dimension in docs/placement-rules.md.

Approach, chosen for cost rather than completeness:

  The beehiiv archive index lists five posts per page with title, date, and a
  subtitle that summarises the issue's stories. Three pages cover the 14 days
  the rubric asks for. Each individual issue is then fetched once, ever, and
  cached to disk by slug. A warm cache costs three index requests per night
  plus one post fetch for the new issue.

  There is no beehiiv RSS feed for this publication: /feed and /rss both
  return 404. The archive HTML is the only route, and it fetches cleanly.

Cache lives in .cache/tbb_archive.json. Delete the file to force a rebuild.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

import requests
from bs4 import BeautifulSoup

from rubric import PRIOR_COVERAGE_DAYS

EMBEDDING_MODEL = "text-embedding-3-small"

ARCHIVE_URL = os.getenv("TBB_ARCHIVE_URL", "https://thebharatbriefing.beehiiv.com/archive")
CACHE_PATH = os.getenv("TBB_ARCHIVE_CACHE", ".cache/tbb_archive.json")

# Populated by load_prior_coverage so the run can report a partial archive
# rather than quietly scoring novelty against half the record.
ARCHIVE_STATUS: Dict = {"ok": True, "issues": 0, "error": ""}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
TIMEOUT = 25

# Section headings that are page furniture rather than a story.
_CHROME_HEADINGS = {
    "today in india", "also in the news", "keep reading", "read more",
    "sign up", "login", "home", "past issues", "subscribe", "share",
}

_DATE_RE = re.compile(r"\b([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})\b")
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def _load_cache() -> Dict:
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"posts": {}}


def _save_cache(cache: Dict) -> None:
    os.makedirs(os.path.dirname(CACHE_PATH) or ".", exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as handle:
        json.dump(cache, handle, indent=2, ensure_ascii=False)


def _parse_date(text: str) -> Optional[datetime]:
    match = _DATE_RE.search(text or "")
    if not match:
        return None
    mon, day, year = match.groups()
    month = _MONTHS.get(mon)
    if not month:
        return None
    try:
        return datetime(int(year), month, int(day), tzinfo=timezone.utc)
    except ValueError:
        return None


def _fetch_index(
    session: requests.Session, pages: int = 3, failures: Optional[List[str]] = None
) -> List[Dict]:
    """
    Archive index pages, newest first. Five posts per page.

    A page that fails is recorded rather than skipped quietly: a truncated
    archive silently weakens both the novelty score and the already-published
    override, which is exactly the kind of degradation that looks like the
    ranker misbehaving.
    """
    found: List[Dict] = []
    seen: Set[str] = set()
    failures = failures if failures is not None else []

    for page in range(1, pages + 1):
        url = ARCHIVE_URL if page == 1 else f"{ARCHIVE_URL}?page={page}"
        response = None
        for attempt in range(2):
            try:
                response = session.get(url, timeout=TIMEOUT)
                break
            except Exception as exc:
                if attempt == 1:
                    failures.append(f"page {page}: {type(exc).__name__}")
                    print(f"  archive index page {page} failed: {type(exc).__name__}: {exc}")
        if response is None:
            continue
        if response.status_code != 200:
            failures.append(f"page {page}: HTTP {response.status_code}")
            print(f"  archive index page {page} returned HTTP {response.status_code}")
            continue

        soup = BeautifulSoup(response.text, "lxml")
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]
            if "/p/" not in href:
                continue
            slug = href.split("/p/")[-1].split("?")[0]
            if slug in seen:
                continue
            seen.add(slug)
            text = anchor.get_text(" ", strip=True)
            found.append(
                {
                    "slug": slug,
                    "url": href if href.startswith("http") else f"{ARCHIVE_URL.rsplit('/archive', 1)[0]}{href}",
                    "preview": text,
                    "published": _parse_date(text),
                }
            )

    return found


# Beehiiv ends every issue with a recommendation strip listing other issues,
# complete with their summaries. Left in, each cached issue contains every
# other issue's stories, so "did we cover this?" matches everything and the
# novelty dimension becomes noise. Cut the page at the first of these markers.
_RECOMMENDATION_MARKERS = (
    "Keep Reading",
    "Login or Subscribe to participate",
    "Reply Login or Subscribe",
)


def _trim_recommendations(text: str) -> str:
    """Drop the trailing strip that advertises other issues."""
    cut = len(text)
    for marker in _RECOMMENDATION_MARKERS:
        index = text.find(marker)
        if index != -1:
            cut = min(cut, index)
    return text[:cut].strip()


def _fetch_post(session: requests.Session, url: str) -> Dict:
    """
    One published issue: its flattened text plus its story headings.

    Beehiiv renders each story as an h2 in the form "1 / Sight unseen". Those
    headings are the issue's running order, and they are what the novelty
    dimension actually needs. They are read off the h2 elements here rather
    than pattern-matched out of the flattened text, where the numbering is no
    longer separable from the prose.
    """
    try:
        response = session.get(url, timeout=TIMEOUT)
        if response.status_code != 200:
            return {"text": "", "headings": []}
        soup = BeautifulSoup(response.text, "lxml")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()

        headings: List[str] = []
        for element in soup.find_all(["h1", "h2", "h3"]):
            heading = re.sub(r"\s+", " ", element.get_text(" ", strip=True)).strip()
            heading = re.sub(r"^\d{1,2}\s*/\s*", "", heading)
            # Everything past "Keep Reading" is beehiiv's recommendation strip,
            # which lists other issues and would read as coverage of today.
            if heading.lower().startswith("keep reading"):
                break
            if heading.lower() in _CHROME_HEADINGS:
                continue
            if heading and heading not in headings:
                headings.append(heading)

        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        return {"text": _trim_recommendations(text)[:12000], "headings": headings[:14]}
    except Exception:
        return {"text": "", "headings": []}


def load_prior_coverage(days: int = PRIOR_COVERAGE_DAYS, refresh: bool = False) -> List[Dict]:
    """
    Return published issues from the last `days` days, each with its text.

    Individual issues are immutable once published, so a cached post is never
    refetched. Only the index is hit on every run.
    """
    cache = {"posts": {}} if refresh else _load_cache()
    posts_cache: Dict = cache.setdefault("posts", {})
    session = requests.Session()
    session.headers.update(HEADERS)

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    failures: List[str] = []
    index = _fetch_index(session, failures=failures)
    if not index:
        print("  WARNING: TBB archive returned no posts. Novelty scoring will be neutral "
              "and the already-published check cannot run.")
        ARCHIVE_STATUS["ok"] = False
        ARCHIVE_STATUS["issues"] = 0
        ARCHIVE_STATUS["error"] = "; ".join(failures) or "archive returned no posts"
        return []

    issues: List[Dict] = []
    fetched = 0
    for entry in index:
        published = entry["published"]
        if published is None or published < cutoff:
            continue

        slug = entry["slug"]
        cached = posts_cache.get(slug)
        # Entries cached before headings were extracted are refetched once.
        if cached is None or "headings" not in cached:
            post = _fetch_post(session, entry["url"])
            cached = {
                "slug": slug,
                "url": entry["url"],
                "preview": entry["preview"],
                "published": published.isoformat(),
                "text": post["text"],
                "headings": post["headings"],
            }
            posts_cache[slug] = cached
            fetched += 1

        issues.append(cached)

    cache["updated"] = datetime.now(timezone.utc).isoformat()
    _save_cache(cache)

    ARCHIVE_STATUS["ok"] = not failures
    ARCHIVE_STATUS["issues"] = len(issues)
    ARCHIVE_STATUS["error"] = "; ".join(failures)

    print(
        f"  Prior coverage: {len(issues)} issue(s) in the last {days} days "
        f"({fetched} newly fetched, {len(issues) - fetched} from cache)"
    )
    if failures:
        print(
            f"  WARNING: {len(failures)} archive index page(s) failed ({'; '.join(failures)}). "
            f"Prior coverage is INCOMPLETE, so novelty scores and the "
            f"already-published check are less reliable this run."
        )
    return issues


def issue_headlines(issue: Dict) -> List[str]:
    """The story headings from one published issue, in running order."""
    return issue.get("headings", []) or []


def coverage_digest(issues: List[Dict], max_chars: int = 14000) -> str:
    """
    Prior coverage for the ranking prompt.

    The archive preview alone is a one-line teaser, too thin for the model to
    tell a genuinely new thread from one TBB ran three days ago. This pairs it
    with the story headings lifted from the issue body, which is the actual
    running order of what was published.
    """
    lines: List[str] = []
    for issue in sorted(issues, key=lambda i: i["published"], reverse=True):
        day = issue["published"][:10]
        preview = re.sub(r"\s+", " ", issue.get("preview", ""))[:300]
        lines.append(f"- [{day}] {preview}")
        for headline in issue_headlines(issue):
            lines.append(f"    * {headline}")
    digest = "\n".join(lines)
    return digest[:max_chars]


def days_since_covered(issues: List[Dict], needle: str) -> Optional[int]:
    """
    Crude recency probe used by the 'update, not a lead' override. Returns the
    number of days since an issue mentioned the given entity, or None.
    """
    needle = (needle or "").strip().lower()
    if len(needle) < 4:
        return None
    now = datetime.now(timezone.utc)
    best: Optional[int] = None
    for issue in issues:
        haystack = (issue.get("text", "") + " " + issue.get("preview", "")).lower()
        if needle in haystack:
            published = datetime.fromisoformat(issue["published"])
            delta = (now - published).days
            best = delta if best is None else min(best, delta)
    return best


# Prior-coverage matching is semantic, not lexical.
#
# Word overlap was tried first and does not work. TBB writes about Parliament
# most days, so "Rajya Sabha passes Bill criminalising insult to Vande Mataram"
# and an issue about the Public Examinations Bill clearing the Lok Sabha share
# "bill", "passes", "rajya", and "sabha" while being different bills in
# different houses. No combination of overlap thresholds and rarity weighting
# separated real repeats from shared parliamentary vocabulary: every setting
# that caught the repeats also caught unrelated stories.
#
# Embeddings do separate them. Measured against a labelled set, real repeats
# scored 0.56 and above while the nearest unrelated story reached 0.52.
COVERAGE_MATCH_THRESHOLD = 0.55

# The archive preview lists a day's stories as clauses, which is the closest
# thing to a per-story summary the archive exposes. Splitting on it gives the
# units to match against.
_CLAUSE_SPLIT_RE = re.compile(r"[;,]| and (?=[A-Z])")
_PREVIEW_PREFIX_RE = re.compile(r"^.*?\d{4}\s")
MIN_CLAUSE_CHARS = 18


def issue_story_clauses(issue: Dict) -> List[str]:
    """One short summary per story in a published issue."""
    preview = _PREVIEW_PREFIX_RE.sub("", issue.get("preview", "")).replace("Read More", "")
    return [
        clause.strip()
        for clause in _CLAUSE_SPLIT_RE.split(preview)
        if len(clause.strip()) >= MIN_CLAUSE_CHARS
    ]


class CoverageIndex:
    """
    Semantic index over recently published stories.

    What it catches: a story TBB featured prominently enough to name in the
    issue summary. What it does not catch: minor items that never made the
    summary line, since the archive does not expose them. Those are left to
    the model's novelty score, which reads the fuller digest.
    """

    def __init__(self, issues: List[Dict], client, cache: Optional[Dict] = None):
        self.units: List[Dict] = []
        self.vectors = None
        self._client = client

        now = datetime.now(timezone.utc)
        for issue in issues:
            published = datetime.fromisoformat(issue["published"])
            for clause in issue_story_clauses(issue):
                self.units.append(
                    {
                        "slug": issue["slug"],
                        "published": issue["published"][:10],
                        "days_ago": (now - published).days,
                        "text": clause,
                    }
                )

        if not self.units:
            return

        import numpy as np

        response = client.embeddings.create(
            model=EMBEDDING_MODEL, input=[u["text"] for u in self.units]
        )
        vectors = np.array([d.embedding for d in response.data], dtype=np.float64)
        # Normalise once at build time so matching is a plain dot product.
        # Dividing inside the comparison loop made numpy raise spurious
        # overflow and divide-by-zero warnings on every run.
        self.vectors = vectors / (np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-12)

    def match_all(self, headlines: List[str]) -> Dict[str, Optional[Dict]]:
        """
        Best prior-coverage match per headline, or None.

        Embeds every headline in one call rather than one per story.
        """
        if self.vectors is None or not headlines:
            return {h: None for h in headlines}

        import numpy as np

        unique = sorted(set(h for h in headlines if h))
        response = self._client.embeddings.create(model=EMBEDDING_MODEL, input=unique)
        query = np.array([d.embedding for d in response.data], dtype=np.float64)
        query = query / (np.linalg.norm(query, axis=1, keepdims=True) + 1e-12)

        results: Dict[str, Optional[Dict]] = {}

        for index, headline in enumerate(unique):
            # Both operands are unit-normalised float64, so this is a plain
            # cosine similarity. Some BLAS builds raise spurious overflow and
            # divide-by-zero warnings from matmul regardless; the results are
            # exact (identical text scores 1.0), so the warnings are silenced
            # here rather than left to clutter every nightly log.
            with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
                sims = self.vectors @ query[index]
            best = int(np.argmax(sims))
            if float(sims[best]) >= COVERAGE_MATCH_THRESHOLD:
                unit = dict(self.units[best])
                unit["similarity"] = round(float(sims[best]), 3)
                results[headline] = unit
            else:
                results[headline] = None

        return {h: results.get(h) for h in headlines}
