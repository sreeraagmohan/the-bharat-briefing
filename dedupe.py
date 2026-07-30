# dedupe.py
"""
Deduplication layer.

Adding primary sources alongside wires means the same event arrives two or
three times: once as a PIB release, once as a Reuters writeup, once from an
existing outlet. Without merging, the ranked list fills with duplicates and one
story occupies three lead slots.

Rules implemented here come from docs/sources.md:

  - Merge candidates describing the same event into one item carrying all
    source URLs.
  - Mark the primary source as the citation, using the documented precedence.
  - Keep the wire link as corroboration on the merged item.
  - Match on entity overlap, date proximity, and headline similarity together.
    Pure string matching misses "Cabinet clears" against "India approves", so
    headline similarity is semantic, via embeddings.
  - Take the earliest publication timestamp as the story's timestamp.
  - Log every merge with both headlines, so a wrong merge is visible.
"""

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from rubric import OUT_OF_SCOPE_PATTERNS
from sources import KIND_PRECEDENCE

# Tuning lives here rather than inline so it can be adjusted without touching
# the matching logic.
SIMILARITY_THRESHOLD = 0.74      # cosine similarity on headline embeddings
ENTITY_ASSIST_THRESHOLD = 0.62   # lower bar when entities clearly overlap
MIN_ENTITY_OVERLAP = 2           # shared proper nouns needed to assist a match
MAX_HOURS_APART = 48             # date proximity window for the same event

# Outlets abbreviate the same institution differently, so "SC seeks RAF
# ammunition log" and "Supreme Court notice to Centre" share no tokens at all
# and embed further apart than they should. Expanding these before matching
# fixes both the entity overlap and the similarity score.
ABBREVIATIONS = {
    r"\bSC\b": "Supreme Court",
    r"\bHC\b": "High Court",
    r"\bCJI\b": "Chief Justice of India",
    r"\bPM\b": "Prime Minister",
    r"\bCM\b": "Chief Minister",
    r"\bFM\b": "Finance Minister",
    r"\bEAM\b": "External Affairs Minister",
    r"\bRS\b": "Rajya Sabha",
    r"\bLS\b": "Lok Sabha",
    r"\bMEA\b": "Ministry of External Affairs",
    r"\bMoD\b": "Ministry of Defence",
    r"\bMoF\b": "Ministry of Finance",
    r"\bGoI\b": "Government of India",
    r"\bCentre\b": "Government of India",
    r"\bNew Delhi\b": "Government of India",
    r"\bSCOTUS\b": "Supreme Court",
}
_ABBREV_COMPILED = [(re.compile(p), r) for p, r in ABBREVIATIONS.items()]

EMBEDDING_MODEL = "text-embedding-3-small"

# Words that look like proper nouns at the start of a headline but carry no
# entity signal.
_STOPWORD_CAPS = {
    "The", "A", "An", "In", "On", "At", "For", "From", "With", "After", "Before",
    "India", "Indian", "New", "Centre", "Government", "Govt", "Delhi", "This",
    "How", "Why", "What", "When", "Where", "Union", "Minister", "Ministry",
}

_TOKEN_RE = re.compile(r"\b[A-Z][A-Za-z&.\-]{2,}\b")


@dataclass
class MergeLogEntry:
    kept: str
    merged: str
    kept_source: str
    merged_source: str
    similarity: float
    reason: str

    def render(self) -> str:
        return (
            f"MERGE (sim={self.similarity:.3f}, {self.reason})\n"
            f"    kept   [{self.kept_source}] {self.kept}\n"
            f"    merged [{self.merged_source}] {self.merged}"
        )


@dataclass
class Story:
    """One event, carrying every source that reported it."""

    title: str
    published: object                      # earliest timestamp across sources
    body: str = ""
    sources: List[Dict] = field(default_factory=list)   # all contributing candidates
    primary: Optional[Dict] = None         # citation of record
    merge_notes: List[MergeLogEntry] = field(default_factory=list)

    @property
    def source_names(self) -> List[str]:
        return sorted({s["source"] for s in self.sources})

    @property
    def source_kinds(self) -> Set[str]:
        return {s["source_kind"] for s in self.sources}

    @property
    def all_links(self) -> List[Dict]:
        """Every URL, primary first, each labelled with its source and role."""
        links = []
        for s in self.sources:
            links.append(
                {
                    "url": s.get("link"),
                    "source": s["source"],
                    "kind": s["source_kind"],
                    "primary": s is self.primary,
                }
            )
        links.sort(key=lambda x: (not x["primary"], x["source"]))
        return links

    @property
    def best_body(self) -> str:
        """Longest available body across sources. May be empty; that is normal."""
        bodies = [s.get("body") or "" for s in self.sources]
        return max(bodies, key=len) if bodies else ""


