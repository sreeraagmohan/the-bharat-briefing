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
    "pib_press_releases": "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3",
    "pib_features": "https://pib.gov.in/RssMain.aspx?ModId=18&Lang=1&Regid=3",
    "national_services_portal_en": "https://services.india.gov.in/feed/index?ln=en",
    # Hindi version exists as well; you can enable later if you want vernacular coverage
    "national_services_portal_hi": "https://services.india.gov.in/feed/index?ln=hi",

    # --- Ministries / foreign affairs ---
    # MEA exposes multiple feeds (press releases, speeches, etc.) from this index page.
    # You may choose specific ones later.
    "mea_feed_index": "https://www.mea.gov.in/rss-feeds.htm",
}

REGULATOR_FEEDS = {
    # Reserve Bank of India – index of multiple RSS feeds (PRs, speeches, etc.)
    "rbi_feed_index": "https://rbi.org.in/Scripts/rss.aspx",

    # SEBI – master RSS containing PRs, circulars, orders
    "sebi_master": "https://www.sebi.gov.in/sebirss.xml",

    # IRDAI, CCI – start with press release pages (HTML)
    "irdai_press_releases_page": "https://irdai.gov.in/press-releases",
    "cci_press_releases_page": "https://www.cci.gov.in/antitrust/press-release",
}

# === Tier 2: National English dailies (papers of record) ===

NATIONAL_DAILIES_FEEDS = {
    # Hindustan Times – India section feed
    "hindustan_times": "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",

    # Indian Express – India section feed
    "indian_express_india": "https://indianexpress.com/section/india/feed/",

    # Times of India – India feed (narrower national desk scope)
    "times_of_india_india": "https://timesofindia.indiatimes.com/rssfeeds/1221656.cms",

    # Hindustan Times – RSS index (choose India-specific in next iteration if needed)
    "hindustan_times_index": "https://www.hindustantimes.com/rss",
}

# === Tier 2: Business & economy ===

BUSINESS_FEEDS = {
    # Business Standard – RSS feeds index
    "business_standard_index": "https://www.business-standard.com/rss-feeds/listing",

    # Livemint – RSS home + News + Politics/Policy
    "livemint_index": "https://www.livemint.com/rss",
    "livemint_news": "https://www.livemint.com/rss/newsRSS",
    "livemint_politics": "https://www.livemint.com/rss/politicsRSS",

    # Financial Express – RSS / syndication page with category feeds
    "financial_express_index": "https://www.financialexpress.com/about/rss/",
}

# === Tier 2: Digital / TV portals ===

DIGITAL_MEDIA_FEEDS = {
    # NDTV – full list of feeds (including India, latest, etc.)
    "ndtv_index": "https://www.ndtv.com/rss",

    # India Today – RSS directory (India / Nation / Economy etc. listed)
    "india_today_index": "https://www.indiatoday.in/rss",

    # The Wire – independent digital outlet, WordPress-based; main feed:
    "the_wire_main": "https://thewire.in/feed",

    # Scroll.in – WordPress-based; main site feed:
    "scroll_main": "https://scroll.in/feed",
}

# === Tier 2: International outlets with strong India coverage ===

INTERNATIONAL_FEEDS = {
    # BBC – India-specific feed
    "bbc_india": "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml",

    # The Economist – Asia feed (covers India regularly)
    "economist_asia": "https://www.economist.com/asia/rss.xml",

    # WSJ requires paywall; may return incomplete content. Prioritise India subpages later.
    "wsj_rss_index": "https://www.wsj.com/news/rss-news-and-feeds",

    # Financial Times – India page (HTML; scrape headlines later)
    "ft_india_page": "https://www.ft.com/india",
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

# === Weights per feed (B) ===

FEED_WEIGHTS = {
    # Government & regulators – highest signal
    "pib_press_releases": 2.0,
    "pib_features": 1.8,
    "national_services_portal_en": 1.5,
    "mea_feed_index": 1.8,
    "rbi_feed_index": 2.0,
    "sebi_master": 2.0,

    # National dailies – India / top / explained
    "the_hindu_india": 1.8,
    "the_hindu_front": 1.8,
    "indian_express_india": 1.8,
    "indian_express_top": 1.9,
    "indian_express_explained": 1.7,
    "times_of_india_india": 1.6,
    "hindustan_times_index": 1.4,

    # Business & economy
    "business_standard_index": 1.5,
    "livemint_index": 1.2,
    "livemint_news": 1.7,
    "livemint_politics": 1.7,
    "financial_express_index": 1.4,

    # Digital / TV portals
    "ndtv_index": 1.4,
    "india_today_index": 1.4,
    "the_wire_main": 1.4,
    "scroll_main": 1.4,

    # International – useful but slightly down-weighted
    "bbc_india": 1.3,
    "economist_asia": 1.1,
    "wsj_rss_index": 0.8,
    "ft_india_page": 0.8,
}

# Map URL -> weight for quick lookup in app.py
URL_TO_WEIGHT = {url: FEED_WEIGHTS.get(name, 1.0) for name, url in ALL_FEEDS.items()}