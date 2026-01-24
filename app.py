import os
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from typing import List, Dict, Tuple, Optional
from dotenv import load_dotenv

import feedparser
import numpy as np
from openai import OpenAI
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication

from sources import ALL_FEEDS, URL_TO_WEIGHT

load_dotenv()

# ========= BASIC CONFIG =========

# All RSS / HTML endpoints we’re pulling from
NEWS_SOURCES = list(ALL_FEEDS.values())

# Look back this many hours from "now" to collect headlines
LOOKBACK_HOURS = 24

# How many top stories to show
TOP_K_HEADLINES = 10

# Single-source story cap per outlet (fairness constraint)
SINGLE_SOURCE_LIMIT = 3

# OpenAI client (uses OPENAI_API_KEY from environment)
client = OpenAI()


# ========= STEP 1: FETCH HEADLINES =========

def fetch_recent_headlines() -> List[Dict]:
    """
    Returns a list of dicts:
    [
      {"title": "...", "source": "The Hindu", "published": datetime_utc, "weight": float},
      ...
    ]
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    all_items: List[Dict] = []

    for url in NEWS_SOURCES:
        print(f"Fetching from: {url}")
        feed = feedparser.parse(url)

        # If this isn't a proper RSS feed, skip quietly for now
        if not getattr(feed, "entries", None):
            continue

        source_name = feed.feed.get("title", url)
        weight = URL_TO_WEIGHT.get(url, 1.0)

        for entry in feed.entries:
            # Different feeds use different date fields, so we try both
            published_parsed = getattr(entry, "published_parsed", None) or \
                               getattr(entry, "updated_parsed", None)
            if not published_parsed:
                continue

            published_dt = datetime(*published_parsed[:6], tzinfo=timezone.utc)
            if published_dt < cutoff:
                continue

            link = getattr(entry, "link", None)
            title = entry.title.strip()
            all_items.append(
                {
                    "title": title,
                    "source": source_name,
                    "published": published_dt,
                    "weight": weight,
                    "link": link,
                }
            )

    return all_items


# ========= STEP 2: SEMANTIC CLUSTERING (C + weights B) =========

def cluster_headlines_by_similarity(
    items: List[Dict],
    top_k: int = 10,
    similarity_threshold: float = 0.80,
) -> List[Tuple[str, int, List[str], List[str], float]]:
    """
    Cluster headlines using semantic similarity via embeddings.

    Returns a list of tuples:
      (representative_title, num_sources, [sources], [all_titles_in_cluster], total_weight)
    sorted by coverage and source weight, with fairness limits so a single
    outlet cannot dominate the list.
    """
    if not items:
        return []

    titles = [item["title"] for item in items]

    # Ensure API key is present
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY must be set in the environment for semantic clustering")

    emb_response = client.embeddings.create(
        model="text-embedding-3-small",
        input=titles,
    )

    embeddings = np.array([d.embedding for d in emb_response.data])

    def cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
        denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-8
        return float(np.dot(a, b) / denom)

    # Each cluster keeps: representative index, titles, sources, member indices, total_weight
    clusters = []

    for idx, item in enumerate(items):
        title = item["title"]
        source = item["source"]
        weight = item.get("weight", 1.0)
        emb = embeddings[idx]

        best_cluster = None
        best_score = 0.0

        for cluster in clusters:
            rep_idx = cluster["rep_idx"]
            rep_emb = embeddings[rep_idx]
            score = cosine_sim(emb, rep_emb)
            if score > best_score:
                best_score = score
                best_cluster = cluster

        if best_cluster is not None and best_score >= similarity_threshold:
            best_cluster["titles"].add(title)
            best_cluster["sources"].add(source)
            best_cluster["indices"].append(idx)
            best_cluster["total_weight"] += weight
        else:
            clusters.append(
                {
                    "rep_idx": idx,
                    "titles": {title},
                    "sources": {source},
                    "indices": [idx],
                    "total_weight": weight,
                }
            )

    ranked = []
    for cluster in clusters:
        rep_idx = cluster["rep_idx"]
        rep_title = items[rep_idx]["title"]
        sources = sorted(cluster["sources"])
        titles_in_cluster = sorted({items[i]["title"] for i in cluster["indices"]})
        count_sources = len(sources)
        total_weight = cluster["total_weight"]
        ranked.append((rep_title, count_sources, sources, titles_in_cluster, total_weight))

    # Sort by: number of sources, then total source-weight, then title
    ranked.sort(key=lambda x: (-x[1], -x[4], x[0]))

    # Fairness: avoid one outlet dominating with many one-off stories
    selected: List[Tuple[str, int, List[str], List[str], float]] = []
    source_story_counts: Dict[str, int] = {}

    for rep, count_sources, sources, titles, total_weight in ranked:
        # If this story is from a single outlet that's already at limit, skip it
        if count_sources == 1:
            only_source = sources[0]
            if source_story_counts.get(only_source, 0) >= SINGLE_SOURCE_LIMIT:
                continue

        selected.append((rep, count_sources, sources, titles, total_weight))

        for s in sources:
            source_story_counts[s] = source_story_counts.get(s, 0) + 1

        if len(selected) >= top_k:
            break

    return selected


# === Format clusters for editorial prompt ===
def format_for_editorial_prompt(ranked):
    """
    Convert clustered stories into a text block formatted for the editorial model prompt.
    Uses British English and follows the editorial guidelines provided.
    """
    formatted = []
    for i, (rep_title, count_sources, sources, titles, total_weight) in enumerate(ranked, start=1):
        formatted.append(f"STORY {i}: {rep_title}")
        formatted.append("Sources:")
        for src in sources:
            formatted.append(f"- {src}")
        formatted.append("Headlines:")
        for t in titles:
            formatted.append(f"- {t}")
        formatted.append("")  # spacing
    return "\n".join(formatted)

# === Generate editorial text via OpenAI ===
def generate_editorial_text(formatted_cluster_text: str) -> str:
    """
    Sends clustered story data to the editorial model prompt and returns formatted newsletter output.
    """
    prompt_path = "editorial_prompt.txt"
    if not os.path.exists(prompt_path):
        raise FileNotFoundError("editorial_prompt.txt not found. Please create it with your editorial instructions.")

    with open(prompt_path, "r", encoding="utf-8") as f:
        prompt_template = f.read()

    full_prompt = prompt_template + "\n\n" + formatted_cluster_text

    response = client.chat.completions.create(
        model="gpt-5.1",
        messages=[
            {"role": "user", "content": full_prompt},
        ],
        temperature=0.4,
    )

    return response.choices[0].message.content

# ========= MAIN =========
def send_email(subject: str, body: str, recipients: list, attachments: Optional[List[str]] = None) -> None:
    """
    Send the The Bharat Briefing draft via Gmail SMTP to the contributor list.
    Uses credentials from environment variables. Optionally attaches a file.
    """
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME")
    password = os.getenv("SMTP_PASSWORD")

    if not username or not password:
        print("SMTP credentials missing; skipping email send.")
        return

    msg = MIMEMultipart()
    msg["Subject"] = subject
    msg["From"] = username
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(body, "plain", "utf-8"))

    # Attach files if provided
    if attachments:
        for attachment_path in attachments:
            if attachment_path and os.path.exists(attachment_path):
                try:
                    with open(attachment_path, "rb") as f:
                        part = MIMEApplication(f.read(), Name=os.path.basename(attachment_path))
                    part["Content-Disposition"] = f'attachment; filename="{os.path.basename(attachment_path)}"'
                    msg.attach(part)
                    print(f"Attached file: {attachment_path}")
                except Exception as e:
                    print(f"Error attaching file {attachment_path}: {e}")

    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(username, password)
            server.sendmail(username, recipients, msg.as_string())
        print(f"Email sent to: {', '.join(recipients)}")
    except Exception as e:
        print(f"Error sending email: {e}")

def run_once():
    print("=== The Bharat Briefing: fetch + semantic cluster test run ===")

    items = fetch_recent_headlines()

    if not items:
        print("No headlines found – try increasing LOOKBACK_HOURS or checking the feeds.")
        return

    # Save fetched headlines to file (dated) — grouped and numbered by source
    date_str = datetime.now().strftime("%Y-%m-%d")
    fetched_filename = f"bharat_briefing_fetched_headlines_{date_str}.txt"
    # Group items by source
    source_map: Dict[str, List[Dict]] = {}
    for it in items:
        source_map.setdefault(it.get("source", "Unknown"), []).append(it)

    with open(fetched_filename, "w", encoding="utf-8") as f:
        for src in sorted(source_map.keys()):
            f.write(f"<h3>{src}</h3>\n")
            # sort by published time, newest first
            src_items_sorted = sorted(source_map[src], key=lambda x: x["published"], reverse=True)
            for i, it in enumerate(src_items_sorted, start=1):
                f.write(f"{i}. {it['title']}\n")
                link = it.get("link")
                if link:
                    f.write(f"Link: {link}\n")
            f.write("\n")
    print(f"Saved fetched headlines to {fetched_filename}")

    ranked = cluster_headlines_by_similarity(items, top_k=TOP_K_HEADLINES)
    for i, (rep_title, count, sources, titles_in_cluster, total_weight) in enumerate(ranked, start=1):
        print(f"{i}. {rep_title}")
        print(f"   Mentioned in {count} source(s) (score={total_weight:.1f}): {', '.join(sources)}")
        if len(titles_in_cluster) > 1:
            print("   All headlines in cluster (with sources, timestamps, and links):")
            # Build source → item mapping
            source_to_items: Dict[str, List[Dict]] = {}
            for item in items:
                if item["title"] in titles_in_cluster:
                    src = item["source"]
                    source_to_items.setdefault(src, []).append(item)

            for src, src_items in source_to_items.items():
                print(f"     {src}:")
                # Sort by published time, newest first
                src_items_sorted = sorted(src_items, key=lambda x: x["published"], reverse=True)
                for it in src_items_sorted:
                    ts = it["published"].strftime("%Y-%m-%d %H:%M UTC")
                    print(f"       - [{ts}] {it['title']}")
                    link = it.get("link")
                    if link:
                        print(f"         {link}")
        print()

    # Include raw ranking table before editorial generation
    print("\n=== RAW STORY RANKING (for editorial context) ===\n")
    raw_lines: List[str] = []
    raw_lines.append("RAW STORY RANKING (for editorial context)")
    for i, (rep_title, count, sources, titles_in_cluster, total_weight) in enumerate(ranked, start=1):
        line_title = f"{i}. {rep_title}"
        print(line_title)
        raw_lines.append(line_title)

        line_sources = f"   Sources ({count}): {', '.join(sources)}"
        print(line_sources)
        raw_lines.append(line_sources)

        line_weight = f"   Weight Score: {total_weight:.1f}"
        print(line_weight)
        raw_lines.append(line_weight)

        print("   Headlines:")
        raw_lines.append("   Headlines:")
        for t in titles_in_cluster:
            h_line = f"     - {t}"
            print(h_line)
            raw_lines.append(h_line)

        # Add timestamp + link mapping
        for item in items:
            if item['title'] in titles_in_cluster:
                ts = item["published"].strftime("%Y-%m-%d %H:%M UTC")
                link = item.get("link")
                meta_line = f"       [{ts}] {item['source']}: {item['title']}"
                print(meta_line)
                raw_lines.append(meta_line)
                if link:
                    link_line = f"         Link: {link}"
                    print(link_line)
                    raw_lines.append(link_line)
        print()
        raw_lines.append("")

    raw_output_str = "\n".join(raw_lines)
    raw_filename = f"bharat_briefing_raw_{date_str}.txt"
    with open(raw_filename, "w", encoding="utf-8") as f:
        f.write(raw_output_str)
    print(f"Saved raw ranking to {raw_filename}")

    # Generate editorial newsletter draft using the clustered stories
    formatted = format_for_editorial_prompt(ranked)
    editorial_output = generate_editorial_text(formatted)
    print("\n=== THE BHARAT BRIEFING NEWSLETTER DRAFT ===\n")
    print(editorial_output)
    # Email the draft to contributors
    today_str = datetime.now().strftime("%d %B %Y")
    subject = f"The Bharat Briefing – India Newsletter Draft – {today_str}"
    recipients = [
        "sreeraagmohan@gmail.com",
        "janzchng@gmail.com",
        "katrina1216@gmail.com",
    ]
    send_email(subject, editorial_output, recipients, attachments=[raw_filename, fetched_filename])


if __name__ == "__main__":
    run_once()