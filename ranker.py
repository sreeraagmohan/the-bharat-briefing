# ranker.py
"""
Selection, scored against docs/placement-rules.md.

Division of labour, so that a disagreement is debuggable:

  The model judges only what needs judgement: deliverable concreteness,
  forward significance, audience relevance, sound smarter potential, and
  whether the thread is new against prior coverage. It also writes the reason
  line.

  Everything mechanical is computed in code from data we already hold: source
  authority comes from the source kind in the registry, and the gates,
  thresholds, and overrides are applied deterministically afterwards. A score
  the editor disputes can therefore be traced to either the rubric weights in
  rubric.py or to a single model judgement, never to both at once.

docs/editorial-prompt.md is deliberately not imported here. Scoring stories
against a style guide ranks them by how enjoyable they are to write about
rather than by how much they matter.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from archive import CoverageIndex, coverage_digest, days_since_covered
from dedupe import is_relay_link
from rubric import (
    ALREADY_PUBLISHED_DAYS,
    AUDIENCE_RELEVANCE_FLOOR,
    BELOW_RELEVANCE_FLOOR_PLACEMENT,
    ALREADY_PUBLISHED_PLACEMENT,
    DELIVERABLE_LEAD_CEILING,
    DIMENSIONS,
    AITN_ORDERING,
    LEAD_ORDERING,
    LEAD_REQUIREMENTS,
    LED_RECENTLY_DAYS,
    MAX_TOTAL,
    GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR,
    GOVERNMENT_RELEASE_BELOW_FLOOR_PLACEMENT,
    NO_NEXUS_PLACEMENT,
    NONBINDING_MOU_PLACEMENT,
    SINGLE_COMPANY_DISPUTE_PLACEMENT,
    PARLIAMENTARY_REPLY_MAX_PLACEMENT,
    PARLIAMENTARY_REPLY_NO_NEWS_PLACEMENT,
    PRIVATE_INVESTMENT_LEAD_FLOOR_USD_M,
    PRIVATE_INVESTMENT_MAX_PLACEMENT,
    PLACEMENT_THRESHOLDS,
    RANKING_BATCH_SIZE,
    RANKING_MODEL,
    REQUIRE_INDIA_NEXUS,
    SINGLE_OUTLET_AUTHORITY,
    SOUND_SMARTER_AITN_CEILING,
    SOURCE_AUTHORITY_BY_KIND,
    VERIFICATION_FLAG_CEILING,
)

PLACEMENT_ORDER = ["lead", "aitn", "fold", "skip"]
PLACEMENT_LABELS = {
    "lead": "Lead",
    "aitn": "Also in the News",
    "fold": "Fold",
    "skip": "Skip",
}


@dataclass
class Scored:
    """A story with its rubric scores, placement, and reason."""

    story: object                       # dedupe.Story
    scores: Dict[str, int] = field(default_factory=dict)
    total: int = 0
    placement: str = "skip"
    reason: str = ""
    verification_flag: bool = False
    overrides_applied: List[str] = field(default_factory=list)
    # None when TBB has not covered this thread inside the archive window,
    # otherwise the matching issue. Drives whether the draft establishes the
    # backstory or cross-references it.
    prior_coverage: Optional[Dict] = None

    @property
    def title(self) -> str:
        return self.story.title

    @property
    def canonical_url(self) -> str:
        if self.story.primary:
            return self.story.primary.get("link") or ""
        return ""


# ========= Prompt =========

SCORING_SYSTEM = """You score candidate stories for The Bharat Briefing (TBB), \
a daily newsletter on Indian government policy, business, and geopolitics read \
by foreign executives, investors, and diplomats.

You are doing SELECTION, not writing. Judge how much each story matters to that \
reader, never how enjoyable it would be to write about.

The governing question: does this tell a foreign executive, investor, or \
diplomat something that changes what they know or do, and could they not get it \
from a headline scan?

