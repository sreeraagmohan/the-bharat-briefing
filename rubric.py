# rubric.py
"""
Every weight, threshold, and gate from docs/placement-rules.md, in one place.

Tune the briefing here, not in ranker.py. docs/placement-rules.md says it
plainly: where the ranker disagrees with the editor, the fix is usually in the
rubric rather than in the code. Adjust these numbers, re-run the backfill, and
compare again.

This file governs SELECTION only. docs/editorial-prompt.md is the writing
guide and has no role here.
"""

# ========= Scoring dimensions =========
# Each entry: (minimum, maximum). Maximum total is 38.

DIMENSIONS = {
    "deliverable": {
        "label": "Deliverable concreteness",
        "range": (0, 10),
        "weight": 1.0,
    },
    "forward_significance": {
        "label": "Forward significance",
        "range": (0, 8),
        "weight": 1.0,
    },
    "audience_relevance": {
        "label": "Audience relevance",
        "range": (0, 6),
        "weight": 1.0,
    },
    "sound_smarter": {
        "label": "Sound smarter potential",
        "range": (0, 6),
        "weight": 1.0,
    },
    "source_authority": {
        "label": "Source authority",
        "range": (0, 4),
        "weight": 1.0,
    },
    "novelty": {
        "label": "Novelty against prior coverage",
        "range": (-6, 4),
        "weight": 1.0,
    },
}

MAX_TOTAL = sum(d["range"][1] * d["weight"] for d in DIMENSIONS.values())  # 38

# ========= Placement thresholds =========
# Checked highest first.

PLACEMENT_THRESHOLDS = [
    ("lead", 26),
    ("aitn", 14),
    ("fold", 8),
    ("skip", None),   # anything below the fold floor
]

# ========= Hard gates =========

# A lead additionally requires these minimums, whatever the total.
LEAD_REQUIREMENTS = {
    "deliverable": 6,
    "sound_smarter": 3,
}

# A story scoring at or below this on deliverable concreteness cannot lead.
DELIVERABLE_LEAD_CEILING = 2

# A story scoring at or below this on sound smarter is capped at AITN, even
# when the deliverable is strong. Hard news without an analytical close is
# exactly what AITN is for.
SOUND_SMARTER_AITN_CEILING = 2

# Source authority at or below this sets the verification flag.
VERIFICATION_FLAG_CEILING = 1

# Audience relevance is the whole point of this briefing, so it gates rather
# than merely contributing points. A story scoring at or below this reaches
# nobody the newsletter is written for, and the other dimensions carry it
# anyway: a Supreme Court order is a 7 on deliverable and a 4 on source
# authority whether or not the case matters abroad, which is how a dispute
# over a religious site and a posthumous ruling in an old corruption case both
# cleared the AITN floor while scoring 1 on relevance.
#
# Per docs/placement-rules.md, 1 and below is "domestic political, religious,
# or legal interest with weak external read-through", which is by definition
# not a story for a reader allocating capital from Singapore.
# Set to 2, which drops the whole "weak external read-through" band rather than
# only its bottom half. At 1 the floor still let through a traction upgrade on
# one railway section and a station yard remodelling, both of which score 2:
# real approvals, real money, and no reason for anyone abroad to act on them.
#
# What this now excludes, so the cost of the setting is explicit: domestic
# political rows, religious-site litigation, corruption cases against former
# officials, state-level consumer rules, and single-site public works. What it
# keeps: anything the model rates 3 or above, meaning "indirect but real", such
# as a domestic reform with knock-on effects for investors.
#
# Drop this back to 1 to widen the briefing again.
AUDIENCE_RELEVANCE_FLOOR = 2
BELOW_RELEVANCE_FLOOR_PLACEMENT = "skip"

