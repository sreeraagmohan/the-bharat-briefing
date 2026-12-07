# sources.py
"""
Source registry for Darpan.

Every source carries metadata the rest of the pipeline needs:

  kind    Used for deduplication precedence and for the source-authority
          dimension in docs/placement-rules.md. One of:
            primary_gov  PIB / MEA release, gazette notification
            regulator    RBI, SEBI and other statutory regulators
            wire         Reuters and other wires, via search relay
            outlet       Newspapers and digital outlets
  weight  Editorial authority for India coverage. Higher wins ties.
  fetcher Which fetcher in fetchers.py handles it. "rss" is the default
          feedparser path; anything else names a bespoke fetcher.

Live-verified on July 30, 2026. Findings that shaped this file:

  - PIB RSS carries title and link only, with no pubDate on any item. The
    dated listing page plus the individual release page supply the timestamp,
    so PIB runs through the bespoke fetcher rather than the RSS path.
  - mea.gov.in returns HTTP 403 to every path from every network tested,
    including two independent egress points. It is unusable server-side, so
    MEA is sourced through a Google News relay instead.
  - reuters.com returns HTTP 401 behind bot protection, as expected. The
    Google News relay is the working route.
  - rbi.org.in RSS, sebi.gov.in RSS, and business-standard.com RSS all
    returned zero items (empty feed, timeout, and HTTP 403 respectively).
    Each is replaced with a Google News relay and the dead URL is recorded
    below so nobody re-adds it.
"""

# === Tier 1: Government & regulators ===

GOVERNMENT_FEEDS = {
    # PIB English release listing. Handled by the bespoke PIB fetcher, which
    # reads the dated listing and then each release page for its timestamp.
    #
    # The listing only answers for an explicit posted date. Its default view,
    # which is what a plain GET of this URL returns and what the day dropdown
    # labels "All", reports "Displaying 0 Press Releases" and always has. The
    # fetcher therefore posts each IST date the lookback window covers rather
    # than reading the default view, which is what broke PIB on September 1,
    # 2026. Verified live that day: All and today returned 0 while August 31
    # returned 53, August 30 returned 23, and August 28 returned 45.
    #
    # PIB's English RSS is kept as a last resort if every date comes back
    # empty. It is capped at 20 releases and serves the current day only.
    "pib_press_releases": {
        "url": "https://www.pib.gov.in/allRel.aspx?reg=3&lang=1",
        "display": "Press Information Bureau",
        "kind": "primary_gov",
        "weight": 2.2,
        "fetcher": "pib",
    },
    # MEA press releases, joint statements, and bilateral documents.
    # Direct fetch is blocked (403), so this relays through Google News.
    # Headline, link, and timestamp only. No body text.
    "mea_releases": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=site:mea.gov.in&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "Ministry of External Affairs",
        "kind": "primary_gov",
        "weight": 2.2,
        "fetcher": "mea",
        "body_available": False,
        # Google News indexes this publisher with a lag, so a strict 24 hour
        # window reports a false failure on a normal day. Kept to 48: at 72
        # the relay re-imported a release TBB had already published two days
        # earlier, because the item's timestamp is the publisher's, not the
        # date it was indexed.
        "lookback_hours": 48,
    },
    # Joint statements and bilateral documents specifically. Deliverables from
    # a state visit appear here rather than in the press release.
    "mea_bilateral": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=site:mea.gov.in+(%22joint+statement%22+OR+%22bilateral%22+OR+%22MoU%22)"
            "&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "MEA bilateral documents",
        "kind": "primary_gov",
        "weight": 2.2,
        "fetcher": "rss",
        "body_available": False,
        # Google News indexes this publisher with a lag, so a strict 24 hour
        # window reports a false failure on a normal day. Kept to 48: at 72
        # the relay re-imported a release TBB had already published two days
        # earlier, because the item's timestamp is the publisher's, not the
        # date it was indexed.
        "lookback_hours": 48,
    },
}