TBB'S BEAT, calibrated against the published archive. On the beat:
Parliament and legislation; diplomacy, summits, and envoys summoned; trade \
policy, tariffs, and free trade agreements; defence procurement, tests, and \
security operations; Cabinet decisions and notified policy; courts, tribunals, \
and regulators acting; industrial policy such as semiconductors, nuclear, \
energy, and fertiliser; connectivity and infrastructure with a cross-border \
read; political crises with governing consequences.

OFF the beat, and to be scored 0 or 1 on audience relevance so it lands in \
fold or skip: investor relations and primary issuance of any kind, company \
earnings and quarterly results, daily market, currency, and commodity \
movement, sport, entertainment, and human interest. A state-owned company \
posting quarterly profit is not a TBB story. A tariff on the commodity it \
sells is.

Three kinds of story look like policy and are not. Score them 0 or 1 on \
audience relevance:
  - ONE COMPANY'S OWN LEGAL OR REGULATORY DISPUTE, where the only party \
    affected is that company. A firm contesting how a regulator has framed a \
    probe against it is that firm's problem. It becomes a TBB story only when \
    the regulator sets a precedent binding on others, or the ruling itself \
    changes the rules.
  - A MEMORANDUM OF UNDERSTANDING WITH AN INDUSTRY BODY, association, or \
    chamber. These create a "framework for cooperation" and commit nobody to \
    anything. No money, no deadline, no obligation, no story.
  - A PROMOTIONAL RELEASE restating a scheme already running, however many \
    figures it carries. Ask what changed today. If the answer is nothing, the \
    deliverable is 0 to 2 whatever the numbers say.

THE HARD GATE. Before scoring, answer: what is the concrete deliverable? A date, \
a number, a signed document, a licence granted or refused, an instruction with a \
deadline, a tender awarded, an arrest, a ruling, a rate change. If the answer is \
only that people met, discussed, reviewed, explored, reaffirmed, pledged, or \
resolved to strengthen ties, there is no deliverable.

Score these dimensions independently.

1. deliverable (0 to 10) Deliverable concreteness.
   9-10: binding, dated, quantified outcome. Signed agreement with terms, rate
         decision, court ruling, contract awarded with a value, policy notified
         in the gazette.
   6-8:  firm decision with partial detail. Approval granted, timeline set,
         tender floated, sanctions imposed, appointment made.
   3-5:  commitment with soft edges. A memorandum of understanding, a target
         without a mechanism, an intention stated by a named official.
   1-2:  a meeting, a visit, a review, a statement of position.
   0:    process language only. Talks about talks, a committee constituted, a
         delegation departing.

   SCORE THE DOCUMENT, NOT THE SCHEME IT DESCRIBES. Where a release reports on
   something rather than deciding something, the deliverable belongs to the
   thing reported, not to the release, and the release scores 1 or 2. This is
   the single most common way a nothing-happened item scores like news: a
   minister's written reply to Parliament recites a scheme's outlay, its
   guidelines, its fund manager, and its approved sites, and every one of those
   was decided months earlier. The reply decided nothing, so it scores 1 or 2
   however large the numbers in it are. Ask what changed on the day of the
   document. If the answer is that a question was answered, that is a 1.

2. forward_significance (0 to 8) Does this change something the reader will meet
   again?
   7-8: alters the operating environment for a sector, corridor, or bilateral
        relationship.
   4-6: meaningful but contained. One firm, one state, one narrow policy.
   1-3: incremental. A known trajectory continuing on schedule.
   0:   no forward consequence.

