# Source integration spec

Constraints for each source in the darpan-newsletter pipeline. These are known
behaviours, not guesses. Verify every feed URL live during implementation and print
sample items as proof before moving on.

---

## Reuters India

The awkward one. Reuters retired most public RSS feeds and the site sits behind bot
protection. A plain fetch of the India section will return a challenge page or an
empty body, and a scraper built on that assumption fails silently.

Try these in order and report which one actually resolved:

1. A Google News RSS query scoped to Reuters, using `site:reuters.com` plus India
   terms. Reliable, free, and returns headline, link, and timestamp.
2. The Reuters news sitemap XML, which lists recent article URLs with publication
   dates.
3. A paid news API, if the first two prove unreliable in practice.

Whatever resolves, expect headline and URL only. Full body text is not available.
The ranker must be able to score a Reuters candidate from a headline and a
timestamp alone, so it should not error out on a missing body field.

Reuters is corroboration, not the citation of record. Where a Reuters item and a
government release describe the same event, the government release is the primary
source.

## Press Information Bureau (PIB)

Two usable entry points:

- Ministry-wise RSS at `pib.gov.in/RssMain.aspx`, which takes ministry and language
  parameters.
- The dated all-releases listing page, which returns everything published on a
  given day.

**The listing only answers for an explicit posted date.** Its default view, which
is what a plain GET returns and what the day dropdown labels "All", reports
"Displaying 0 Press Releases / ***No Release Found***" and always has. Post each
IST date the lookback window covers. Verified live on September 1, 2026: "All"
and that day returned 0, while August 31 returned 53, August 30 returned 23, and
August 28 returned 45.

A run just after IST midnight needs yesterday's releases, and early in the IST day
today is legitimately empty, so a fetcher that asks only for today reports a
site-wide outage on a working site.

**Individual release pages redirect on first fetch unless the parameters are
right.** Implement a retry that tries, in order:

1. `pib.gov.in/PressReleasePage.aspx?PRID=[ID]&lang=1&reg=3`
2. `pib.gov.in/PressReleasePage.aspx?PRID=[ID]&reg=48&lang=2`

Only after both fail should a release be marked unreachable, and it must be logged
as unreachable rather than dropped. Skipping this retry is the single most likely
cause of a thin briefing.

**English must come first, and a lower-case `reg` is what selects it.** Variant 2
is PIB's Hindi view. It returns HTTP 200 with a full headline and body, so it
always wins when tried first and variant 1 is never reached: nothing errors and
the only symptom is a Devanagari briefing. The same trap sits on the RSS route,
where `RssMain.aspx?ModId=6&Lang=1&Regid=3` 302s to `Lang=2&reg=48` and serves
Hindi despite `Lang=1`. Appending `reg=3` in lower case gives a no-redirect
English feed.

**A PRID is language-specific, not a translation key.** The Hindi and English
feeds cite different PRIDs for the same release, so appending `lang=1` to a Hindi
PRID does not produce English text. An English briefing has to take its IDs from
an English route. Guard the parsed headline by Devanagari share rather than by
the presence of a single character, because English releases routinely quote a
scheme name in Devanagari.

The RSS route is a last resort only. It is capped at 20 releases with no
page-size parameter (`count`, `num`, and `PageSize` are all ignored) against the
listing's ~50, and it serves the current day alone, so it cannot stand in for a
backfill.

PIB is the authoritative standard for Indian government announcements. Prefer it
over any wire relay of the same announcement.

## Ministry of External Affairs (MEA)

**The site was rebuilt some time before September 1, 2026 and the old scrape no
longer works.** `press-releases.htm` now 301s to `/press-releases`, which renders
its chrome server-side and fetches the releases themselves from an endpoint. So
scraping the page HTML returns a valid 200 with no releases in it. That is the
worst shape a break can take: nothing errors, the run reports EMPTY rather than
BROKEN, and MEA silently contributes nothing.

Read the endpoint the page itself calls:

```
mea.gov.in/FrontEnd/FetchPublicationListingData
  ?publicationId=[ID]&KeywordName=&SortBy=new&page=1&PageSize=40
  &DateRange=&IsInternalMEA=false&PLngId=1
```

It answers a plain server-side GET with no token or session, and returns an HTML
fragment whose release links still carry `?dtl/`, so one selector spans both site
versions. `PageSize` is honoured; the default of 10 is too short for a 48 hour
window. `publicationId` comes from the site's own nav, where each section links as
`/<section>?<id>/<Name>`: press releases 51, speeches and statements 50,
bilateral documents 53, response to queries 69, media briefings 49.

**The rebuild also flipped the date format** from "August 31, 2026" to
"31 August, 2026", and the date sits in its own `span.date` inside a
`.pressRelesastBox` card. A month-first-only parser returns None for every row,
which drops every release as undated and reports a quiet day rather than a broken
parser. Accept both orders.

Individual release pages still fetch reliably at
`mea.gov.in/press-releases?dtl/[ID]/[slug]`.

Worth pulling alongside press releases: bilateral documents, joint statements, and
speech transcripts, since these are where deliverables from a visit actually
appear. A visit with no deliverable in the joint statement is an AITN, and this
feed is how the ranker can tell.