REGULATOR_FEEDS = {
    # rbi.org.in/Scripts/rss.aspx returns HTTP 200 with zero items. Relayed.
    "rbi_press": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=site:rbi.org.in&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "Reserve Bank of India",
        "kind": "regulator",
        "weight": 2.0,
        "fetcher": "rss",
        "body_available": False,
        # Google News indexes this publisher with a lag, so a strict 24 hour
        # window reports a false failure on a normal day. Kept to 48: at 72
        # the relay re-imported a release TBB had already published two days
        # earlier, because the item's timestamp is the publisher's, not the
        # date it was indexed.
        "lookback_hours": 48,
    },
    # sebi.gov.in/sebirss.xml times out. Relayed.
    "sebi_press": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=site:sebi.gov.in+(circular+OR+%22adjudication+order%22+OR+penalty+OR+regulations)"
            "&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "SEBI",
        "kind": "regulator",
        "weight": 2.0,
        "fetcher": "rss",
        "body_available": False,
        # Google News indexes this publisher with a lag, so a strict 24 hour
        # window reports a false failure on a normal day. Kept to 48: at 72
        # the relay re-imported a release TBB had already published two days
        # earlier, because the item's timestamp is the publisher's, not the
        # date it was indexed.
        "lookback_hours": 48,
    },
}

# === Tier 2: National English dailies (papers of record) ===