_OUT_OF_SCOPE = [re.compile(p, re.I) for p in OUT_OF_SCOPE_PATTERNS]


def filter_out_of_scope(candidates: List[Dict]) -> Tuple[List[Dict], List[Tuple[Dict, str]]]:
    """
    Drop candidates that are off TBB's beat before anything is scored.

    Returns (kept, dropped) where each dropped item carries the pattern that
    caught it, so the filter is auditable in the nightly email. A filter that
    silently eats a real story is worse than no filter at all.
    """
    kept: List[Dict] = []
    dropped: List[Tuple[Dict, str]] = []

    for candidate in candidates:
        haystack = f"{candidate.get('title', '')} {candidate.get('body', '')[:300]}"
        for pattern in _OUT_OF_SCOPE:
            if pattern.search(haystack):
                dropped.append((candidate, pattern.pattern))
                break
        else:
            kept.append(candidate)

    return kept, dropped


def normalise(title: str) -> str:
    """Expand institutional abbreviations so the same event matches itself."""
    text = title or ""
    for pattern, replacement in _ABBREV_COMPILED:
        text = pattern.sub(replacement, text)
    return text



# How much body text joins the headline when matching. Government headlines are
# often bare labels: "ASSESSMENT OF NATIONAL POWER GRID" and "ASSESSMENTS ON
# ADEQUACY OF TRANSMISSION AND DISTRIBUTION INFRASTRUCTURE" share almost no
# vocabulary while being two answers about the same grid plan on the same day.
# The opening of the body says what the release is actually about.
BODY_MATCH_CHARS = 400


def _matching_text(candidate: Dict) -> str:
    """
    What gets embedded for deduplication: the normalised headline, plus the
    opening of the body where one exists.
    """
    title = normalise(candidate.get("title", ""))
    body = (candidate.get("body") or "").strip()
    if not body:
        return title
    return f"{title}. {body[:BODY_MATCH_CHARS]}"


def extract_entities(title: str) -> Set[str]:
    """Proper nouns and acronyms from a headline, used for entity overlap."""
    text = normalise(title)
    tokens = set(_TOKEN_RE.findall(text))
    acronyms = set(re.findall(r"\b[A-Z]{2,6}\b", text))
    return (tokens | acronyms) - _STOPWORD_CAPS


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-8
    return float(np.dot(a, b) / denom)


def _embed(titles: List[str], client) -> np.ndarray:
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY must be set for semantic deduplication")
    response = client.embeddings.create(model=EMBEDDING_MODEL, input=titles)
    return np.array([d.embedding for d in response.data])


def is_relay_link(url: Optional[str]) -> bool:
    """
    A Google News redirect rather than the publisher's own URL.

    These cannot be resolved server-side: the base64 payload no longer carries
    the target URL, and the redirect is performed in the browser, so a server
    fetch just lands back on news.google.com. They work when a human clicks
    them, but they are poor citations and must never be preferred over a
    direct link to the same story.
    """
    return "news.google.com" in (url or "")


# Headline markers for coverage that is a poor citation of record: rolling live
# blogs, explainers, opinion, and video. These report the same event but are
# not the news story, and citing one makes the briefing look second-hand.
_SECONDARY_FORMAT_RE = re.compile(
    r"^\s*(?:live|watch|video|opinion|analysis|explained|explainer|editorial|"
    r"comment|podcast|photos?|in pictures)\b"
    r"|\b(?:live updates?|live blog|explained|explaining|explainer|opinion|"
    r"analysis|editorial|highlights)\b",
    re.I,
)

# Outlets brand rolling coverage by shouting LIVE mid-headline, as in
# "West Asia war LIVE: ...". Matched case-sensitively so that ordinary prose
# such as "live exports" or "live fire" is left alone.
_LIVE_MARKER_RE = re.compile(r"\bLIVE\b")


