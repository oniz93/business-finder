#!/usr/bin/env python3
"""
Generate a synthetic `processed/` tree for testing py_pipeline/phase2_typesafe.py.

Creates parquet partitions that mirror the real Phase-1/Phase-2 output schema:

    <out>/<prefix>/<subreddit>/<mmyy>/*.parquet

Columns match phase1_ingestion.py + phase2_nlp.py, including
`cpu_filter_is_idea`, `is_idea`, `nlp_top_score`.

Run:  uv run --with polars==1.35.2 python tests/generate_typesafe_fixture.py
   (or with the repo's python env that has polars)
"""

import os
import sys
from pathlib import Path

import polars as pl

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "data_typesafe" / "processed"

# (body, cpu_filter_is_idea, is_idea, nlp_top_score, subreddit, ups)
ROWS = [
    # --- borderline band (0.30–0.80), mixed prior labels: the target rows ---
    ("I would pay good money for a tool that automatically reconciles invoices against bank statements. We do this manually every week and it takes hours.", True, False, 0.62, "smallbusiness", 41),
    ("Someone should build a CRM specifically for solo consultants - every existing one is bloated and costs too much.", True, True, 0.58, "smallbusiness", 87),
    ("Our team wastes so much time copy-pasting data between spreadsheets and our admin panel. There has to be a better way.", True, False, 0.44, "marketing", 12),
    ("Why isn't there a service that monitors supplier price changes and alerts us? We found out about a 20% hike from a customer.", True, False, 0.71, "smallbusiness", 33),
    ("I wish there was a tool that generates SEO-optimized product descriptions from photos. Writing 200 listings by hand is killing me.", True, True, 0.55, "marketing", 64),
    ("An AI that responds to basic customer service emails would save my small business hours daily.", True, True, 0.67, "smallbusiness", 118),
    ("There needs to be a better way to collect and display customer testimonials on our site without a developer.", True, False, 0.49, "marketing", 9),
    ("Inventory management for pop-up shops that works offline would be a game changer, the wifi at markets never works.", True, False, 0.63, "smallbusiness", 27),
    ("I keep losing track of which client approved which version of a design. A simple approval tracker would pay for itself.", True, True, 0.41, "marketing", 55),
    ("A booking system for small service businesses that's actually affordable and simple. Square is close but no recurring clients.", True, False, 0.74, "smallbusiness", 45),
    ("We tried everything to automate our expense reports - everything either needs an enterprise contract or breaks with foreign receipts.", True, True, 0.59, "smallbusiness", 76),
    ("Why isn't there a way to schedule social media posts across platforms without learning a complex dashboard?", True, False, 0.36, "marketing", 22),
    ("Our nonprofit needs simple donor management. Salesforce is absurd overkill and the free tools are all ugly spreadsheets.", True, False, 0.66, "smallbusiness", 31),
    ("A tool that automatically keeps my node_modules up to date and tests for breaking changes. Dependabot is half of it.", True, True, 0.52, "marketing", 91),
    ("I would pay for a service that turns my long YouTube videos into properly captioned shorts. Doing it manually eats my weekend.", True, True, 0.77, "marketing", 143),
    ("Small landlords need a rent collection tool with reminders, the good ones are all bundled into full property suites.", True, False, 0.47, "smallbusiness", 18),
    ("Someone please build a focus timer that integrates with Slack so my status updates automatically.", True, True, 0.38, "marketing", 39),
    ("There should be a simple way to compare supplier quotes in one place. It's all PDFs and email right now.", True, False, 0.69, "smallbusiness", 24),

    # --- confident idea (should NOT be selected in borderline mode) ---
    ("There should be a VS Code extension that explains code changes in plain English for non-technical founders.", True, True, 0.96, "marketing", 210),
    ("I want a CLI tool that automatically generates READMEs from code comments.", True, True, 0.93, "marketing", 156),
    ("An AI that reviews my code and suggests improvements before I push would save so much time.", True, True, 0.91, "marketing", 302),
    ("Someone should build a better diff viewer for large JSON files.", True, True, 0.88, "marketing", 67),

    # --- confident pain point (should NOT be selected in borderline mode) ---
    ("My payouts have been failing for 3 days and support keeps closing my tickets. This is costing me hundreds.", True, False, 0.12, "smallbusiness", 97),
    ("The accounting software we use randomly duplicates invoices and their support said it's a 'known issue'. Furious.", True, False, 0.18, "smallbusiness", 54),
    ("I can't find any affordable CRM that handles VAT correctly for EU freelancers.", True, False, 0.23, "smallbusiness", 38),

    # --- noise / non-candidates (cpu_filter_is_idea False) ---
    ("Just here to say this subreddit is awesome, learned so much from you all.", False, False, None, "marketing", 5),
    ("Has anyone seen the new movie? It's great.", False, False, None, "marketing", 3),
    ("My dog learned a new trick today, proud dad moment.", False, False, None, "smallbusiness", 8),
    ("Random post about cats that doesn't relate to anything business.", False, False, None, "marketing", 2),

    # --- short bodies (should be filtered by --min-len in any mode) ---
    ("Idea: tool for X.", True, True, 0.55, "smallbusiness", 4),
    ("Pain point here.", True, False, 0.50, "marketing", 3),

    # --- promo-ish (TypeSafe should flag spam, not qualify) ---
    ("Check out my new course on scaling agencies! 500+ students already enrolled, link in bio.", True, True, 0.45, "marketing", 1),
    ("We built the best invoicing SaaS ever, DM me for a 50% discount code!!", True, True, 0.60, "smallbusiness", 0),
]


