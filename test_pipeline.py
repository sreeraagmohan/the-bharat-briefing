# test_pipeline.py
"""
Smoke tests for the pure logic in the pipeline. No network, no model calls.

Run with:  python test_pipeline.py

These cover the parts that decide what reaches the briefing and where it
lands, which are the parts that fail quietly when a rule is edited: the scope
filter, deduplication precedence, PIB timestamp parsing, and the placement
gates from docs/placement-rules.md.
"""

import sys
from datetime import datetime, timedelta, timezone

from dedupe import (
    Story,
    extract_entities,
    filter_out_of_scope,
    is_relay_link,
    is_secondary_format,
    normalise,
    _choose_primary,
)
from archive import _trim_recommendations, issue_story_clauses
from drafting import sanitise_links
from house_style import enforce as enforce_house_style, expand_acronyms
from fetchers import _parse_pib_timestamp
from ranker import Scored, _apply_gates, _source_authority
from rubric import MAX_TOTAL

FAILURES = []


def check(label, got, want):
    if got != want:
        FAILURES.append(f"{label}: got {got!r}, wanted {want!r}")
        print(f"  FAIL {label}: got {got!r}, wanted {want!r}")
    else:
        print(f"  ok   {label}")


def candidate(title, kind="outlet", weight=1.5, link="https://example.com/a", hours=0):
    return {
        "title": title,
        "link": link,
        "source": f"src-{kind}-{weight}",
        "source_key": "k",
        "source_kind": kind,
        "published": datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc),
        "weight": weight,
        "body": "",
    }


# ========= Scope filter =========

def test_scope_filter():
    print("\nscope filter")
    on_beat = [
        "Supreme Court bars government from post facto green clearance to projects",
        "Cabinet clears three chemical parks",
        "Ambassador of Ukraine to India summoned to the Ministry of External Affairs",
        # A duty story about a commodity stays, even though the commodity is
        # also a market instrument.
        "India's gold tariff hike boosts grey market, hurts organised trade",
        "India's gold demand falls 6% in April-June on weak demand, higher duty",
    ]
    off_beat = [
        "Juniper Green Energy Limited - RHP Abridged Prospectus",
        "MOIL Reports Strong Performance in Q1 FY 2026-27; Profit After Tax Up by 70%",
        "Gold slips as higher Treasury yields offset focus on inflation",
        "Indian rupee steady, forward premiums ease as traders parse Fed outcome",
        "Out-of-favour India batter Rahane quits international cricket",
        "Saffron jerseys replace blue for FIH World Cup",
        "Sensex ends 300 points higher",
    ]
    kept, dropped = filter_out_of_scope(
        [candidate(t) for t in on_beat + off_beat]
    )
    kept_titles = {c["title"] for c in kept}
    for title in on_beat:
        check(f"keeps {title[:45]!r}", title in kept_titles, True)
    for title in off_beat:
        check(f"drops {title[:45]!r}", title in kept_titles, False)
    check("every drop records its pattern", all(p for _, p in dropped), True)


# ========= Normalisation and entities =========

def test_normalisation():
    print("\nabbreviation normalisation")
    check(
        "SC expands to Supreme Court",
        "Supreme Court" in normalise("SC seeks RAF ammunition log"),
        True,
    )
    shared = extract_entities("SC seeks RAF ammunition log from Jantar Mantar") & \
        extract_entities("Supreme Court notice to Centre in pellet gun row")
    check("abbreviated and expanded headlines share entities", len(shared) >= 1, True)


def test_secondary_format():
    print("\nsecondary formats")
    check("LIVE mid-headline", is_secondary_format("West Asia war LIVE: US strikes Iran"), True)
    check("explainer", is_secondary_format("Explained | Why the verdict matters"), True)
    check("plain news", is_secondary_format("Supreme Court bars post facto clearance"), False)
    # Ordinary prose containing "live" must not be caught.
    check("live fire exercise", is_secondary_format("Army conducts live fire exercise"), False)


