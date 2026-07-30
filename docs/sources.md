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
