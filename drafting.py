# drafting.py
"""
The drafting layer.

Runs only on stories that selection has already chosen, and only ever reads
docs/editorial-prompt.md. That file governs how a story is written; it has no
role in deciding whether a story runs at all.

Leads get the full structure: executive summary, title, two hook beats,
phrase-tagged body, and a Sound smarter. AITN items get an executive summary, a
bold hyperlinked opening sentence, and body copy, with no title and no Sound
smarter. The prompt file carries the detail; this module supplies the selected
stories and the placement each one has been given.
"""

import os
import re
from typing import Dict, List, Tuple

from dedupe import is_relay_link
from house_style import enforce as enforce_house_style
from rubric import MAX_AITN_DRAFTED, MAX_LEADS_DRAFTED

EDITORIAL_PROMPT_PATH = os.getenv("TBB_EDITORIAL_PROMPT", "docs/editorial-prompt.md")
DRAFTING_MODEL = "gpt-5.6-sol"
# The gpt-5.6 family rejects any temperature other than the default 1, so the
# drafting call cannot pass one. Verified against luna, terra, and sol on
# August 7, 2026: all three return HTTP 400 for temperature=0.4. Consistency of
# voice is left to the editorial prompt and to house_style.enforce.


def load_editorial_prompt() -> str:
    if not os.path.exists(EDITORIAL_PROMPT_PATH):
        raise FileNotFoundError(
            f"{EDITORIAL_PROMPT_PATH} not found. The drafting layer needs the "
            f"editorial prompt. Set TBB_EDITORIAL_PROMPT if it lives elsewhere."
        )
    with open(EDITORIAL_PROMPT_PATH, "r", encoding="utf-8") as handle:
        return handle.read()


def select_for_drafting(grouped: Dict[str, List]) -> Dict[str, List]:
    """
    The stories that actually get written, which is fewer than the stories that
    cleared the thresholds.

    Ranking can return fifteen leads; the issue has room for MAX_LEADS_DRAFTED.
    This is the single place that decides which of them are drafted, so the
    ranked list in the nightly email can show exactly the stories that have
    copy underneath them rather than a list the editor has to reconcile by
    hand. Fold and skip are never drafted.
    """
    return {
        "lead": grouped.get("lead", [])[:MAX_LEADS_DRAFTED],
        "aitn": grouped.get("aitn", [])[:MAX_AITN_DRAFTED],
    }


def format_selected(grouped: Dict[str, List]) -> str:
    """
    Render selected stories for the drafting model. Leads and AITN only: fold
    and skip items are never drafted, they appear in the email as a record of
    what was rejected.
    """
    blocks: List[str] = []

    drafted = select_for_drafting(grouped)
    leads = drafted["lead"]
    aitn = drafted["aitn"]

    for index, scored in enumerate(leads, start=1):
        blocks.append(_render(scored, f"LEAD {index}", full=True))

    for index, scored in enumerate(aitn, start=1):
        blocks.append(_render(scored, f"AITN {index}", full=False))

    return "\n\n".join(blocks)


def _render(scored, label: str, full: bool) -> str:
    story = scored.story
    lines = [f"=== {label} ===", f"Headline: {story.title}"]
    lines.append(f"When: {story.published:%B %d, %Y %H:%M UTC}")

    primary = story.primary
    if primary:
        lines.append(f"Primary source ({primary['source_kind']}): {primary.get('link')}")
    corroboration = [
        f"{link['source']}: {link['url']}" for link in story.all_links if not link["primary"]
    ]
    if corroboration:
        lines.append("Corroborating links: " + " | ".join(corroboration))

    body = (story.best_body or "").strip()
    lines.append(f"Source text: {body[:2500]}" if body
                 else "Source text: (none: headline-only source, do not invent detail)")

    if is_relay_link(primary.get("link") if primary else None):
        lines.append(
            "LINK WARNING: the only URL held for this story is a Google News "
            "redirect. Cite the source by name in prose and leave the hyperlink "
            "for the editor to fill in."
        )

    if scored.verification_flag:
        lines.append(
            "VERIFICATION: sourcing is thin. Attribute claims to the speaker and "
            "do not present them as established fact."
        )

    # docs/editorial-prompt.md: the reader is intelligent but not an India
    # specialist, and an AITN cross-references a backstory that already ran
    # rather than re-explaining it. Whether TBB has touched this thread is
    # known from the archive, so the draft is told which of the two to do.
    prior = getattr(scored, "prior_coverage", None)
    if prior:
        lines.append(
            f"THREAD: TBB covered this on {prior['published']}. Carry only what "
            f"is new and cross-reference the rest rather than re-explaining it."
        )
    else:
        lines.append(
            "THREAD: NEW. TBB has not covered this in the last two weeks, so the "
            "reader has no background. Establish it in the copy: say what the law, "
            "institution, scheme, or term actually is, and why it exists, before "
            "reporting what changed. Assume no familiarity with Indian symbols, "
            "statutes, or acronyms."
        )

    lines.append("Placement: LEAD" if full else "Placement: AITN")
    return "\n".join(lines)


_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def collect_allowed_urls(grouped: Dict[str, List]) -> set:
    """
    Every URL the drafting model is permitted to hyperlink.

    Scoped to the stories actually drafted. A URL belonging to a story that was
    ranked but not written is not a link the draft can legitimately carry, so
    it is not on the list.
    """
    allowed = set()
    drafted = select_for_drafting(grouped)
    for placement in ("lead", "aitn"):
        for scored in drafted.get(placement, []):
            for link in scored.story.all_links:
                if link.get("url"):
                    allowed.add(link["url"])
    return allowed


