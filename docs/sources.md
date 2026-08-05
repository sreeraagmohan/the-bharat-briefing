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

**Individual release pages redirect on first fetch unless the parameters are
right.** Implement a retry that tries, in order:

1. `pib.gov.in/PressReleasePage.aspx?PRID=[ID]&reg=48&lang=2`
2. `pib.gov.in/PressReleasePage.aspx?PRID=[ID]&lang=1&reg=3`

Only after both fail should a release be marked unreachable, and it must be logged
as unreachable rather than dropped. Skipping this retry is the single most likely
cause of a thin briefing.

PIB is the authoritative standard for Indian government announcements. Prefer it
over any wire relay of the same announcement.

## Ministry of External Affairs (MEA)

The cleanest integration. Press releases sit at `mea.gov.in/press-releases.htm`,
the media centre carries an RSS feed, and individual release pages fetch reliably
at `mea.gov.in/press-releases?dtl/[ID]/[slug]`.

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
- A `--dry-run` flag hits all sources, prints per-source counts and sample
  headlines, and sends nothing.
- Unreachable individual releases are logged with their URLs, not dropped.