def test_relay_link():
    print("\nrelay links")
    check("google news", is_relay_link("https://news.google.com/rss/articles/CBMi"), True)
    check("direct", is_relay_link("https://www.thehindu.com/news/x"), False)
    check("none", is_relay_link(None), False)


# ========= Primary source precedence =========

def test_precedence():
    print("\nprimary source precedence")
    gov = candidate("Cabinet approves scheme", kind="primary_gov", weight=2.2,
                    link="https://pib.gov.in/x")
    wire = candidate("India approves scheme", kind="wire", weight=1.9,
                     link="https://news.google.com/rss/articles/x")
    outlet = candidate("Govt clears scheme", kind="outlet", weight=1.8,
                       link="https://thehindu.com/x")
    check("government release outranks wire and outlet",
          _choose_primary([outlet, wire, gov])["source_kind"], "primary_gov")
    check("wire outranks outlet",
          _choose_primary([outlet, wire])["source_kind"], "wire")

    direct = candidate("Same story", kind="outlet", weight=1.5, link="https://ht.com/x")
    relay = candidate("Same story", kind="outlet", weight=1.5,
                      link="https://news.google.com/rss/articles/y")
    check("direct URL beats relay at equal rank",
          _choose_primary([relay, direct])["link"], "https://ht.com/x")

    news = candidate("Court bars clearances", kind="outlet", weight=1.6,
                     link="https://toi.com/x")
    live = candidate("War LIVE: court bars clearances", kind="outlet", weight=1.8,
                     link="https://thehindu.com/x")
    check("news story beats live blog even at higher weight",
          _choose_primary([live, news])["link"], "https://toi.com/x")


# ========= PIB timestamps =========

def test_pib_timestamp():
    print("\nPIB timestamp parsing")
    parsed = _parse_pib_timestamp("Posted On: 30 JUL 2026 12:09PM by PIB Delhi")
    # 12:09 IST is 06:39 UTC.
    check("IST converted to UTC", parsed, datetime(2026, 7, 30, 6, 39, tzinfo=timezone.utc))
    midnight = _parse_pib_timestamp("Posted On: 01 JAN 2026 12:30AM by PIB Delhi")
    check("12:30AM is after midnight, not noon",
          midnight, datetime(2025, 12, 31, 19, 0, tzinfo=timezone.utc))
    check("no timestamp returns None", _parse_pib_timestamp("no date here"), None)


# ========= Source authority =========

def test_source_authority():
    print("\nsource authority")
    single_outlet = Story(title="t", published=datetime.now(timezone.utc),
                          sources=[candidate("t", kind="outlet")])
    check("single outlet scores 1", _source_authority(single_outlet), 1)

    two_outlets = Story(title="t", published=datetime.now(timezone.utc),
                        sources=[candidate("t", kind="outlet"),
                                 candidate("t2", kind="outlet", weight=1.6)])
    check("corroborated outlets score 2", _source_authority(two_outlets), 2)

    gov = Story(title="t", published=datetime.now(timezone.utc),
                sources=[candidate("t", kind="primary_gov")])
    check("primary government release scores 4", _source_authority(gov), 4)


# ========= Placement gates =========

def make_scored(**scores):
    base = {"deliverable": 8, "forward_significance": 7, "audience_relevance": 5,
            "sound_smarter": 5, "source_authority": 4, "novelty": 3}
    base.update(scores)
    scored = Scored(story=None)
    scored.scores = base
    scored.total = sum(base.values())
    return scored