## Known blockers

These sources cannot be fetched directly. Do not build on them.

- Reuters article pages: paywalled and bot-protected. Use search fallback.
- Hindustan Times: blocks direct fetch.
- Livemint: blocks direct fetch.

Beehiiv archive pages fetch cleanly and are reliable for checking prior TBB
coverage.

## Sources that block only datacentre traffic

A separate failure from the blockers above, and the more dangerous one, because
it does not reproduce while you are working on it. These publishers serve their
feed normally to an ordinary connection and return HTTP 403 to a cloud runner,
so the source reads fine from a laptop and comes back broken from GitHub
Actions. Verified with identical headers on both sides: it is the network the
request comes from, not the request.

- `mea.gov.in`: every path. Handled by the bespoke MEA fetcher.
- `indianexpress.com`: the section feeds. Zero items from CI on 04 August 2026,
  which broke that issue; 200 items from a development machine the next day.
- `thehindu.com`: every feed path, behind a Cloudflare challenge. The exact
  reverse, and the reason this is a general mechanism rather than a patch for
  one source. It read directly at 60 items on the same CI run that Indian
  Express failed, and returns HTTP 403 from a machine where Indian Express
  works. There is no one network on which every source resolves.
- `theguardian.com`: every path, including the India RSS and `robots.txt`.
  Fastly answers a datacentre IP with HTTP 403 and a 9-byte `Forbidden`.
  The India feed read directly from GitHub Actions through the November 22,
  2026 weekend run (4 items that week, 5 on November 8, 1 on October 25) and
  returned HTTP 403 on November 29 and December 6, 2026, which failed both
  weekend runs. The runner already sends a browser user agent, so this is the
  network. The relay query has to require India in the headline (`intitle:`).
  `India site:theguardian.com` returns the whole paper.

The pattern for these is direct first, relay second. Give the source a
`relay_url` in the registry alongside its `url` and the generic RSS fetcher
tries the publisher directly, falling back to the Google News relay only when
the direct feed cannot be read at all. The run then works locally at full
quality and degrades in continuous integration rather than failing.

Never make the relay the only route while the direct feed works from somewhere.
A relay costs real quality: roughly half the item count, an indexing lag of a
day or more, no body text, and Google News redirect URLs that cannot be
resolved server-side and so make poor citations. The fallback widens its own
lookback window by 24 hours to cover the lag, and says in the source report
that it was used.

---

## Deduplication

Adding primary sources alongside wires means the same event arrives two or three
times: once as a PIB release, once as a Reuters writeup, once from an existing
source. Without merging, the ranked list fills with duplicates and the same story
occupies three lead slots.

Rules:

- Merge candidates describing the same event into one item carrying all source
  URLs.
- Mark the primary source as the citation. Precedence: PIB or MEA release, then
  gazette or regulatory filing, then court order, then wire, then everything else.
- Keep the wire link as corroboration on the merged item. The editor wants both.
- Match on a combination of entity overlap, date proximity, and headline
  similarity. Pure string matching will miss "Cabinet clears" against "India
  approves."
- When merging, take the earliest publication timestamp as the story's timestamp.
- Log every merge with both headlines, so a wrong merge is visible rather than
  silent.

Several angles on one event, for example three stories from one summit, count as
one candidate. Merge them before scoring, not after.

---

## Failure behaviour

The failure mode to design against is a job that runs, sends an email, and quietly
omits half the news.

- Every source reports its item count for the run.
- A source returning zero items raises a loud failure, in the log and in the email,
  rather than passing silently.
- **Retry transient HTTP before calling a source down.** Six of the registry's
  sources relay through `news.google.com`, which sheds load with a 503 for a few
  seconds at a time. With no retry, one blip takes out most of an issue at once:
  on September 1, 2026 the MEA relay, MEA bilateral, RBI, SEBI, Business Standard,
  and Reuters all reported "zero entries (HTTP 503)" from the same host, and every
  one of them read fine minutes later. Retry 429, 500, 502, 503, and 504 with
  backoff. Do not retry 401, 403, or 404: a block is a settled answer, and
  retrying it only slows the run.
- **Say which failure it was.** A non-200 that survived the retries is the host
  refusing us, and the status code says which kind, while a 200 carrying zero
  entries is a dead or moved URL. Reporting both as "returned zero entries" sends
  the next reader looking for an outage when the URL is simply wrong.
- **Count items, not responses.** Anything that increments a counter per HTTP 200
  rather than per item reports a healthy raw count for a page that parsed to
  nothing, which reads as EMPTY instead of BROKEN and suppresses the relay
  fallback. This is what hid the MEA rebuild.
- **A low-frequency source is not a broken one, and the reverse.** Check the
  newest item's date before treating an empty window as an integration failure:
  The Economist is a weekly, so it is legitimately outside a 24 hour window six
  nights in seven and reports EMPTY as designed, while India Today's feed
  1206514 looked equally quiet and was the fortnightly magazine feed configured
  in place of the news desk at `/rss/home`. One is expected, the other was a
  source contributing nothing for weeks.
- A `--dry-run` flag hits all sources, prints per-source counts and sample
  headlines, and sends nothing.
- Unreachable individual releases are logged with their URLs, not dropped.