3. audience_relevance (0 to 6) Weighted for executives, investors, and
   diplomats, NOT for a domestic Indian readership.

   THE TEST: picture a fund manager in Singapore or Hong Kong deciding where to
   put money in India, or a diplomat in Delhi briefing their capital. Does this
   change an allocation, a risk assessment, a market entry, or a negotiating
   position? If it only tells them something interesting about India, it fails
   the test. Interesting is not the same as relevant.

   5-6: directly touches foreign capital, market access, trade terms,
        regulatory exposure, defence procurement, or bilateral relations.
   3-4: indirect but real, e.g. a domestic reform with clear knock-on effects
        for investors.
   1-2: domestic political, religious, or legal interest with weak external
        read-through. This is where most Indian court news belongs. A dispute
        over a religious site, a corruption case against a former official, a
        state-level consumer regulation, and a party's internal quarrel all
        score here however prominent they are in the Indian press. They do not
        reach the reader in Singapore.

        ROUTINE PUBLIC WORKS BELONG HERE TOO. Individual railway, road, and
        civic projects are approved constantly and are announced with real
        money and real dates, which makes them look like news. A station yard
        remodelling, a traction upgrade on one section, a new platform, a
        highway stretch, a toilet block at a toll plaza: all score 1 or 2. They
        are the machinery of government working normally.

        Infrastructure earns a higher score only when it changes something
        beyond itself: a port or corridor that alters trade routes, a
        cross-border link, a project opened to foreign bidders or foreign
        finance, a first-of-its-kind technology, or a programme large enough to
        move a sector. Ask whether an investor abroad would act differently
        knowing this. For one station or one section, they would not.
   0:   purely domestic, of no consequence to this audience.

   A state election result matters only insofar as it changes policy direction
   or the Centre's arithmetic. Score it on that, not on drama. A court ruling
   matters when it changes the rules businesses operate under, not when it
   resolves one prominent case. New LEGISLATION is different from litigation:
   a Bill that passes changes the law for everyone, so score it on what the law
   now requires and who it exposes.

4. sound_smarter (0 to 6) Can TBB say something specific, non-obvious, and true
   only of this story?
   5-6: a clear analytical angle. A tension, a precedent, a reversal, a cost
        hidden in the detail.
   3-4: an angle exists but needs reporting to firm up.
   1-2: only generic framing available. Anything ending at "India
        multi-aligns", "India preserves optionality", or "this reflects growing
        ties" scores here.
   0:   nothing to say beyond the facts.

5. novelty (-6 to +4) Against the prior TBB coverage supplied below.
   +3 to +4: TBB has not touched this thread. Genuinely new.
   +1 to +2: known thread with a substantive new development.
   0:        known thread, minor update.
   -3 to -6: TBB covered this in the last seven days and nothing material has
             changed.

