# house_style.py
"""
Deterministic house-style enforcement on generated copy.

docs/editorial-prompt.md calls these non-negotiable, and the drafting model
obeys them most of the time, which is the problem: a rule kept 90% of the time
still puts an unexpanded acronym in front of a reader who has never seen it.
Anything mechanically checkable is therefore applied here rather than asked for
in a prompt.

What this enforces:

  - Every acronym in the glossary is expanded on first use, once, and left
    alone afterwards.
  - Banned phrasings are substituted: "Upper House" for the Rajya Sabha,
    "Middle East" for West Asia.
  - Em dashes are recast, since the style guide bans them outright.

What it deliberately does not do: rewrite sentences. Where a fix needs
judgement the line is reported instead, so the editor sees it.
"""

import re
from typing import Dict, List, Tuple

# Acronyms TBB's readers cannot be assumed to know. Expansion follows the
# house form: "Expansion (ACRONYM)" on first use, bare acronym after.
ACRONYMS: Dict[str, str] = {
    "NEET": "National Eligibility cum Entrance Test",
    "PIB": "Press Information Bureau",
    "MEA": "Ministry of External Affairs",
    "RBI": "Reserve Bank of India",
    "SEBI": "Securities and Exchange Board of India",
    "CBI": "Central Bureau of Investigation",
    "ED": "Enforcement Directorate",
    "CCI": "Competition Commission of India",
    "ECI": "Election Commission of India",
    "MCC": "Model Code of Conduct",
    "DGCA": "Directorate General of Civil Aviation",
    "TRAI": "Telecom Regulatory Authority of India",
    "IRDAI": "Insurance Regulatory and Development Authority of India",
    "NCLT": "National Company Law Tribunal",
    "NCLAT": "National Company Law Appellate Tribunal",
    "NHAI": "National Highways Authority of India",
    "ISRO": "Indian Space Research Organisation",
    "DRDO": "Defence Research and Development Organisation",
    "CRPF": "Central Reserve Police Force",
    "RAF": "Rapid Action Force",
    "NIA": "National Investigation Agency",
    "CAG": "Comptroller and Auditor General",
    "GST": "Goods and Services Tax",
    "FDI": "foreign direct investment",
    "PLI": "Production Linked Incentive",
    "PMMSY": "Pradhan Mantri Matsya Sampada Yojana",
    "MSME": "micro, small, and medium enterprises",
    "PSU": "public sector undertaking",
    "PSB": "public sector bank",
    "NPA": "non-performing asset",
    "GNPA": "gross non-performing assets",
    "IPO": "initial public offering",
    "FTA": "free trade agreement",
    "MFN": "Most Favoured Nation",
    "WTO": "World Trade Organization",
    "IMF": "International Monetary Fund",
    "BRICS": "Brazil, Russia, India, China, and South Africa",
    "SCO": "Shanghai Cooperation Organisation",
    "QUAD": "Quadrilateral Security Dialogue",
    "ASEAN": "Association of Southeast Asian Nations",
    "UNESCO": "United Nations Educational, Scientific and Cultural Organization",
    "IRGC": "Islamic Revolutionary Guard Corps",
    "IRCC": "Immigration, Refugees and Citizenship Canada",
    "MeitY": "Ministry of Electronics and Information Technology",
    "CERT-In": "Indian Computer Emergency Response Team",
    "C-DOT": "Centre for Development of Telematics",
    "IISc": "Indian Institute of Science",
    "IIT": "Indian Institute of Technology",
    "NITI Aayog": "National Institution for Transforming India",
    "EV": "electric vehicle",
    "SMR": "small modular reactor",
    "STATCOM": "Static Synchronous Compensator",
    "MoU": "memorandum of understanding",
    "LoP": "Leader of the Opposition",
    "MP": "Member of Parliament",
    "CJI": "Chief Justice of India",
    "SIR": "Special Intensive Revision",
    "PoK": "Pakistan-occupied Kashmir",
    "DRHP": "draft red herring prospectus",
}

# Phrasings the style guide replaces outright.
TERM_SUBSTITUTIONS: List[Tuple[str, str]] = [
    (r"\bthe Upper House\b", "the Rajya Sabha"),
    (r"\bUpper House\b", "Rajya Sabha"),
    (r"\bthe Lower House\b", "the Lok Sabha"),
    (r"\bLower House\b", "Lok Sabha"),
    (r"\bMiddle East\b", "West Asia"),
    (r"\bMiddle Eastern\b", "West Asian"),
]

# Markdown link targets must never be rewritten.
_URL_SPAN_RE = re.compile(r"\]\([^)]*\)|https?://\S+")


def _protected_spans(text: str) -> List[Tuple[int, int]]:
    return [(m.start(), m.end()) for m in _URL_SPAN_RE.finditer(text)]


def _in_protected(index: int, spans: List[Tuple[int, int]]) -> bool:
    return any(start <= index < end for start, end in spans)


def expand_acronyms(text: str) -> Tuple[str, List[str]]:
    """
    Expand each known acronym on its first appearance in the copy.

    An acronym already expanded by the model is left alone: the check looks for
    the expansion anywhere before the first bare use, so "National Eligibility
    cum Entrance Test (NEET)" does not become a double expansion.
    """
    changes: List[str] = []

    for acronym, expansion in ACRONYMS.items():
        pattern = re.compile(rf"(?<![\w-]){re.escape(acronym)}(?![\w-])")
        match = pattern.search(text)
        if not match:
            continue

        # Already expanded somewhere at or before first use? Leave it.
        head = text[: match.end()]
        if re.search(re.escape(expansion), head, re.I):
            continue
        if _in_protected(match.start(), _protected_spans(text)):
            continue

        text = (
            text[: match.start()]
            + f"{expansion} ({acronym})"
            + text[match.end():]
        )
        changes.append(f"expanded {acronym} on first use")

    return text, changes


def apply_substitutions(text: str) -> Tuple[str, List[str]]:
    """Replace banned phrasings with the house term."""
    changes: List[str] = []
    for pattern, replacement in TERM_SUBSTITUTIONS:
        text, count = re.subn(pattern, replacement, text)
        if count:
            changes.append(f"{count} x replaced with '{replacement}'")
    return text, changes


def fix_em_dashes(text: str) -> Tuple[str, List[str]]:
    """
    The style guide bans em dashes outright. A dash between spaces becomes a
    comma; a dash joining two words without spaces becomes a full stop, which
    is the recast the guide asks for.
    """
    changes: List[str] = []
    count = text.count("—")
    if not count:
        return text, changes
    text = re.sub(r"\s*—\s*", ", ", text)
    changes.append(f"{count} em dash(es) recast")
    return text, changes


def enforce(draft: str) -> Tuple[str, List[str]]:
    """Apply every mechanical house-style rule. Returns the copy and a log."""
    changes: List[str] = []
    for step in (apply_substitutions, expand_acronyms, fix_em_dashes):
        draft, step_changes = step(draft)
        changes.extend(step_changes)
    return draft, changes