# ========= Government releases that announce nothing =========
# docs/editorial-prompt.md: "An AITN answers only what is genuinely new."
#
# The failure this fixes: a PIB note consolidating an existing legal framework
# scored 23 and topped the AITN column while its own reason line read
# "announces no new law, rule, or binding mandate", with a parliamentary answer
# restating the 2024 electricity plan directly below it. A dense government
# release scores well on authority and relevance whether or not anything
# happened.
#
# The first attempt at this asked the model for a new_disclosure boolean and
# folded anything it marked false. That was worse. The boolean flipped between
# runs on identical input, the two offending releases survived by way of
# "discloses 2032 grid targets", and a genuine diplomatic story was folded
# instead. A judgement that unstable cannot carry a gate.
#
# So the gate uses a dimension already scored, and applies only to government
# and regulator releases, which is where the failure lives. Wire and newspaper
# copy is untouched, so a soft but real diplomatic story is unaffected.
#
# Under docs/placement-rules.md a 6 is "a firm decision announced with partial
# detail" while 5 and below is "a commitment with soft edges" or less. A
# government release has to clear that bar to earn a slot: a gazette
# notification, court order, rate decision, or Cabinet approval all score 6 or
# above, while a promotional consolidation does not.
GOVERNMENT_RELEASE_AITN_DELIVERABLE_FLOOR = 6
GOVERNMENT_RELEASE_BELOW_FLOOR_PLACEMENT = "fold"

# ========= Parliamentary written answers =========
# PIB carries ministers' written replies to Parliament through the same feed as
# real announcements. They read as substantial because they are dense with
# figures, but a reply is an account of a scheme already running, not an
# announcement. Nothing happens on the day a reply is tabled.
#
# The failure this fixes: a reply describing the Shipbuilding Financial
# Assistance Scheme, launched a year earlier, with guidelines issued in
# December 2025 and fund-manager appointment in February 2026, opened the
# 04 August 2026 issue at 33 of 38. Every figure in it was already public.
#
# The previous version of this gate was conditional: a reply could lead as long
# as the model set new_disclosure true. That boolean was the wrong question. A
# reply is dense with figures the model has not personally seen before, so it
# reads them as disclosures and answers true almost every time.
#
# So the cap is now unconditional. A written reply can never lead, whatever it
# scores, because the concrete deliverable belongs to the scheme it describes
# and not to the reply. To keep even an AITN slot the reply has to announce
# something itself: a decision taken, an instrument issued, or a figure
# published for the first time on the day of the reply. The model is asked to
# NAME that thing rather than to answer yes or no, and an unnamed one folds.
# Naming is a far more stable judgement than a boolean: there is either a
# sentence to quote or there is not.

PARLIAMENTARY_REPLY_MAX_PLACEMENT = "aitn"
PARLIAMENTARY_REPLY_NO_NEWS_PLACEMENT = "fold"

# ========= Private investment =========
# A company announcing an India investment is a story only when the number is
# big enough to move a sector. Below the threshold it belongs folded into the
# relevant policy piece, for example a chip investment inside the Semicon India
# brief, rather than standing on its own.

PRIVATE_INVESTMENT_LEAD_FLOOR_USD_M = 500
PRIVATE_INVESTMENT_MAX_PLACEMENT = "aitn"

# ========= Stories that look like policy and are not =========
# Two categories that scored into AITN on merit and should not have.
#
#   A company contesting how a regulator framed a probe against it is that
#   company's problem, not a policy development, unless the outcome binds
#   anyone else.
#
#   A memorandum of understanding with an industry association creates a
#   "framework for cooperation" and commits nobody to anything.

SINGLE_COMPANY_DISPUTE_PLACEMENT = "skip"
NONBINDING_MOU_PLACEMENT = "skip"

# ========= India nexus =========
# TBB is a briefing on India. A foreign story runs only where India is a party
# to what happened.
#
# The test used to be "a concrete consequence for India", illustrated with US
# strikes on Iran mattering through crude, shipping, and the Gulf diaspora.
# That illustration swallowed the rule. Almost any event abroad has a chain of
# reasoning ending at India, so the model found one every time: "Iran seeks
# tighter control of Hormuz shipping lanes" and "the US has used virtually all
# its long-range missiles" both cleared the gate on the 04 August 2026 issue,
# on crude flows and Gulf shipping respectively, and neither mentions India.
#
# The test is now participation rather than consequence. India, an Indian
# institution, an Indian company, Indian nationals, or Indian territory has to
# appear in the event itself, not in the reasoning about it. This deliberately
# excludes the wider West Asia war, oil-price moves, and foreign defence
# stocks, none of which are India stories until India acts or is acted upon.
#
# This is a judgement, so the model makes it and the gate is applied here. A
# story with no India nexus is skipped whatever it scored.