Also return:
   announces_today
                  A SHORT PHRASE naming the one thing this item announces for
                  the first time today, or an EMPTY STRING if it announces
                  nothing new. Do not answer with a summary of the item. Name
                  the new instrument, decision, appointment, date, or figure
                  and nothing else, for example "SBFAS guidelines notified" or
                  "SBI Ventures appointed fund manager".

                  This matters most for ministers' written replies to
                  Parliament. A reply recites a scheme that already exists.
                  Its outlay was set when the scheme was approved, its
                  guidelines were issued on the date the reply itself gives,
                  its clusters were approved at an earlier meeting. NONE of
                  that is announced today, so the honest answer for almost
                  every written reply is an empty string. Return a phrase only
                  where the reply states that something has been decided,
                  issued, appointed, or published NOW, on the day of the
                  reply. A figure you personally had not seen before is not a
                  new announcement. If you find yourself writing "discloses",
                  "reveals", or "provides details of", the answer is the empty
                  string.
   single_company_dispute
                  true if this is one company's own legal or regulatory
                  dispute and the only party affected is that company. False
                  where the outcome sets a precedent binding on others or
                  changes a rule.
   nonbinding_mou true if the deliverable is a memorandum of understanding or
                  "framework for cooperation" with an industry association,
                  chamber, or promotional body, carrying no money, deadline,
                  or obligation.
   private_investment_usd_m
                  if a private company is announcing an investment in India,
                  its value in USD millions as a number; otherwise 0. Convert
                  if the figure is given in rupees.
   india_nexus    true only if INDIA IS A PARTY TO WHAT HAPPENED. India, an
                  Indian ministry, regulator, or court, an Indian company,
                  Indian nationals, or Indian territory must appear in the
                  event itself: acting, being acted upon, signing, buying,
                  selling, being tariffed or sanctioned, or named in the
                  ruling, statement, or document being reported.

                  A CONSEQUENCE YOU CAN REASON YOUR WAY TO IS NOT A NEXUS.
                  This is the test that keeps failing, so apply it literally.
                  If establishing the India angle requires a chain such as
                  "this moves crude prices and India imports crude", "this
                  affects Gulf shipping and Indian cargo transits the Gulf",
                  "this happens where the Indian diaspora lives", or "this
                  affects a partner India buys weapons from", then India is
                  not in the story and the answer is FALSE. Almost every event
                  on earth has such a chain. India appearing in your reasoning
                  is not India appearing in the news.

                  FALSE, as worked examples: Iran seeking tighter control of
                  Hormuz shipping lanes. The United States running down its
                  long-range missile stocks. Two other countries negotiating
                  with each other. A foreign central bank moving rates. An
                  Australian regulator suing Telegram.

                  TRUE, as worked examples: India abstains at the United
                  Nations. Washington imposes tariffs on Indian goods. An
                  Indian-flagged or Indian-crewed vessel is struck. India
                  evacuates its nationals from the Gulf. A foreign court rules
                  against an Indian company. Tehran and New Delhi sign a
                  shipping agreement.

                  When there is no nexus, say so and score audience relevance 0.
   led_recently   true only if the supplied prior coverage shows TBB LED on this
                  same event within the last 7 days.
   unverifiable   true if the story rests on an unverifiable claim, for example
                  a figure from "a report" cited by one side, or an assertion
                  made in court.
   reason         ONE line naming the deciding factor. Name the actual fact that
                  decided it. Good: "no deliverable, ministers reviewed
                  cooperation only" or "PIB notification with dated tariff
                  schedule, no prior coverage". Bad: "scored 22" or "moderately
                  relevant". Never restate the score.

Some candidates carry no body text, only a headline and a timestamp. That is
normal for wire and relayed sources. Score them from the headline. Do not refuse
to score and do not penalise a story for a missing body; reflect thin sourcing
in the reason line instead.