def is_secondary_format(title: str) -> bool:
    """True for live blogs, explainers, opinion, and other non-news formats."""
    title = title or ""
    return bool(_SECONDARY_FORMAT_RE.search(title) or _LIVE_MARKER_RE.search(title))


def _precedence_rank(candidate: Dict) -> Tuple[int, int, int, float, float]:
    """
    Lower is better. Precedence from docs/sources.md: PIB or MEA release, then
    gazette or regulatory filing, then court order, then wire, then the rest.

    Within a kind: a straight news story beats a live blog or an explainer, a
    direct publisher URL beats a relay redirect, weight breaks what is left,
    and the earliest report wins an exact tie.
    """
    kind = candidate.get("source_kind", "outlet")
    try:
        rank = KIND_PRECEDENCE.index(kind)
    except ValueError:
        rank = len(KIND_PRECEDENCE)
    return (
        rank,
        1 if is_secondary_format(candidate.get("title")) else 0,
        1 if is_relay_link(candidate.get("link")) else 0,
        -candidate.get("weight", 1.0),
        candidate["published"].timestamp(),
    )


def _choose_primary(candidates: List[Dict]) -> Dict:
    return sorted(candidates, key=_precedence_rank)[0]


def deduplicate(
    candidates: List[Dict], client, verbose: bool = True
) -> Tuple[List[Story], List[MergeLogEntry]]:
    """
    Collapse candidates describing the same event into Story objects.

    Several angles on one event, for example three stories from one summit,
    become one Story. Merging happens here, before scoring, never after.
    """
    if not candidates:
        return [], []

    ordered = sorted(candidates, key=lambda c: c["published"])
    embeddings = _embed([_matching_text(c) for c in ordered], client)
    entity_sets = [extract_entities(c["title"]) for c in ordered]

    stories: List[Story] = []
    story_meta: List[Dict] = []   # parallel: rep index and member indices
    merge_log: List[MergeLogEntry] = []

    for idx, candidate in enumerate(ordered):
        best_story = None
        best_score = 0.0
        best_reason = ""

        for story_idx, story in enumerate(stories):
            rep_idx = story_meta[story_idx]["rep_idx"]

            hours_apart = abs(
                (candidate["published"] - story.published).total_seconds()
            ) / 3600.0
            if hours_apart > MAX_HOURS_APART:
                continue

            similarity = _cosine(embeddings[idx], embeddings[rep_idx])
            shared = entity_sets[idx] & entity_sets[rep_idx]

            matched = False
            reason = ""
            if similarity >= SIMILARITY_THRESHOLD:
                matched = True
                reason = "headline similarity"
            elif similarity >= ENTITY_ASSIST_THRESHOLD and len(shared) >= MIN_ENTITY_OVERLAP:
                matched = True
                reason = f"entity overlap ({', '.join(sorted(shared)[:3])})"

            if matched and similarity > best_score:
                best_score = similarity
                best_story = story_idx
                best_reason = reason

        if best_story is None:
            stories.append(
                Story(
                    title=candidate["title"],
                    published=candidate["published"],
                    sources=[candidate],
                    primary=candidate,
                )
            )
            story_meta.append({"rep_idx": idx, "members": [idx]})
            continue

        story = stories[best_story]
        entry = MergeLogEntry(
            kept=story.title,
            merged=candidate["title"],
            kept_source=story.primary["source"] if story.primary else "?",
            merged_source=candidate["source"],
            similarity=best_score,
            reason=best_reason,
        )
        merge_log.append(entry)
        story.merge_notes.append(entry)

        story.sources.append(candidate)
        story_meta[best_story]["members"].append(idx)

        # Earliest timestamp across sources becomes the story's timestamp.
        if candidate["published"] < story.published:
            story.published = candidate["published"]

        # Recompute the citation of record and let it supply the headline.
        story.primary = _choose_primary(story.sources)
        story.title = story.primary["title"]
        story_meta[best_story]["rep_idx"] = ordered.index(story.primary)

    for story in stories:
        story.primary = _choose_primary(story.sources)
        story.title = story.primary["title"]
        story.body = story.best_body

    if verbose and merge_log:
        print(f"\n--- Deduplication: {len(merge_log)} merge(s) "
              f"across {len(candidates)} candidates into {len(stories)} stories ---")
        for entry in merge_log:
            print(entry.render())

    return stories, merge_log