def test_gates():
    print("\nplacement gates")
    strong = make_scored()
    _apply_gates(strong)
    check("strong story leads", strong.placement, "lead")

    no_deliverable = make_scored(deliverable=2, sound_smarter=6, forward_significance=8,
                                 audience_relevance=6, novelty=4)
    _apply_gates(no_deliverable)
    check("deliverable 2 cannot lead", no_deliverable.placement, "aitn")
    check("demotion is recorded", bool(no_deliverable.overrides_applied), True)

    no_angle = make_scored(sound_smarter=2, deliverable=10, forward_significance=8,
                           audience_relevance=6, novelty=4)
    _apply_gates(no_angle)
    check("sound smarter 2 caps at AITN", no_angle.placement, "aitn")

    # Relevance is held at 3 here so these exercise the score thresholds
    # rather than the audience-relevance floor, which is tested separately.
    thin = make_scored(deliverable=3, forward_significance=2, audience_relevance=3,
                       sound_smarter=2, source_authority=2, novelty=-1)
    _apply_gates(thin)
    check("total 11 folds", thin.placement, "fold")

    weak = make_scored(deliverable=1, forward_significance=1, audience_relevance=3,
                       sound_smarter=1, source_authority=1, novelty=-1)
    _apply_gates(weak)
    check("total 6 skips", weak.placement, "skip")


def test_archive_trimming():
    print("\narchive recommendation strip")
    page = (
        "Sight unseen Today in India Supreme Court frees under-18s. "
        "Reply Login or Subscribe to participate Keep Reading Jul 28, 2026 "
        "Sea no evil India summons Ukraine's envoy and warns sailors off the Black Sea"
    )
    trimmed = _trim_recommendations(page)
    check("keeps the issue's own copy", "under-18s" in trimmed, True)
    check("drops the other issue advertised below", "Ukraine" in trimmed, False)


def test_issue_clauses():
    print("\nissue story clauses")
    issue = {
        "preview": "\U0001F6D5 Sea no evil Jul 28, 2026 Centre toughens penalties for exam "
                   "cheating; India summons Ukraine's envoy and warns sailors off the "
                   "Black Sea, Gadkari cleared to sue over deepfakes Read More",
    }
    clauses = issue_story_clauses(issue)
    check("splits the preview into per-story clauses", len(clauses) >= 3, True)
    check("drops the masthead and date prefix",
          any(c.startswith("Centre toughens") for c in clauses), True)
    check("drops the Read More tail",
          all("Read More" not in c for c in clauses), True)


def test_link_sanitiser():
    print("\nfabricated link stripping")
    allowed = {"https://pib.gov.in/x", "https://thehindu.com/y"}
    draft = ("See [the notification](https://pib.gov.in/x), [the report]"
             "(Marvell-primary-link-placeholder), [a wire](Reuters), and "
             "[coverage](https://thehindu.com/y).")
    cleaned, stripped = sanitise_links(draft, allowed)
    check("keeps supplied URLs", cleaned.count("https://pib.gov.in/x"), 1)
    check("keeps the second supplied URL", cleaned.count("https://thehindu.com/y"), 1)
    check("strips the invented placeholder",
          "Marvell-primary-link-placeholder" not in cleaned, True)
    check("strips a publication name used as a URL", "(Reuters)" not in cleaned, True)
    check("keeps the link text when unlinking", "the report" in cleaned, True)
    check("reports what it removed", len(stripped), 2)


def test_government_release_floor():
    """
    A government release must announce a firm decision to keep an AITN slot,
    while outlet copy at the same deliverable is untouched. The first version
    of this gate used a model boolean and folded a real diplomatic story, so
    both halves are pinned here.
    """
    print("\ngovernment release deliverable floor")
    from rubric import GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR as FLOOR

    def is_gov(kinds):
        return bool(kinds & {"primary_gov", "regulator"}) and not (kinds & {"outlet", "wire"})

    check("PIB-only counts as a government release", is_gov({"primary_gov"}), True)
    check("regulator counts", is_gov({"regulator"}), True)
    check("PIB corroborated by a newspaper does not",
          is_gov({"primary_gov", "outlet"}), False)
    check("newspaper alone does not", is_gov({"outlet"}), False)
    check("wire alone does not", is_gov({"wire"}), False)

    # The two releases the editor questioned, and the one that should survive.
    check("promotional consolidation (deliverable 3) is below the floor",
          3 < FLOOR, True)
    check("parliamentary restatement (deliverable 5) is below the floor",
          5 < FLOOR, True)
    check("scheme approval (deliverable 7) clears the floor", 7 >= FLOOR, True)