Return STRICT JSON only:
{"results":[{"id":<int>,"deliverable":<int>,"forward_significance":<int>,
"audience_relevance":<int>,"sound_smarter":<int>,"novelty":<int>,
"announces_today":"<short phrase or empty string>",
"single_company_dispute":<bool>,
"nonbinding_mou":<bool>,"private_investment_usd_m":<number>,
"india_nexus":<bool>,"led_recently":<bool>,"unverifiable":<bool>,
"reason":"<one line>"}]}"""


def _render_story(index: int, story) -> str:
    lines = [f"### CANDIDATE {index}", f"Headline: {story.title}"]
    lines.append(f"Published: {story.published:%Y-%m-%d %H:%M UTC}")
    lines.append(
        "Reported by: "
        + ", ".join(f"{s['source']} ({s['source_kind']})" for s in story.sources)
    )
    if story.primary:
        lines.append(f"Primary source: {story.primary['source']} ({story.primary['source_kind']})")
    body = (story.best_body or "").strip()
    if body:
        lines.append(f"Body: {body[:1500]}")
    else:
        lines.append("Body: (none available: headline-only source)")
    if any(s.get("parliamentary_reply") for s in story.sources):
        lines.append(
            "NOTE: this is a minister's written reply to Parliament, tabled in "
            "answer to a question. It is an account of a scheme that already "
            "exists. Score deliverable on what the reply itself decided, which "
            "is normally nothing, and leave announces_today empty unless the "
            "reply says something was decided, issued, or appointed today."
        )
    if len(story.sources) > 1:
        others = [s["title"] for s in story.sources if s["title"] != story.title]
        if others:
            lines.append("Other headlines for the same event: " + " | ".join(others[:4]))
    return "\n".join(lines)


def _score_batch(stories: List, client, prior_digest: str) -> Dict[int, Dict]:
    payload = "\n\n".join(_render_story(i, s) for i, s in enumerate(stories))
    user = (
        f"PRIOR TBB COVERAGE (last issues, newest first):\n{prior_digest or '(none available)'}\n\n"
        f"CANDIDATES TO SCORE:\n\n{payload}\n\n"
        f"Return JSON for all {len(stories)} candidates, ids 0 to {len(stories) - 1}."
    )

    response = client.chat.completions.create(
        model=RANKING_MODEL,
        messages=[
            {"role": "system", "content": SCORING_SYSTEM},
            {"role": "user", "content": user},
        ],
        response_format={"type": "json_object"},
    )
    raw = response.choices[0].message.content or "{}"

    try:
        parsed = json.loads(raw)
    except ValueError:
        match = re.search(r"\{.*\}", raw, re.S)
        parsed = json.loads(match.group(0)) if match else {"results": []}

    return {int(r["id"]): r for r in parsed.get("results", []) if "id" in r}


def _source_authority(story) -> int:
    """
    Dimension 5, derived from the registry rather than judged by the model.
    A single outlet with no corroboration scores 1, not 2.
    """
    kinds = story.source_kinds
    best = max(
        (SOURCE_AUTHORITY_BY_KIND.get(kind, 0) for kind in kinds),
        default=0,
    )
    if best <= SOURCE_AUTHORITY_BY_KIND.get("outlet", 2) and len(story.sources) == 1:
        return SINGLE_OUTLET_AUTHORITY
    return best


def _clamp(name: str, value) -> int:
    low, high = DIMENSIONS[name]["range"]
    try:
        value = int(round(float(value)))
    except (TypeError, ValueError):
        value = low
    return max(low, min(high, value))


def _placement_for_total(total: int) -> str:
    for label, floor in PLACEMENT_THRESHOLDS:
        if floor is None or total >= floor:
            return label
    return "skip"


def _apply_gates(scored: Scored) -> None:
    """
    Gates and overrides from docs/placement-rules.md, applied after the
    arithmetic. Each one that fires is recorded so the demotion is visible.
    """
    scores = scored.scores
    placement = _placement_for_total(scored.total)

    # A story scoring at or below the ceiling on deliverable cannot lead.
    if placement == "lead" and scores["deliverable"] <= DELIVERABLE_LEAD_CEILING:
        placement = "aitn"
        scored.overrides_applied.append(
            f"deliverable {scores['deliverable']} at or below {DELIVERABLE_LEAD_CEILING}, cannot lead"
        )

    # Sound smarter at or below the ceiling caps at AITN even with a strong
    # deliverable. Hard news without an analytical close is what AITN is for.
    if placement == "lead" and scores["sound_smarter"] <= SOUND_SMARTER_AITN_CEILING:
        placement = "aitn"
        scored.overrides_applied.append(
            f"sound smarter {scores['sound_smarter']} at or below "
            f"{SOUND_SMARTER_AITN_CEILING}, capped at AITN"
        )

    # Explicit lead minimums.
    if placement == "lead":
        for dimension, minimum in LEAD_REQUIREMENTS.items():
            if scores.get(dimension, 0) < minimum:
                placement = "aitn"
                scored.overrides_applied.append(
                    f"{DIMENSIONS[dimension]['label'].lower()} {scores.get(dimension, 0)} "
                    f"below lead minimum {minimum}"
                )
                break

    # Audience relevance gates rather than merely scoring. A concrete,
    # well-sourced story that reaches nobody this newsletter is written for is
    # not a story for this newsletter.
    if scores.get("audience_relevance", 0) <= AUDIENCE_RELEVANCE_FLOOR:
        if placement in ("lead", "aitn", "fold"):
            scored.overrides_applied.append(
                f"audience relevance {scores.get('audience_relevance', 0)} at or "
                f"below the floor of {AUDIENCE_RELEVANCE_FLOOR}: does not reach "
                f"the executive, investor, or diplomat this briefing is written for"
            )
            placement = BELOW_RELEVANCE_FLOOR_PLACEMENT

    scored.placement = placement


def is_parliamentary_reply(story) -> bool:
    """True where any contributing source is a minister's written reply."""
    return any(s.get("parliamentary_reply") for s in story.sources)


