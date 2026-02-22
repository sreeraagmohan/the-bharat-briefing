# sources.py
"""
List of primary feeds / endpoints for Darpan.

For now we prioritise:
- Tier 1: key government / regulatory sources
- Tier 2: major national / business / digital outlets
"""

# === Tier 1: Government & regulators ===

GOVERNMENT_FEEDS = {
    # --- Core portals & govt-wide feeds ---
    "pib_press_releases": "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3&reg=3",
}

REGULATOR_FEEDS = {
    # Reserve Bank of India – press releases, speeches, etc.
    "rbi_feed_index": "https://rbi.org.in/Scripts/rss.aspx",

    # SEBI – master RSS containing PRs, circulars, orders
    "sebi_master": "https://www.sebi.gov.in/sebirss.xml",
}

# === Tier 2: National English dailies (papers of record) ===

NATIONAL_DAILIES_FEEDS = {
    # The Hindu – home feed (leading paper of record)
    "the_hindu": "https://www.thehindu.com/feeder/default.rss",

    # Hindustan Times – India section feed
    "hindustan_times": "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",

    # Indian Express – India section feed
    "indian_express_india": "https://indianexpress.com/section/india/feed/",

    # Times of India – India feed
    "times_of_india_india": "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms",

    # The Tribune
    "the_tribune": "https://publish.tribuneindia.com/newscategory/india/feed/",
}

# === Tier 2: Business & economy ===

BUSINESS_FEEDS = {
    # Business Standard – home page top stories
    "business_standard_index": "https://www.business-standard.com/rss/home_page_top_stories.rss",

    # Livemint – news feed
    "livemint_index": "https://www.livemint.com/rss/news",
}

# === Tier 2: Digital / TV portals ===

DIGITAL_MEDIA_FEEDS = {
    # NDTV – India news feed (confirmed live)
    "ndtv_index": "https://feeds.feedburner.com/ndtvnews-india-news",

    # India Today – India section
    "india_today_index": "https://www.indiatoday.in/rss/1206514",

    # The Wire  – BROKEN as of 2026-02: returns JS/HTML, not RSS
    # "the_wire_main": "https://thewire.in/feed",

    # Scroll.in – BROKEN as of 2026-02: returns HTML homepage, not RSS
    # "scroll_main": "https://scroll.in/feed",
}

# === Tier 2: International outlets with strong India coverage ===

INTERNATIONAL_FEEDS = {
    # BBC – India-specific feed (confirmed live)
    "bbc_india": "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml",

    # The Guardian – India section
    "guardian_india": "https://www.theguardian.com/world/india/rss",

    # The Economist – Asia feed (covers India regularly)
    "economist_asia": "https://www.economist.com/asia/rss.xml",

    # Reuters – no official RSS since Jun 2020.
    # Google News RSS scoped to reuters.com India stories, with query-level exclusions
    # to drop pure business/corporate stories (earnings, IPO, Sensex, Nifty, quarterly results).
    # Political economy (tariffs, trade policy, sanctions) passes through fine.
    "reuters_india": "https://news.google.com/rss/search?q=India+site:reuters.com+-earnings+-quarterly+-IPO+-Sensex+-Nifty&hl=en&gl=IN&ceid=IN:en",
}

# === Combined mapping of all feeds ===

ALL_FEEDS = {
    **GOVERNMENT_FEEDS,
    **REGULATOR_FEEDS,
    **NATIONAL_DAILIES_FEEDS,
    **BUSINESS_FEEDS,
    **DIGITAL_MEDIA_FEEDS,
    **INTERNATIONAL_FEEDS,
}

# === Weights per feed ===
# Higher = more editorial authority / exclusivity for India coverage.

FEED_WEIGHTS = {
    # Government & regulators – primary sources, highest signal
    "pib_press_releases": 2.0,
    "rbi_feed_index": 2.0,
    "sebi_master": 2.0,

    # National dailies
    "the_hindu": 1.8,
    "indian_express_india": 1.8,
    "times_of_india_india": 1.6,
    "hindustan_times": 1.5,
    "the_tribune": 1.3,

    # Business & economy
    "business_standard_index": 1.5,
    "livemint_index": 1.3,

    # Digital / TV portals
    "ndtv_index": 1.4,
    "india_today_index": 1.4,

    # International
    "reuters_india": 1.9,   # high: Reuters exclusives justify it; biz stories filtered below
    "bbc_india": 1.3,
    "guardian_india": 1.4,
    "economist_asia": 1.1,
}

# Map URL → weight for quick lookup in app.py
URL_TO_WEIGHT = {url: FEED_WEIGHTS.get(name, 1.0) for name, url in ALL_FEEDS.items()}