NATIONAL_DAILIES_FEEDS = {
    # thehindu.com sits behind a Cloudflare challenge that fires on IP
    # reputation rather than on the shape of the request.
    #
    # This is the mirror image of the Indian Express failure, and the reason
    # both entries carry a relay rather than only the one that broke a run.
    # The GitHub Actions runner read this feed directly at 60 items on
    # August 4, 2026, supplying two of that issue's leads, while a development
    # machine got the "Just a moment..." interstitial as HTTP 403 on every
    # attempt the following day. Which network is the lucky one differs per
    # publisher, so neither route can be trusted on its own.
    #
    # No header set recovers it. Accept, User-Agent, a full navigation header
    # set, and a bare request were each tried and all return 403, as does every
    # other feed path on the domain. Direct first, relay when the challenge
    # fires. In CI, where direct works, the relay never runs.
    "the_hindu": {
        "url": "https://www.thehindu.com/feeder/default.rss",
        "relay_url": (
            "https://news.google.com/rss/search?"
            "q=site:thehindu.com&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "The Hindu",
        "kind": "outlet",
        "weight": 1.8,
        "fetcher": "rss",
    },
    "hindustan_times": {
        "url": "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",
        "display": "Hindustan Times",
        "kind": "outlet",
        "weight": 1.5,
        "fetcher": "rss",
    },
    # indianexpress.com serves this feed normally to an ordinary connection and
    # returns HTTP 403 to a datacentre IP, so it reads fine from a laptop and
    # broke the 04 August 2026 issue when the nightly job ran on a GitHub
    # Actions runner. Same shape as mea.gov.in.
    #
    # Direct is the better route and the relay is a fallback, not a
    # replacement: 200 items against 100, published the same day rather than
    # indexed a day or two late, and real article URLs rather than Google News
    # redirects that no server can resolve. Neither route carries body text.
    # This feed's summary and content elements are both present and both
    # empty on every item, so stories from here are headline-only whichever
    # way they arrive.
    "indian_express_india": {
        "url": "https://indianexpress.com/section/india/feed/",
        "relay_url": (
            "https://news.google.com/rss/search?"
            "q=site:indianexpress.com&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "The Indian Express",
        "kind": "outlet",
        "weight": 1.8,
        "fetcher": "rss",
    },
    "times_of_india_india": {
        "url": "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms",
        "display": "The Times of India",
        "kind": "outlet",
        "weight": 1.6,
        "fetcher": "rss",
    },
    "the_tribune": {
        "url": "https://publish.tribuneindia.com/newscategory/india/feed/",
        "display": "The Tribune",
        "kind": "outlet",
        "weight": 1.3,
        "fetcher": "rss",
    },
}

# === Tier 2: Business & economy ===

BUSINESS_FEEDS = {
    # business-standard.com RSS returns HTTP 403 to server fetches. Relayed.
    "business_standard": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=India+site:business-standard.com&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "Business Standard",
        "kind": "outlet",
        "weight": 1.5,
        "fetcher": "rss",
        "body_available": False,
    },
    "livemint_index": {
        "url": "https://www.livemint.com/rss/news",
        "display": "Livemint",
        "kind": "outlet",
        "weight": 1.3,
        "fetcher": "rss",
    },
}

# === Tier 2: Digital / TV portals ===

DIGITAL_MEDIA_FEEDS = {
    "ndtv_index": {
        "url": "https://feeds.feedburner.com/ndtvnews-india-news",
        "display": "NDTV",
        "kind": "outlet",
        "weight": 1.4,
        "fetcher": "rss",
    },
    # Feed id 1206514 is the India Today *magazine*, not its news desk. It was
    # reporting "reachable, but none of its 20 items fall inside the lookback
    # window" every night, which read as a quiet source and was actually a
    # fortnightly cover-story feed: on September 1, 2026 its newest item was
    # August 21, eleven days old. It had been contributing nothing for weeks.
    # /rss/home is the news feed: 131 items, current to the hour.
    "india_today_index": {
        "url": "https://www.indiatoday.in/rss/home",
        "display": "India Today",
        "kind": "outlet",
        "weight": 1.4,
        "fetcher": "rss",
    },
    # The Wire  - BROKEN as of 2026-02: returns JS/HTML, not RSS
    # "the_wire_main": "https://thewire.in/feed",
    # Scroll.in - BROKEN as of 2026-02: returns HTML homepage, not RSS
    # "scroll_main": "https://scroll.in/feed",
}

# === Tier 2: International outlets with strong India coverage ===

INTERNATIONAL_FEEDS = {
    "bbc_india": {
        "url": "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml",
        "display": "BBC",
        "kind": "outlet",
        "weight": 1.3,
        "fetcher": "rss",
    },
    # theguardian.com returns a 9-byte Fastly "Forbidden" to datacentre IPs.
    # The India feed read directly from GitHub Actions through the November 22,
    # 2026 weekend run, then HTTP 403 on November 29 and December 6, which
    # failed both of those runs. The same 403 reproduces from a datacentre
    # network against every path tried, including robots.txt. The URL is
    # unchanged. Direct stays first: on a network where the section feed
    # answers, it is 20 current India-desk items with body text.
    #
    # The relay has to require the place in the headline. A plain
    # `site:theguardian.com` search, and an `India site:theguardian.com`
    # search, both return the whole paper (Ukraine, the Premier League, UK
    # tax) inside one weekend window. `intitle:` keeps India-desk headlines.
    # Verified live on December 6, 2026: the query below returned the tiger
    # escape, the Lok Sabha delimitation bill, and the November 20 sentencing
    # story the November 22 issue had taken from the direct feed.
    "guardian_india": {
        "url": "https://www.theguardian.com/world/india/rss",
        "relay_url": (
            "https://news.google.com/rss/search?"
            "q=(intitle:India+OR+intitle:Indian+OR+intitle:Modi+OR+intitle:Delhi"
            "+OR+intitle:Mumbai+OR+intitle:Kashmir)+site:theguardian.com"
            "&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "The Guardian",
        "kind": "outlet",
        "weight": 1.4,
        "fetcher": "rss",
    },
    # The Economist is a weekly, so a 24 hour window excludes it six nights in
    # seven. That is the one genuinely quiet source in the registry rather than
    # a broken one: on September 1, 2026 the feed served 300 items and its
    # newest was August 30, correctly outside the window. Left on the standard
    # window deliberately. Widening it to the publication's own cadence is an
    # editorial call about repetition, not a fix, so an EMPTY report here is
    # expected and is not evidence of a broken integration.
    "economist_asia": {
        "url": "https://www.economist.com/asia/rss.xml",
        "display": "The Economist",
        "kind": "outlet",
        "weight": 1.1,
        "fetcher": "rss",
    },
    # Reuters retired public RSS and the site is bot-protected (HTTP 401).
    # Fallback order is documented in docs/sources.md: Google News relay
    # first, news sitemap second. The bespoke fetcher implements both.
    # Query-level exclusions drop pure corporate stories; political economy
    # (tariffs, trade policy, sanctions) passes through.
    "reuters_india": {
        "url": (
            "https://news.google.com/rss/search?"
            "q=India+site:reuters.com+-earnings+-quarterly+-IPO+-Sensex+-Nifty"
            "&hl=en&gl=IN&ceid=IN:en"
        ),
        "display": "Reuters",
        "kind": "wire",
        "weight": 1.9,
        "fetcher": "reuters",
        "body_available": False,
    },
}

# === Combined registry ===

SOURCES = {
    **GOVERNMENT_FEEDS,
    **REGULATOR_FEEDS,
    **NATIONAL_DAILIES_FEEDS,
    **BUSINESS_FEEDS,
    **DIGITAL_MEDIA_FEEDS,
    **INTERNATIONAL_FEEDS,
}

# Sources whose failure should not block the run but must still be reported.
# Everything is currently treated as required; nothing is allowed to fail quietly.
OPTIONAL_SOURCES: set = set()

# Deduplication precedence, strongest citation first. See docs/sources.md.
KIND_PRECEDENCE = ["primary_gov", "regulator", "wire", "outlet", "aggregator"]

# Source-authority scores feeding dimension 5 of docs/placement-rules.md.
KIND_AUTHORITY = {
    "primary_gov": 4,
    "regulator": 4,
    "wire": 3,
    "outlet": 2,
    "aggregator": 0,
}

# Endpoints verified dead. Kept so they are not reintroduced from memory.
KNOWN_DEAD_ENDPOINTS = {
    "https://rbi.org.in/Scripts/rss.aspx": "HTTP 200, zero items (2026-07-30)",
    "https://www.sebi.gov.in/sebirss.xml": "read timeout (2026-07-30)",
    "https://www.business-standard.com/rss/home_page_top_stories.rss": "HTTP 403 (2026-07-30)",
    "https://www.mea.gov.in/press-releases.htm": "HTTP 403 from all networks (2026-07-30)",
    "https://www.reuters.com/world/india/": "HTTP 401 bot protection (2026-07-30)",
    "https://thewire.in/feed": "returns HTML, not RSS (2026-02)",
    "https://scroll.in/feed": "returns HTML, not RSS (2026-02)",
    "https://www.indiatoday.in/rss/1206514": (
        "alive, but it is the fortnightly magazine feed, not news; newest item "
        "was 11 days old on 2026-09-01. Use /rss/home (2026-09-01)"
    ),
    "https://www.pib.gov.in/allRel.aspx?reg=3&lang=1 (plain GET, no date)": (
        "alive, but the default view and the day dropdown's 'All' both report "
        "zero releases. Post an explicit date to the same page (2026-09-01)"
    ),
}

# PIB and its RSS route are language-switched by a lower-case `reg` parameter,
# not by `Lang`. Recorded because the failure is silent: the Hindi page returns
# HTTP 200 with a full headline and body, so nothing errors, and a Devanagari
# briefing is the only symptom.
LANGUAGE_TRAP_ENDPOINTS = {
    "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3": (
        "302s to Lang=2&reg=48 and serves Hindi despite Lang=1. Append reg=3 "
        "(lower case) for a no-redirect English feed (2026-09-01)"
    ),
    "https://www.pib.gov.in/PressReleasePage.aspx?PRID=N&reg=48&lang=2": (
        "the Hindi edition of a release. A PRID is language-specific, so an "
        "English briefing must take its IDs from the English feed (2026-09-01)"
    ),
}

# === Backwards-compatible exports ===

ALL_FEEDS = {name: meta["url"] for name, meta in SOURCES.items()}
FEED_WEIGHTS = {name: meta["weight"] for name, meta in SOURCES.items()}
URL_TO_WEIGHT = {meta["url"]: meta["weight"] for meta in SOURCES.values()}