REQUIRE_INDIA_NEXUS = True
NO_NEXUS_PLACEMENT = "skip"

# ========= Overrides that beat the score =========

# Deterministic prior-coverage guard, independent of the model's novelty score.
# A relayed source can surface a release days after publication, and the model
# reading a digest may not spot that TBB already ran it. The match itself is
# semantic; its threshold lives in archive.COVERAGE_MATCH_THRESHOLD, because
# it is a property of the embedding space rather than an editorial weight.

# Inside this many days, an already-published story is demoted outright rather
# than merely penalised on novelty.
ALREADY_PUBLISHED_DAYS = 7
ALREADY_PUBLISHED_PLACEMENT = "skip"

# If TBB led on this event within this many days, today's piece cannot lead
# again unless the new development would itself clear the lead threshold.
LED_RECENTLY_DAYS = 7

# Novelty is scored against this many days of published issues.
PRIOR_COVERAGE_DAYS = 14

# Deduction applied when TBB covered the thread inside the novelty window with
# nothing material added since.
STALE_COVERAGE_PENALTY = -4

# ========= Source authority, derived deterministically =========
# docs/placement-rules.md dimension 5. The source kind is known from the
# registry, so this is looked up rather than guessed by the model.

SOURCE_AUTHORITY_BY_KIND = {
    "primary_gov": 4,   # PIB release, MEA statement, gazette notification
    "regulator": 4,     # RBI, SEBI, other statutory filings
    "wire": 3,          # reputable wire, no primary document located
    "outlet": 2,        # established outlet reporting
    "aggregator": 0,
}

# A single outlet with no corroboration scores 1, not 2.
SINGLE_OUTLET_AUTHORITY = 1

# ========= Out of scope =========
# TBB is a policy and geopolitics briefing, not a markets letter. Calibrated
# against the published archive: the issues run Parliament and legislation,
# diplomacy, trade policy, defence and security, Cabinet decisions, courts and
# regulators, and industrial policy. They do not run investor relations.
#
# These patterns drop a candidate before it reaches the scorer. Keep them
# narrow and unambiguous. Anything debatable belongs in the ranking prompt,
# where the model can weigh it, rather than here where it disappears silently.
# Every drop is logged and appears in the nightly email.

OUT_OF_SCOPE_PATTERNS = [
    # Primary issuance and investor-relations paperwork
    r"\b(DRHP|RHP)\b",
    r"\babridged prospectus\b",
    r"\bdraft red herring\b",
    r"\bred herring prospectus\b",
    r"\bprospectus\b",
    r"\banchor (?:book|investors?)\b",
    r"\bIPO\b.*\b(?:subscri|allot|list|price band|GMP)",
    r"\b(?:price band|grey market premium|GMP)\b",
    # Routine earnings reporting
    r"\bQ[1-4]\s*(?:FY)?\s*(?:20)?\d{2}\b.*\b(?:result|profit|revenue|earnings)",
    r"\b(?:net profit|profit after tax|PAT)\b.*\b(?:up|down|rises?|falls?|jumps?)\b",
    r"\bquarterly (?:results|earnings)\b",
    r"\bearnings call\b",
    # Daily market movement. Kept to the price-tick vocabulary on purpose: a
    # duty or tariff story about the same commodity is on the beat, so "gold
    # demand falls after a duty rise" must survive while "gold slips as yields
    # firm" does not.
    r"\b(?:Sensex|Nifty)\b",
    r"\b(?:rupee|dollar|gold|silver|crude|bullion)\b.*\b(?:steady|slips?|firms?|eases?|recovers?|ticks? (?:up|down)|little changed|flat)\b",
    r"\btraders? (?:parse|await|eye)\b",
    r"\bforward premiums?\b",
    r"\bshares? (?:rise|fall|jump|slump|surge|tumble)\b",
    r"\bstocks? to watch\b",
    r"\bmarket (?:wrap|close|open)\b",
    # Sport
    r"\b(?:cricket|batter|batsman|bowler|wicket|Test series|ODI|T20|IPL)\b",
    r"\b(?:hockey|football|badminton|Olympics?|Commonwealth Games|World Cup)\b",
    r"\b(?:wins?|clinch(?:es)?|bags?) (?:gold|silver|bronze)\b",
    # Entertainment and lifestyle
    r"\b(?:Bollywood|box office|film review|web series|actor|actress)\b",
    r"\bhoroscope|astrology\b",
]