def is_government_release(story) -> bool:
    """
    A release carried only by a government or regulator source. A PIB item a
    newspaper also ran is not one: an outlet picking it up is itself evidence
    that something happened.
    """
    kinds = story.source_kinds
    return bool(kinds & {"primary_gov", "regulator"}) and not (kinds & {"outlet", "wire"})


def apply_overrides(
    scored: Scored,
    judgement: Dict,
    *,
    is_reply: bool = False,
    is_government: bool = False,
) -> None:
    """
    The overrides that beat the score, applied after _apply_gates.

    Kept separate from rank() so each one can be exercised without a model
    call. Every override records why it fired, because a story that scores in
    one band and lands in another is otherwise impossible to debug from the
    nightly email.
    """
    # Override: a minister's written reply to Parliament. Unconditional, per
    # rubric.py: the reply is an account of a scheme already running, so the
    # concrete deliverable belongs to the scheme and not to the reply. It
    # cannot lead whatever it scored, and it keeps an AITN slot only if it
    # names something announced on the day.
    if is_reply:
        announced = (judgement.get("announces_today") or "").strip()
        if scored.placement == "lead":
            scored.placement = PARLIAMENTARY_REPLY_MAX_PLACEMENT
            scored.overrides_applied.append(
                "minister's written reply to Parliament, an account of an "
                "existing scheme rather than an announcement, cannot lead"
            )
        if not announced and scored.placement in ("lead", "aitn"):
            scored.placement = PARLIAMENTARY_REPLY_NO_NEWS_PLACEMENT
            scored.overrides_applied.append(
                "written reply announces nothing new, restates a scheme already "
                "running"
            )
        elif announced:
            scored.reason += f" [reply announces: {announced}]"

    # An AITN answers only what is genuinely new. A government release that
    # restates a framework already in force scores well on authority and
    # relevance while announcing nothing, so it has to clear a firm-decision
    # bar on the deliverable to keep a slot. Scoped to government and regulator
    # sources: newspaper copy about a soft but real development is not the
    # problem being solved.
    deliverable = scored.scores.get("deliverable", 0)
    if (
        is_government
        and scored.placement in ("lead", "aitn")
        and deliverable < GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR
    ):
        scored.placement = GOVERNMENT_RELEASE_BELOW_FLOOR_PLACEMENT
        scored.overrides_applied.append(
            f"government release with deliverable {deliverable}, below the "
            f"firm-decision floor of "
            f"{GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR}: restates existing "
            f"policy rather than announcing a decision"
        )

    # Override: a private investment leads only when it is big enough to move a
    # sector. Anything smaller belongs folded into the relevant policy piece.
    investment = judgement.get("private_investment_usd_m") or 0
    try:
        investment = float(investment)
    except (TypeError, ValueError):
        investment = 0.0
    if (
        scored.placement == "lead"
        and investment > 0
        and investment < PRIVATE_INVESTMENT_LEAD_FLOOR_USD_M
    ):
        scored.placement = PRIVATE_INVESTMENT_MAX_PLACEMENT
        scored.overrides_applied.append(
            f"private investment of USD {investment:.0f}m is below the "
            f"USD {PRIVATE_INVESTMENT_LEAD_FLOOR_USD_M}m lead floor, "
            f"fold into the relevant policy piece"
        )

    # Override: one company's own dispute, or a memorandum with an industry
    # body. Both read as policy and neither obliges anyone.
    if judgement.get("single_company_dispute"):
        scored.placement = SINGLE_COMPANY_DISPUTE_PLACEMENT
        scored.overrides_applied.append(
            "one company's own dispute, no precedent binding on others"
        )
    if judgement.get("nonbinding_mou"):
        scored.placement = NONBINDING_MOU_PLACEMENT
        scored.overrides_applied.append(
            "memorandum with an industry body, no money, deadline, or obligation"
        )

    # Override: no India nexus. TBB is a briefing on India, so a foreign story
    # runs only where India is a party to what happened. Applied after the
    # arithmetic so the score stays visible and the demotion is explicit.
    if REQUIRE_INDIA_NEXUS and judgement and not judgement.get("india_nexus", True):
        scored.placement = NO_NEXUS_PLACEMENT
        scored.overrides_applied.append(
            "India is not a party to this event, outside TBB's remit"
        )


