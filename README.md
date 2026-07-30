# The Bharat Briefing
### India's day: ranked and summarised.

This repository holds Darpan, the nightly pipeline behind
[The Bharat Briefing](https://thebharatbriefing.beehiiv.com), a daily
newsletter on Indian government policy, business, and geopolitics written for
foreign executives, investors, and diplomats.

Each night it fetches from government, regulatory, wire, and newspaper sources,
merges the same event across publications into a single story, scores every
story against an explicit editorial rubric, and emails contributors a draft
alongside the full ranked list, with a one-line reason for every decision
including the rejections.

## How it works

```
fetch  →  scope filter  →  deduplicate  →  select  →  rank  →  draft  →  email
```

**Fetch.** Eighteen sources. PIB, MEA, and Reuters each have a bespoke fetcher
because none of them can be read with a plain RSS call. Every source reports
its item count, and one that cannot be read at all is a loud failure in the
log, the email subject line, and a banner at the top of the email.

**Scope filter.** Drops what is off the beat: primary issuance, earnings, daily
market movement, sport, entertainment. Every drop is listed in the email with
the pattern that caught it, so an over-eager filter is visible rather than
silent.

**Deduplicate.** The same event arrives as a PIB release, a wire writeup, and
three newspaper stories. These merge into one story carrying every source URL,
with the citation of record chosen by precedence: government release, then
regulator, then wire, then outlet. Matching combines headline embeddings,
entity overlap, and date proximity, so "Cabinet clears" merges with "India
approves". Every merge is logged with both headlines.

**Rank.** Six dimensions from [`docs/placement-rules.md`](docs/placement-rules.md),
out of 38. The model judges the four that need judgement; source authority is
derived from the registry, and the gates, thresholds, and overrides are applied
in code. Every story gets a placement (lead, AITN, fold, skip), a total, and a
one-line reason naming the deciding factor.

**Draft.** Only the selected stories, only against
[`docs/editorial-prompt.md`](docs/editorial-prompt.md). The style guide never
touches selection: scoring stories against a style guide ranks them by how
enjoyable they are to write about rather than by how much they matter.

## Running it

```bash
pip install -r requirements.txt
```

Set `OPENAI_API_KEY`, `SMTP_USERNAME`, and `SMTP_PASSWORD` in `.env`.

```bash
python app.py                      # nightly run: rank, draft, email
python app.py --dry-run            # every source, counts and samples, sends nothing
python app.py --preview            # full run, prints the email instead of sending
python app.py --to me@example.com  # send to one address
python app.py --backfill 2026-07-28
python test_pipeline.py
```

Runs nightly from GitHub Actions at 19:00 Asia/Shanghai.

## Tuning

Weights, thresholds, gates, and the out-of-scope patterns all live in
[`rubric.py`](rubric.py). When the ranker's leads disagree with the editor's,
the fix belongs there or in `docs/placement-rules.md`, not in the ranking code.

Reference documents are in [`docs/`](docs/), and the source constraints that
are expensive to rediscover are recorded in [`CLAUDE.md`](CLAUDE.md).