# ========= Candidate selection, before scoring =========
# Everything inside the lookback window is scored. There is no pre-scoring cap.
#
# There used to be one, and it lost a story. A Supreme Court ruling banning
# post-facto environmental clearances ranked 334th of 375 on the pre-scoring
# prior and never reached the model, having led the briefing the day before.
# The mechanism: the prior rewarded corroboration, so when four of the five
# outlets that ran the ruling rotated it out of their feeds and only one was
# left holding it, the story lost 12 points overnight and fell off the list.
#
# The arithmetic made this structural rather than unlucky. A single-newspaper
# story could reach at most 3.5 on that prior, while the cutoff sat at 4.02 and
# the Press Information Bureau, publishing sixty releases a day at the highest
# weight, took 24 of the 55 slots. A story only one newspaper still carried
# could not be scored however much it mattered.
#
# So the cap is gone: a story that a cheap heuristic ranks low is exactly the
# story a heuristic should not be deciding about. Cost is controlled by the
# scope filter, which runs first, and by the batch size below.
#
# Setting a number here reinstates the cap. Whatever it cuts is reported in the
# nightly email, so the loss is visible rather than silent.
MAX_STORIES_SCORED = None

# Only consulted when MAX_STORIES_SCORED is set.
RESERVED_PRIMARY_SLOTS = 15
CORROBORATION_WEIGHT = 3.0    # per additional distinct outlet carrying the story
AUTHORITY_WEIGHT = 1.0        # per point of source weight
RECENCY_WEIGHT = 2.0          # decays across the lookback window

# ========= Output shaping =========

# How many stories to carry into the drafting step. Anything that clears a
# threshold beyond these caps is listed in the nightly email under SELECTED BUT
# NOT DRAFTED, so raising or lowering them is visible in the next issue.
MAX_LEADS_DRAFTED = 5
MAX_AITN_DRAFTED = 8

# Leads are ranked against each other by these keys in order, per
# docs/placement-rules.md: "Rank leads against each other by forward
# significance first, then by audience relevance."
LEAD_ORDERING = ["forward_significance", "audience_relevance"]

# That rule is about leads only, and applying it to AITN made the order look
# arbitrary: a 20-point item sat above a 23-point one.
#
# Ordering AITN by raw total is not right either. Total is dominated by
# deliverable concreteness, worth 10 of 38 points, which punishes diplomatic
# signalling: "Dhaka is still weighing a visit" is a 1 on deliverable and a 4
# on audience relevance, and it sank below aqua parks and fishing harbours.
# For this readership the question in the AITN column is who it touches, so
# audience relevance leads and the total breaks ties.
AITN_ORDERING = ["audience_relevance", "total"]

# Fold and skip still appear in the nightly email, collapsed under their own
# heading. The editor needs to see what was rejected and why.
SHOW_REJECTED = True

# ========= Model =========

RANKING_MODEL = "gpt-5.6-terra"
# With no pre-scoring cap the whole day goes through the model, so the batch
# is larger to keep the call count sane. Roughly 350 stories at 14 per call is
# about 25 calls a night.
RANKING_BATCH_SIZE = 14      # stories scored per model call