def sanitise_links(draft: str, allowed: set) -> Tuple[str, List[str]]:
    """
    Unlink any markdown link whose target was not supplied.

    Told to leave a story unlinked, the model has instead invented
    "(Marvell-primary-link-placeholder)" and "(Reuters)". A fabricated URL in a
    newsletter that gets published is the worst failure this pipeline can
    produce, so it is caught here rather than trusted to the prompt. The link
    text is kept; only the false target is removed.
    """
    stripped: List[str] = []

    def replace(match):
        text, url = match.group(1), match.group(2).strip()
        if url in allowed:
            return match.group(0)
        stripped.append(url)
        return text

    return _MD_LINK_RE.sub(replace, draft), stripped


def generate_draft(grouped: Dict[str, List], client) -> str:
    """Draft the selected stories in TBB house style."""
    selected = format_selected(grouped)
    if not selected.strip():
        return "No stories cleared the lead or AITN thresholds today."

    prompt = load_editorial_prompt()
    instruction = (
        "\n\n---\n\n"
        "Below are today's selected stories. Selection is already settled: write "
        "each one at the placement it has been given, in the order given, and do "
        "not re-rank, add, or drop stories.\n\n"

        "HOW TO WRITE EACH PLACEMENT\n\n"

        "A LEAD gets, in this order: an executive summary of ten words or fewer, "
        "a title, a bolded opening sentence under 15 words carrying the stake, an "
        "unbolded sentence carrying the hard news with the source link on a "
        "descriptive verb, a phrase-tagged body of roughly 200 words, and a Sound "
        "smarter.\n\n"

        "An AITN gets an executive summary of ten words or fewer, then ONE "
        "paragraph of AT MOST 70 words. One short paragraph, not one long one: "
        "a single sentence crammed with every figure in the release is still "
        "wrong. Lead with what is new and drop the rest. It opens with a bold, "
        "hyperlinked sentence and continues in the same paragraph. No title, no "
        "phrase-tags, no Sound smarter, no second paragraph. If it will not fit, "
        "it is carrying backstory that belongs in a cross-reference instead.\n\n"

        "WRITE THE PROSE, NOT THE TEMPLATE. Never print the name of a structural "
        "element. Labels such as 'Hook, beat two:', 'Bold, linked opener:', "
        "'Executive summary:' for anything other than the summary itself, or "
        "'Placement:' must not appear in the copy. Phrase-tags are the exception: "
        "they are real headings written for the specific story, never generic "
        "structural names.\n\n"

        "LINKS. Only ever hyperlink a URL that appears in the story block below, "
        "copied exactly. Never invent one. Never put a publication's name where "
        "a URL belongs, and never write a placeholder: '[text](Reuters)' and "
        "'[text](story-link-placeholder)' are both broken. Where a story carries "
        "a LINK WARNING, or has no usable URL, name the source in the prose and "
        "write NO markdown link at all, just plain text.\n\n"

        "BACKGROUND. Where a story block says THREAD: NEW, the reader is meeting "
        "this subject for the first time. Spend a clause or a sentence saying what "
        "the thing IS before saying what happened to it: what a law covers, what a "
        "body does, what a phrase means and where it comes from. A reader who has "
        "never encountered it should still follow the story. Where the block names "
        "a prior issue instead, do the opposite: assume the backstory and carry "
        "only the new development. An AITN still gets one paragraph, so buy the "
        "space by cutting figures rather than by cutting the explanation.\n\n"

        "SOURCING. Every fact must come from the supplied source text. Where a "
        "story has no source text, write only what the headline supports and do "
        "not add detail from memory.\n\n"

        "NO CLAIM MAY OUTRUN ITS SOURCE. If a sentence implies a fact, that fact "
        "has to be in the source text and stated in the copy. Writing that a firm "
        "is building a talent base 'even when manufacturing remains elsewhere' "
        "tells the reader the investment excludes manufacturing, which is a claim "
        "about what the money buys. Unless the source says what the money is for, "
        "you do not know that, so do not imply it. Where the source does say, put "
        "it in the copy: what the spend covers is usually the most useful fact in "
        "the story.\n\n"

        "AITN COPY DOES NOT ANALYSE. An AITN reports what happened and stops. "
        "Interpretation, significance, and 'this underlines how' framing are "
        "licensed only in a lead's Sound smarter. If an AITN's last sentence "
        "explains what a development means rather than what it was, cut it.\n\n"
        + selected
    )

    response = client.chat.completions.create(
        model=DRAFTING_MODEL,
        messages=[{"role": "user", "content": prompt + instruction}],
    )
    draft = response.choices[0].message.content or ""

    draft, style_changes = enforce_house_style(draft)
    if style_changes:
        print(f"  House style: applied {len(style_changes)} mechanical fix(es)")
        for change in style_changes:
            print(f"    - {change}")

    draft, stripped = sanitise_links(draft, collect_allowed_urls(grouped))
    if stripped:
        print(f"  WARNING: removed {len(stripped)} fabricated link(s) from the draft:")
        for url in stripped:
            print(f"    - {url[:100]}")
        draft += (
            "\n\n---\n\n[Editor's note from the pipeline: "
            f"{len(stripped)} invented hyperlink(s) were stripped from this draft. "
            "The text is intact but those claims need a real source before "
            "publication.]"
        )
    return draft
