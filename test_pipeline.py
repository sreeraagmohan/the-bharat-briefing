# test_pipeline.py
"""
Smoke tests for the pure logic in the pipeline. No network, no model calls.

Run with:  python test_pipeline.py

These cover the parts that decide what reaches the briefing and where it
lands, which are the parts that fail quietly when a rule is edited: the scope
filter, deduplication precedence, PIB timestamp parsing, and the placement
gates from docs/placement-rules.md.
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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
from drafting import sanitise_links, select_for_drafting
from house_style import enforce as enforce_house_style, expand_acronyms
from fetchers import (
    FetchReport,
    HINDI_HEADLINE_THRESHOLD,
    PARLIAMENTARY_REPLY_RE,
    RETRY_STATUSES,
    RETRY_TOTAL,
    _devanagari_share,
    _parse_mea_date,
    _parse_pib_timestamp,
    _status_error,
)
from sources import SOURCES
from ranker import (
    Scored,
    _apply_gates,
    _source_authority,
    apply_overrides,
    is_government_release,
    is_parliamentary_reply,
)
from rubric import MAX_AITN_DRAFTED, MAX_LEADS_DRAFTED, MAX_TOTAL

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


# ========= PIB language guard =========

def test_pib_language_guard():
    print("\nPIB language guard")
    # The Hindi edition of a release returns HTTP 200 with a full headline and
    # body, so nothing errors and only the script gives it away.
    hindi = "प्रधानमंत्री की रूस के राष्ट्रपति के साथ बैठक"
    english = "Meeting of Prime Minister with the President of the Russian Federation"
    check("Hindi headline is caught",
          _devanagari_share(hindi) > HINDI_HEADLINE_THRESHOLD, True)
    check("English headline passes",
          _devanagari_share(english) > HINDI_HEADLINE_THRESHOLD, False)
    # An English release quoting a scheme name in Devanagari must still pass,
    # which is why the test is a share and not the presence of a character.
    mixed = "Cabinet approves the प्रधानमंत्री आवास योजना extension for another five years"
    check("English headline quoting a Devanagari scheme name passes",
          _devanagari_share(mixed) > HINDI_HEADLINE_THRESHOLD, False)
    check("empty headline is not called Hindi", _devanagari_share(""), 0.0)
    check("digits and punctuation alone are not called Hindi",
          _devanagari_share("2026 -- 42%"), 0.0)


# ========= Retry policy =========

def test_retry_statuses():
    print("\nretry policy")
    # Six of seven sources ride news.google.com, so a transient 503 there takes
    # out most of an issue at once. It has to be retried.
    check("503 is retried", 503 in RETRY_STATUSES, True)
    check("429 is retried", 429 in RETRY_STATUSES, True)
    # A block is a settled answer. Retrying it only slows the run down.
    check("403 is not retried", 403 in RETRY_STATUSES, False)
    check("404 is not retried", 404 in RETRY_STATUSES, False)
    check("more than one attempt", RETRY_TOTAL >= 1, True)
    # The November 29 and December 6, 2026 logs said "HTTP 403 after 3 retries"
    # for The Guardian. 403 is not retried, and the message has to say so.
    blocked = _status_error(403)
    check("403 names the block", "blocked from this network" in blocked, True)
    check("403 does not claim the retries ran", "after" in blocked, False)
    check("503 names the retries", f"after {RETRY_TOTAL} retries" in _status_error(503), True)


# ========= MEA dates =========

def test_mea_date():
    print("\nMEA date parsing")
    # The mea.gov.in rebuild flipped these to day-first. The old month-first
    # pattern returned None for every row, so every release was dropped as
    # undated and MEA reported a quiet day instead of a broken parser.
    midnight_ist = datetime(2026, 8, 30, 18, 30, tzinfo=timezone.utc)
    check("day-first, the current format",
          _parse_mea_date("31 August, 2026"), midnight_ist)
    check("month-first, the old format",
          _parse_mea_date("August 31, 2026"), midnight_ist)
    check("no comma", _parse_mea_date("31 August 2026"), midnight_ist)
    check("no date returns None", _parse_mea_date("Press Releases"), None)
    check("empty returns None", _parse_mea_date(""), None)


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


def story_of(kinds, reply=False):
    """A Story whose only interesting property is its source kinds."""
    sources = []
    for kind in kinds:
        item = candidate("t", kind=kind)
        item["parliamentary_reply"] = reply
        sources.append(item)
    return Story(title="t", published=datetime.now(timezone.utc), sources=sources)


def test_government_release_floor():
    """
    A government release must announce a firm decision to keep an AITN slot,
    while outlet copy at the same deliverable is untouched. The first version
    of this gate used a model boolean and folded a real diplomatic story, so
    both halves are pinned here.
    """
    print("\ngovernment release deliverable floor")
    from rubric import GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR as FLOOR

    check("PIB-only counts as a government release",
          is_government_release(story_of(["primary_gov"])), True)
    check("regulator counts", is_government_release(story_of(["regulator"])), True)
    check("PIB corroborated by a newspaper does not",
          is_government_release(story_of(["primary_gov", "outlet"])), False)
    check("newspaper alone does not", is_government_release(story_of(["outlet"])), False)
    check("wire alone does not", is_government_release(story_of(["wire"])), False)

    # The two releases the editor questioned, and the one that should survive.
    check("promotional consolidation (deliverable 3) is below the floor",
          3 < FLOOR, True)
    check("parliamentary restatement (deliverable 5) is below the floor",
          5 < FLOOR, True)
    check("scheme approval (deliverable 7) clears the floor", 7 >= FLOOR, True)


def test_parliamentary_reply():
    """
    The 04 August 2026 failure: a written reply describing the Shipbuilding
    Financial Assistance Scheme, launched a year earlier, opened the issue at
    33 of 38. A reply can never lead, and it holds an AITN slot only where it
    names something announced on the day.
    """
    print("\nparliamentary written replies")

    check("PIB closing formula is detected",
          bool(PARLIAMENTARY_REPLY_RE.search(
              "This information was given by the Minister of State in a written "
              "reply in the Rajya Sabha today.")), True)
    check("an ordinary release is not a reply",
          bool(PARLIAMENTARY_REPLY_RE.search(
              "The Cabinet today approved the scheme.")), False)
    check("the flag reaches the story",
          is_parliamentary_reply(story_of(["primary_gov"], reply=True)), True)

    # The shipbuilding reply, scored exactly as it was on the night.
    shipbuilding = make_scored(deliverable=7, forward_significance=7,
                               audience_relevance=6, sound_smarter=6,
                               source_authority=4, novelty=3)
    _apply_gates(shipbuilding)
    check("it still scores into the lead band on arithmetic",
          shipbuilding.placement, "lead")
    apply_overrides(shipbuilding, {"announces_today": ""},
                    is_reply=True, is_government=True)
    check("a reply announcing nothing folds", shipbuilding.placement, "fold")
    check("the demotion is recorded", bool(shipbuilding.overrides_applied), True)

    # A reply cannot lead even when it does announce something, because the
    # deliverable belongs to the scheme rather than to the reply.
    with_news = make_scored(deliverable=7, forward_significance=7,
                            audience_relevance=6, sound_smarter=6,
                            source_authority=4, novelty=3)
    _apply_gates(with_news)
    apply_overrides(with_news, {"announces_today": "SBFAS guidelines notified"},
                    is_reply=True, is_government=True)
    check("a reply that does announce something is capped at AITN",
          with_news.placement, "aitn")
    check("what it announced is carried into the reason",
          "SBFAS guidelines notified" in with_news.reason, True)

    # A real announcement through the same PIB feed is untouched.
    cabinet = make_scored(deliverable=8, forward_significance=7,
                          audience_relevance=6, sound_smarter=5,
                          source_authority=4, novelty=3)
    _apply_gates(cabinet)
    apply_overrides(cabinet, {"announces_today": "Cabinet approves the scheme"},
                    is_reply=False, is_government=True)
    check("a Cabinet approval still leads", cabinet.placement, "lead")


def test_india_nexus():
    """
    Two stories that ran on 04 August 2026 with no mention of India: Iran
    seeking control of Hormuz, and the United States running down its missile
    stocks. Both cleared the old gate on second-order reasoning about crude
    and Gulf shipping.
    """
    print("\nIndia nexus")

    hormuz = make_scored(deliverable=3, forward_significance=6,
                         audience_relevance=5, sound_smarter=4,
                         source_authority=3, novelty=3)
    _apply_gates(hormuz)
    check("it scores into AITN on arithmetic", hormuz.placement, "aitn")
    apply_overrides(hormuz, {"india_nexus": False, "announces_today": ""})
    check("no India nexus skips", hormuz.placement, "skip")
    check("the demotion is recorded", bool(hormuz.overrides_applied), True)

    # India named in the event survives on the same numbers.
    tariffs = make_scored(deliverable=3, forward_significance=6,
                          audience_relevance=5, sound_smarter=4,
                          source_authority=3, novelty=3)
    _apply_gates(tariffs)
    apply_overrides(tariffs, {"india_nexus": True, "announces_today": ""})
    check("a story India is party to survives", tariffs.placement, "aitn")

    # A batch the model failed to score returns no judgement at all. That must
    # not read as "no nexus" and silently empty the issue.
    unscored = make_scored()
    _apply_gates(unscored)
    apply_overrides(unscored, {})
    check("an unscored story is not skipped for want of a nexus",
          unscored.placement, "lead")


def test_drafted_selection():
    """
    The ranked list in the email shows the stories that were drafted. Both
    lists come from select_for_drafting, so they cannot drift apart.
    """
    print("\ndrafted selection")
    grouped = {
        "lead": [make_scored() for _ in range(MAX_LEADS_DRAFTED + 6)],
        "aitn": [make_scored() for _ in range(MAX_AITN_DRAFTED + 4)],
        "fold": [make_scored()],
        "skip": [make_scored()],
    }
    drafted = select_for_drafting(grouped)
    check("leads are capped", len(drafted["lead"]), MAX_LEADS_DRAFTED)
    check("AITN is capped", len(drafted["aitn"]), MAX_AITN_DRAFTED)
    check("order is preserved", drafted["lead"][0] is grouped["lead"][0], True)
    check("fold is never drafted", "fold" in drafted, False)

    short = {"lead": [make_scored()], "aitn": []}
    check("a short day is not padded", len(select_for_drafting(short)["lead"]), 1)
    check("an empty placement stays empty",
          select_for_drafting(short)["aitn"], [])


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


def test_relay_fallback():
    """
    A publisher that blocks datacentre traffic reads fine here and 403s from
    CI, so the fallback can never be exercised on the machine it is written on.
    The fetch itself is stubbed and the routing is checked instead: direct is
    used whenever it works, the relay only when direct is unreadable, and the
    relay is never reached by a source that has not declared one.
    """
    print("\nrelay fallback routing")
    import fetchers

    meta = dict(SOURCES["indian_express_india"])
    check("The Indian Express declares a relay", bool(meta.get("relay_url")), True)
    check("its direct URL is the publisher's own",
          meta["url"].startswith("https://indianexpress.com"), True)

    guardian = SOURCES["guardian_india"]
    check("The Guardian declares a relay",
          "news.google.com" in guardian.get("relay_url", ""), True)
    check("the Guardian relay stays on the publisher",
          "site:theguardian.com" in guardian["relay_url"], True)
    check("the Guardian relay requires India in the headline",
          "intitle:India" in guardian["relay_url"], True)
    check("the Guardian direct URL remains the section feed",
          guardian["url"], "https://www.theguardian.com/world/india/rss")

    calls = []
    original = fetchers._read_feed

    def stub(direct_ok):
        def _read_feed(source_key, meta, cutoff, url, route, body_available):
            calls.append(url)
            report = FetchReport(source_key=source_key, display=meta["display"], route=route)
            readable = direct_ok or "news.google.com" in url
            if not readable:
                report.error = "feed parsed but returned zero entries (HTTP 403)"
                return [], report
            report.raw_count = report.count = 3
            report.ok = True
            return [candidate("t") for _ in range(3)], report
        return _read_feed

    cutoff = datetime(2026, 8, 4, tzinfo=timezone.utc)
    try:
        # Direct works: the relay must not be touched.
        fetchers._read_feed = stub(direct_ok=True)
        calls.clear()
        items, report = fetchers.fetch_rss("indian_express_india", meta, cutoff)
        check("direct feed is used when it works", len(calls), 1)
        check("the relay is not fetched", any("news.google" in u for u in calls), False)
        check("items come back", len(items), 3)

        # Direct 403s: fall back, and say so.
        fetchers._read_feed = stub(direct_ok=False)
        calls.clear()
        items, report = fetchers.fetch_rss("indian_express_india", meta, cutoff)
        check("direct is tried first", "indianexpress.com" in calls[0], True)
        check("the relay is tried second", "news.google.com" in calls[1], True)
        check("the fallback recovers items", len(items), 3)
        check("the source is no longer broken", report.broken, False)
        check("the report names the relay", "relay" in report.route.lower(), True)
        check("the report carries the direct failure", "403" in report.error, True)

        # A source with no relay stays broken rather than silently going quiet.
        no_relay = {k: v for k, v in meta.items() if k != "relay_url"}
        calls.clear()
        items, report = fetchers.fetch_rss("indian_express_india", no_relay, cutoff)
        check("a source without a relay is not rerouted", len(calls), 1)
        check("and it reports as broken", report.broken, True)
    finally:
        fetchers._read_feed = original


def test_relay_suffix():
    print("\nrelay headline suffix")
    from fetchers import _strip_relay_suffix as strip

    check("publisher suffix removed",
          strip("Six killed in Sri Lanka floods - The Hindu", "The Hindu"),
          "Six killed in Sri Lanka floods")
    # An entry with no upstream title arrives as the suffix alone. It must not
    # reach the scorer as a story called "The Hindu".
    check("a suffix-only headline is dropped", strip("- The Hindu", "The Hindu"), "")
    check("a direct headline is untouched",
          strip("Cabinet clears three chemical parks", "The Hindu"),
          "Cabinet clears three chemical parks")
    check("a hyphenated word is not treated as a suffix",
          strip("Supreme Court bars post-facto clearances", "The Hindu"),
          "Supreme Court bars post-facto clearances")


def test_relay_fallback_window():
    """The relay lags its publisher, so the fallback widens its own window."""
    print("\nrelay fallback window")
    import fetchers

    seen = {}
    original = fetchers._read_feed

    def _read_feed(source_key, meta, cutoff, url, route, body_available):
        seen[url] = (cutoff, body_available)
        report = FetchReport(source_key=source_key, display=meta["display"], route=route)
        if "news.google.com" not in url:
            report.error = "HTTP 403"
            return [], report
        report.raw_count = report.count = 1
        report.ok = True
        return [candidate("t")], report

    cutoff = datetime(2026, 8, 4, tzinfo=timezone.utc)
    meta = dict(SOURCES["indian_express_india"])
    try:
        fetchers._read_feed = _read_feed
        fetchers.fetch_rss("indian_express_india", meta, cutoff)
        direct_cutoff, _ = seen[meta["url"]]
        relay_cutoff, relay_body = seen[meta["relay_url"]]
        check("the direct feed uses the run's cutoff", direct_cutoff, cutoff)
        check("the relay reaches further back",
              (direct_cutoff - relay_cutoff).total_seconds() / 3600,
              fetchers.RELAY_FALLBACK_EXTRA_HOURS)
        check("the relay is not asked for body text", relay_body, False)
    finally:
        fetchers._read_feed = original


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


def test_weekend_lookback():
    print("\nweekend lookback")
    os.environ.setdefault("OPENAI_API_KEY", "sk-test")
    from app import LOOKBACK_HOURS, weekend_lookback_hours

    shanghai = ZoneInfo("Asia/Shanghai")

    sunday_evening = datetime(2026, 9, 6, 19, 0, tzinfo=shanghai)
    check(
        "Sunday 19:00 covers Friday 07:00 through now (60h)",
        weekend_lookback_hours(sunday_evening),
        60,
    )

    monday_issue = datetime(2026, 9, 7, 9, 0, tzinfo=shanghai)
    check(
        "Monday 09:00 covers Friday 07:00 through now (74h)",
        weekend_lookback_hours(monday_issue),
        74,
    )

    friday_evening = datetime(2026, 9, 4, 19, 0, tzinfo=shanghai)
    check(
        "Friday evening still floors at the daily window",
        weekend_lookback_hours(friday_evening),
        LOOKBACK_HOURS,
    )


if __name__ == "__main__":
    test_scope_filter()
    test_normalisation()
    test_secondary_format()
    test_relay_link()
    test_precedence()
    test_pib_timestamp()
    test_pib_language_guard()
    test_retry_statuses()
    test_mea_date()
    test_source_authority()
    test_gates()
    test_archive_trimming()
    test_issue_clauses()
    test_link_sanitiser()
    test_government_release_floor()
    test_parliamentary_reply()
    test_india_nexus()
    test_drafted_selection()
    test_relay_fallback()
    test_relay_suffix()
    test_relay_fallback_window()
    test_relevance_floor()
    test_house_style()
    test_rubric_totals()
    test_weekend_lookback()

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S)")
        for failure in FAILURES:
            print(f"  - {failure}")
        sys.exit(1)
    print("All checks passed.")