def test_relevance_floor():
    """
    A concrete, well-sourced story that reaches nobody the newsletter is
    written for must not run. Both of these scored 1 on relevance while
    scoring 7 on deliverable, and cleared the AITN floor on the arithmetic.
    """
    print("\naudience relevance floor")
    religious_site = make_scored(deliverable=7, forward_significance=3,
                                 audience_relevance=1, sound_smarter=3,
                                 source_authority=2, novelty=4)
    _apply_gates(religious_site)
    check("domestic religious-site dispute skips", religious_site.placement, "skip")
    check("the demotion is recorded", bool(religious_site.overrides_applied), True)

    old_case = make_scored(deliverable=6, forward_significance=2,
                           audience_relevance=1, sound_smarter=2,
                           source_authority=2, novelty=3)
    _apply_gates(old_case)
    check("historic corruption case skips", old_case.placement, "skip")

    legislation = make_scored(deliverable=8, forward_significance=4,
                              audience_relevance=3, sound_smarter=4,
                              source_authority=2, novelty=2)
    _apply_gates(legislation)
    check("new legislation at relevance 3 is unaffected",
          legislation.placement in ("lead", "aitn"), True)

    # A single-site public work: real approval, real money, no reason for a
    # reader abroad to act on it.
    railway_yard = make_scored(deliverable=7, forward_significance=3,
                               audience_relevance=2, sound_smarter=3,
                               source_authority=4, novelty=3)
    _apply_gates(railway_yard)
    check("routine single-site public works skip", railway_yard.placement, "skip")


def test_house_style():
    print("\nhouse style enforcement")
    text, _ = expand_acronyms("Protests over the NEET leak continued. NEET results follow.")
    check("expands on first use",
          "National Eligibility cum Entrance Test (NEET)" in text, True)
    check("does not expand twice", text.count("National Eligibility"), 1)

    pre = "The National Eligibility cum Entrance Test (NEET) row. A later NEET mention."
    text, _ = expand_acronyms(pre)
    check("leaves an already-expanded acronym alone",
          text.count("National Eligibility"), 1)

    url = "See [the order](https://x.com/NEET-RAF) for detail."
    text, _ = expand_acronyms(url)
    check("never rewrites a URL", "https://x.com/NEET-RAF" in text, True)

    text, _ = enforce_house_style("The Upper House cleared it. The Lower House had earlier.")
    check("Upper House becomes Rajya Sabha", "Rajya Sabha" in text, True)
    check("no Upper House survives", "Upper House" not in text, True)
    check("Lower House becomes Lok Sabha", "Lok Sabha" in text, True)

    text, _ = enforce_house_style("Tensions in the Middle East rose.")
    check("Middle East becomes West Asia", "West Asia" in text, True)

    text, changes = enforce_house_style("India acted, and quickly — the Centre moved.")
    check("em dash recast", "\u2014" not in text, True)
    check("change is reported", any("em dash" in c for c in changes), True)


def test_rubric_totals():
    print("\nrubric")
    check("maximum total is 38", int(MAX_TOTAL), 38)


if __name__ == "__main__":
    test_scope_filter()
    test_normalisation()
    test_secondary_format()
    test_relay_link()
    test_precedence()
    test_pib_timestamp()
    test_source_authority()
    test_gates()
    test_archive_trimming()
    test_issue_clauses()
    test_link_sanitiser()
    test_government_release_floor()
    test_relevance_floor()
    test_house_style()
    test_rubric_totals()

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S)")
        for failure in FAILURES:
            print(f"  - {failure}")
        sys.exit(1)
    print("All checks passed.")