def rank(
    stories: List,
    client,
    prior_issues: Optional[List[Dict]] = None,
    verbose: bool = True,
) -> List[Scored]:
    """
    Score every story, apply gates and overrides, and return them ordered by
    placement then by the rubric's lead ordering.
    """
    if not stories:
        return []

    prior_issues = prior_issues or []
    digest = coverage_digest(prior_issues)

    # Match every story against published coverage up front: two embedding
    # calls for the whole run rather than one per story.
    coverage_matches: Dict[str, Optional[Dict]] = {}
    if prior_issues:
        try:
            index = CoverageIndex(prior_issues, client)
            coverage_matches = index.match_all([s.title for s in stories])
            repeats = sum(1 for m in coverage_matches.values() if m)
            if verbose and repeats:
                print(f"  {repeats} story(ies) match coverage TBB already published")
        except Exception as exc:
            print(f"  WARNING: prior-coverage matching unavailable "
                  f"({type(exc).__name__}: {exc}); relying on the novelty score alone")

    results: List[Scored] = []

    for start in range(0, len(stories), RANKING_BATCH_SIZE):
        batch = stories[start:start + RANKING_BATCH_SIZE]
        if verbose:
            print(f"  scoring candidates {start + 1}-{start + len(batch)} of {len(stories)} ...")
        try:
            judgements = _score_batch(batch, client, digest)
        except Exception as exc:
            print(f"  WARNING: scoring batch failed ({type(exc).__name__}: {exc}); "
                  f"batch marked for manual review")
            judgements = {}

        for offset, story in enumerate(batch):
            judgement = judgements.get(offset, {})
            scored = Scored(story=story)

            scored.scores = {
                "deliverable": _clamp("deliverable", judgement.get("deliverable", 0)),
                "forward_significance": _clamp(
                    "forward_significance", judgement.get("forward_significance", 0)
                ),
                "audience_relevance": _clamp(
                    "audience_relevance", judgement.get("audience_relevance", 0)
                ),
                "sound_smarter": _clamp("sound_smarter", judgement.get("sound_smarter", 0)),
                "source_authority": _source_authority(story),
                "novelty": _clamp("novelty", judgement.get("novelty", 0)),
            }
            scored.total = sum(
                value * DIMENSIONS[name]["weight"] for name, value in scored.scores.items()
            )
            scored.total = int(round(scored.total))

            scored.reason = (judgement.get("reason") or "").strip()
            if not scored.reason:
                scored.reason = "not scored by the model, needs manual review"

            _apply_gates(scored)

            apply_overrides(
                scored,
                judgement,
                is_reply=is_parliamentary_reply(story),
                is_government=is_government_release(story),
            )

            # Override: TBB already published this. A relayed source can
            # surface a release days after the fact, and the model reading a
            # digest can miss that the story already ran. Matched semantically
            # against the published issues, so a repeat is caught even when it
            # is worded differently.
            prior = coverage_matches.get(story.title)
            scored.prior_coverage = prior
            if prior and prior["days_ago"] <= ALREADY_PUBLISHED_DAYS:
                scored.placement = ALREADY_PUBLISHED_PLACEMENT
                scored.overrides_applied.append(
                    f"already published in the {prior['published']} issue "
                    f"({prior['days_ago']}d ago, sim={prior['similarity']}): "
                    f"\"{prior['text'][:70]}\""
                )

            # Override: update, not a lead. If TBB led on this within the
            # window, it cannot lead again unless the new development would
            # itself clear the lead threshold on its own.
            if scored.placement == "lead" and judgement.get("led_recently"):
                led_days = days_since_covered(prior_issues, _lead_entity(story.title))
                if led_days is not None and led_days <= LED_RECENTLY_DAYS:
                    scored.placement = "aitn"
                    scored.overrides_applied.append(
                        f"TBB led on this within {LED_RECENTLY_DAYS} days, update not a lead"
                    )

            # Unverifiable claims stay out.
            if judgement.get("unverifiable"):
                scored.verification_flag = True
                scored.reason += " [claim attributed to one side, verify before drafting]"

            if scored.scores["source_authority"] <= VERIFICATION_FLAG_CEILING:
                scored.verification_flag = True

            results.append(scored)

    def order_key(scored: Scored):
        group = PLACEMENT_ORDER.index(scored.placement)
        if scored.placement == "lead":
            return (group, *[-scored.scores.get(k, 0) for k in LEAD_ORDERING], -scored.total)
        # AITN, fold, and skip read as a ranked list. AITN_ORDERING names the
        # keys; "total" is the score itself rather than a dimension.
        keys = [
            -(scored.total if k == "total" else scored.scores.get(k, 0))
            for k in AITN_ORDERING
        ]
        return (group, *keys, -scored.total)

    results.sort(key=order_key)
    return results