def mmyy_from_ts(ts: int) -> str:
    import datetime
    return datetime.datetime.utcfromtimestamp(ts).strftime("%m%y")


def main():
    import datetime
    base = int(datetime.datetime(2024, 9, 1).timestamp())
    rows = []
    for i, (body, cpu, is_idea, score, sub, ups) in enumerate(ROWS):
        ts = base + i * 86400 * 2  # ~2 days apart
        rows.append({
            "id": f"t3_{i:05d}",
            "link_id": f"t3_{i:05d}",
            "parent_id": None if i % 3 else f"t3_{i-1:05d}",
            "subreddit": sub,
            "author": f"user_{1000 + i}",
            "body": body,
            "permalink": f"/r/{sub}/comments/1abc{i:02d}/sample_post_title_{i}/t1_{i:05d}/",
            "created_utc": float(ts),
            "ups": float(ups),
            "downs": 0.0,
            "subreddit_prefix": sub[:2],
            "sanitized_prefix": sub[:2].lower(),
            "cpu_filter_is_idea": cpu,
            "is_idea": is_idea,
            "nlp_top_score": score,
        })

    df = pl.DataFrame(rows, schema_overrides={"nlp_top_score": pl.Float32})

    if OUT_DIR.exists():
        import shutil
        shutil.rmtree(OUT_DIR)

    df = df.with_columns(
        pl.from_epoch("created_utc", time_unit="s").dt.strftime("%m%y").alias("mmyy"))

    written = 0
    for (sub, mmyy), part in df.group_by(["subreddit", "mmyy"], maintain_order=True):
        out_dir = OUT_DIR / sub[:2].lower() / sub / mmyy
        out_dir.mkdir(parents=True, exist_ok=True)
        part.write_parquet(out_dir / "part-000.parquet")
        written += 1
        print(f"  wrote {len(part)} rows -> {out_dir}")

    print(f"\nFixture ready: {written} partition files, {df.height} rows total")
    print(f"  borderline candidates (cpu & 0.30<=score<=0.80 & len>=80): ~18 expected")
    print(f"  path: {OUT_DIR}")


if __name__ == "__main__":
    sys.exit(main())