_ENTITY_RE = re.compile(r"\b[A-Z][A-Za-z]{3,}\b")


def _lead_entity(title: str) -> str:
    """Longest capitalised token in a headline, used as the recency probe."""
    tokens = _ENTITY_RE.findall(title or "")
    return max(tokens, key=len) if tokens else ""


def group_by_placement(results: List[Scored]) -> Dict[str, List[Scored]]:
    grouped: Dict[str, List[Scored]] = {p: [] for p in PLACEMENT_ORDER}
    for scored in results:
        grouped[scored.placement].append(scored)
    return grouped


def render_scorecard(scored: Scored) -> str:
    """One candidate, as the editor sees it in the nightly email."""
    parts = [f"{scored.title}"]
    if scored.canonical_url:
        parts.append(f"   {scored.canonical_url}")

    dims = "  ".join(
        f"{name.replace('_', ' ')}={scored.scores.get(name, 0)}" for name in DIMENSIONS
    )
    parts.append(f"   Score {scored.total}/{int(MAX_TOTAL)}  [{dims}]")
    parts.append(f"   Placement: {PLACEMENT_LABELS[scored.placement]}")
    parts.append(f"   Why: {scored.reason}")

    if scored.overrides_applied:
        for override in scored.overrides_applied:
            parts.append(f"   Override: {override}")
    if scored.verification_flag:
        parts.append("   ** VERIFY BEFORE DRAFTING: source authority is thin **")
    if is_relay_link(scored.canonical_url):
        parts.append(
            "   ** Citation is a Google News redirect. Find the publisher's own "
            "URL before this is hyperlinked in a published issue. **"
        )

    links = scored.story.all_links
    if len(links) > 1:
        parts.append("   Sources:")
        for link in links:
            marker = "PRIMARY" if link["primary"] else "corroboration"
            parts.append(f"     - [{marker}] {link['source']}: {link['url']}")

    for note in scored.story.merge_notes:
        parts.append(f"   Merged: [{note.merged_source}] {note.merged}")

    return "\n".join(parts)
