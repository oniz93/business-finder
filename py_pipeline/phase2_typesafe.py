#!/usr/bin/env python3
"""
Phase 2.5 — TypeSafe System One qualification layer for Business Finder.

WHY THIS EXISTS
---------------
Phase 2 currently labels items with a local zero-shot NLI model
(MobileBERT / xtremedistil, binary: `pain_point` vs `idea`, single
`nlp_top_score`). That model is free and fast, but its labels are
uncalibrated and it has no notion of type, demand, or buildability — and
its most useful rows are its *least* confident ones.

This stage sits between Phase 2 (classify) and Phase 3 (chains): it takes
the rows the local classifier is uncertain about and re-judges them with
TypeSafe's System One API in ONE request per row (six atomic questions,
evaluated in parallel, typed answers with calibrated confidence). Results
are written back into the same Parquet partitions as new `ts_*` columns,
plus a refined `is_idea` value. Downstream phases are untouched.

It is a cascade: heuristics (free) -> local ONNX (free) -> TypeSafe
(precision, paid per call) -> Gemini (expensive, generation). TypeSafe is
~1.4k tokens/row measured (2026-09-18 pilot), so this stage is designed to
run on *bands* (default: only borderline rows), never blindly on the
corpus.

Note: rows freshly ingested from the JSONL dumps
(py_pipeline/phase1_jsonl_ingest.py) have no `nlp_top_score` yet, so
`--mode borderline` selects nothing until phase2 runs — use `--mode all`
for those rows.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Paths / config (no hardcoded machine paths — Plan B rule)
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent            # repo root
sys.path.insert(0, str(ROOT))                            # so `import config` works

CHECKPOINT_DIR = Path(__file__).resolve().parent / "checkpoint"
ERRORS_FILE = CHECKPOINT_DIR / "phase2_typesafe_errors.jsonl"
DRY_RUN_FILE = CHECKPOINT_DIR / "phase2_typesafe_dry_run.json"
RUN_REPORT_FILE = CHECKPOINT_DIR / "phase2_typesafe_last_run.json"


def _load_env_file(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines; never overrides existing env)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def default_data_dir() -> str:
    _load_env_file(ROOT / ".env")
    try:
        import config  # repo-root config.py
        return config.PROCESSED_DATA_DIR
    except Exception:
        return os.environ.get("BF_PROCESSED_DIR", "")


def sanitize_for_filesystem(text: str) -> str:
    """Mirror of src/utils.sanitize_for_filesystem (kept local to avoid the
    legacy `src/` dependency that Plan B is deleting)."""
    if not text:
        return "_"
    return re.sub(r"[^A-Za-z0-9\-_]", "", text).lower()


# ---------------------------------------------------------------------------
# The question battery — six atomic judgments, ONE request per row
# ---------------------------------------------------------------------------
# Grounded in TypeSafe primitives: Noul -> yes/no probability;
# Choice -> option + probability distribution + confidence;
# Score -> position on an ordered rubric + confidence.
QUESTIONS: Dict[str, Dict[str, Any]] = {
    "signal_type": {
        "type": "choice",
        "instructions": "What kind of signal is `comment`?",
        "criteria": {
            "pain_point": "Describes a concrete problem, frustration, or unmet need the author experiences (\"this sucks\", \"I can't find X\", \"we waste hours on Y\") with some detail.",
            "business_idea": "Proposes or describes a product/service concept or opportunity (\"someone should build\", \"I'm building\", \"there's a gap in\").",
            "feature_request": "Asks for a specific feature in an existing product rather than describing a new opportunity.",
            "wishful_thinking": "Hypothetical or fantasy framing (\"wouldn't it be cool if\", \"if I won the lottery\") without serious intent or specifics.",
            "question": "A help question or information request that does not describe a broader problem or opportunity.",
            "discussion_meta": "General discussion, news, opinion, or community/metadata talk.",
            "promo_spam": "Primarily self-promotion, advertising, affiliate/spam content, or a bare link drop.",
        },
    },
    "business_relevance": {
        "type": "score",
        "instructions": "How business-relevant and specific is `comment`?",
        "criteria": [
            "Not business relevant: jokes, memes, personal stories, off-topic.",
            "Weakly relevant: adjacent context or discussion, no concrete problem or idea.",
            "Relevant but vague: a real problem or idea without specifics (no users, workflow, or market detail).",
            "Concrete and specific: describes who has the problem, how a solution would work, or evidence of demand.",
        ],
    },
    "is_software_shapeable": {
        "type": "noul",
        "instructions": (
            "Could the problem or idea in `comment` realistically be addressed by a software "
            "product (SaaS, app, tool, API) as opposed to requiring physical operations, "
            "hardware, or a licensed professional service?"
        ),
        "criteria": {
            "true": "Software is a plausible core of the solution.",
            "false": "Software is not a plausible core (physical service, hardware, licensing, or no solution described).",
        },
    },
    "solo_founder_fit": {
        "type": "noul",
        "instructions": (
            "Could a single technical founder plausibly build a first version and get initial "
            "paying customers for this, without a team, large capital, or special licenses?"
        ),
        "criteria": {
            "true": "Plausible as a solo technical founder's first product.",
            "false": "Requires a team, heavy capital, marketplaces, or licenses; or no solution is described.",
        },
    },
    "demand_signal": {
        "type": "noul",
        "instructions": (
            "Does `comment` show real demand: willingness to pay, actively searching for a "
            "solution, a repeated or costly problem, or multiple people sharing the same pain?"
        ),
        "criteria": {
            "true": "Signals genuine demand (\"I would pay\", \"where can I find\", \"we tried everything\", recurring/costly pain).",
            "false": "No demand signals beyond idle complaint or hypothetical interest.",
        },
    },
    "spam_or_promo": {
        "type": "noul",
        "instructions": "Is `comment` primarily self-promotion, advertising, or spam?",
        "criteria": {
            "true": "The main purpose is promoting the author's own product/service/content, or spam.",
            "false": "Genuine participation, even if the author mentions their own experience or links a resource.",
        },
    },
}

# Decision thresholds — tune here; all combination logic lives in decide().
TH = {
    "relevance_min": 1.5,     # >= "relevant but vague" required to qualify
    "spam_max": 0.40,         # above this -> never qualified
    "demand_min": 0.50,       # demand gate ...
    "relevance_strong": 2.5,  # ... unless relevance is concrete-and-specific
    "confidence_low": 0.45,   # signal_type confidence below -> review flag
}

# Columns written back to the Parquet partitions.
TS_COLUMNS = [
    "ts_signal_type", "ts_confidence", "ts_relevance", "ts_saas", "ts_solo_fit",
    "ts_demand", "ts_spam", "ts_pain_point", "ts_idea", "ts_qualified",
    "ts_low_confidence", "ts_priority", "ts_model", "ts_at",
]


# ---------------------------------------------------------------------------
# Pure logic (stdlib only — unit-testable without polars/duckdb/SDK)
# ---------------------------------------------------------------------------

def fget(obj: Any, field: str, default: Any = None) -> Any:
    """Field access that works for SDK objects (attrs) and raw dicts."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(field, default)
    return getattr(obj, field, default)


def answer_of(resp: Any, qid: str) -> Any:
    """One answer from a SystemOneResponse (typed accessors first, map fallback)."""
    for attr in ("nouls", "choices", "scores"):
        d = getattr(resp, attr, None)
        try:
            if d and qid in d:
                return d[qid]
        except TypeError:
            pass
    ans = getattr(resp, "answers", None)
    if ans is not None:
        try:
            return ans[qid]
        except Exception:
            return None
    return None


def decide(a: Dict[str, Any]) -> Dict[str, Any]:
    """Combine the six answers into the ts_* label set. Plain if-statements."""
    st = fget(a["signal_type"], "choice", "discussion_meta")
    stc = float(fget(a["signal_type"], "confidence", 0.0) or 0.0)
    rel = float(fget(a["business_relevance"], "score", 0.0) or 0.0)
    saas = float(fget(a["is_software_shapeable"], "noul", 0.0) or 0.0)
    solo = float(fget(a["solo_founder_fit"], "noul", 0.0) or 0.0)
    demand = float(fget(a["demand_signal"], "noul", 0.0) or 0.0)
    spam = float(fget(a["spam_or_promo"], "noul", 0.0) or 0.0)

    pain = st == "pain_point" and rel >= TH["relevance_min"] and spam <= TH["spam_max"]
    idea = st == "business_idea" and rel >= TH["relevance_min"] and spam <= TH["spam_max"]
    demand_ok = demand >= TH["demand_min"] or rel >= TH["relevance_strong"]
    qualified = bool((pain or idea) and demand_ok and spam <= TH["spam_max"])

    priority = round(
        rel * 2.0 + demand * 2.0 + solo * 1.5 + saas * 1.0
        + (1.0 if idea else 0.0) + (0.5 if pain else 0.0) - 3.0 * spam, 3
    )
    return {
        "ts_signal_type": st,
        "ts_confidence": stc,
        "ts_relevance": rel,
        "ts_saas": saas,
        "ts_solo_fit": solo,
        "ts_demand": demand,
        "ts_spam": spam,
        "ts_pain_point": pain,
        "ts_idea": idea,
        "ts_qualified": qualified,
        "ts_low_confidence": stc < TH["confidence_low"],
        "ts_priority": priority,
    }


def clean_for_eval(body: str) -> str:
    """Strip '> quote' lines; collapse excess whitespace."""
    lines = [l for l in body.split("\n") if not l.lstrip().startswith(">")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def build_state(row: Dict[str, Any], ev_text: str) -> Dict[str, Any]:
    permalink = row.get("permalink") or ""
    m = re.search(r"/comments/[^/]+/([^/]+)", permalink)
    return {
        "comment": ev_text,
        "subreddit": row.get("subreddit"),
        "post": m.group(1).replace("_", " ") if m else None,
        "upvotes": row.get("ups"),
    }


# ---------------------------------------------------------------------------
# Parquet IO + selection (needs polars + duckdb — both already in requirements)
# ---------------------------------------------------------------------------

def _pl():
    import polars as pl
    return pl


def _duck():
    import duckdb
    return duckdb


def find_subreddits(data_dir: str) -> List[str]:
    subs = []
    if not os.path.exists(data_dir):
        return subs
    for prefix_dir in sorted(os.scandir(data_dir), key=lambda d: d.name):
        if not prefix_dir.is_dir():
            continue
        for sub_dir in sorted(os.scandir(prefix_dir.path), key=lambda d: d.name):
            if sub_dir.is_dir() and not sub_dir.name.endswith(".tmp"):
                subs.append(sub_dir.name)
    return subs


def select_candidates(df, args):
    """Return a polars mask over df selecting rows this run should evaluate."""
    pl = _pl()
    mask = pl.lit(True)
    if not args.redo:
        mask = mask & (pl.col("ts_at").is_null() if "ts_at" in df.columns else pl.lit(True))

    if args.mode == "borderline":
        mask = mask & pl.col("cpu_filter_is_idea") & \
               pl.col("nlp_top_score").is_not_null() & \
               pl.col("nlp_top_score").is_between(args.score_lo, args.score_hi)
    elif args.mode == "all":
        mask = mask & pl.col("cpu_filter_is_idea")
    # mode == "everything": no extra predicate

    if args.min_len > 0:
        mask = mask & (pl.col("body").str.len_chars() >= args.min_len)
    return mask


def _add_missing_ts_columns(df):
    pl = _pl()
    adds = []
    for c in TS_COLUMNS:
        if c not in df.columns:
            dtype = pl.Boolean if c in ("ts_pain_point", "ts_idea", "ts_qualified", "ts_low_confidence") else \
                    (pl.Float64 if c not in ("ts_signal_type", "ts_model", "ts_at") else pl.Utf8)
            adds.append(pl.lit(None, dtype=dtype).alias(c))
    return df.with_columns(adds) if adds else df


# ---------------------------------------------------------------------------
# Async evaluation (TypeSafe SDK — imported lazily so dry-run/unit tests work
# without it installed)
# ---------------------------------------------------------------------------

async def evaluate_batch(client, candidates: List[Tuple[int, Dict[str, Any]]],
                         concurrency: int, model: str, stats: Dict[str, Any],
                         max_tokens: Optional[int], errors_fh) -> Dict[int, Dict[str, Any]]:
    """Run one TypeSafe request per candidate; return {row_index: decision}."""
    results: Dict[int, Dict[str, Any]] = {}
    queue: asyncio.Queue = asyncio.Queue(maxsize=concurrency * 4)
    stop_budget = False

    async def worker():
        nonlocal stop_budget
        consec = 0
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                return
            idx, state = item
            try:
                resp = await client.system_one(state=state, questions=QUESTIONS)
                answers = {q: answer_of(resp, q) for q in QUESTIONS}
                dec = decide(answers)
                dec["ts_model"] = model
                dec["ts_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                results[idx] = dec
                usage = getattr(resp, "usage", None) or {}
                stats["calls"] += 1
                stats["in_tokens"] += fget(usage, "input_tokens", 0) or 0
                stats["out_tokens"] += fget(usage, "output_tokens", 0) or 0
                if dec["ts_qualified"]:
                    stats["qualified"] += 1
                if dec["ts_low_confidence"]:
                    stats["low_conf"] += 1
                consec = 0
                if stats["calls"] % 50 == 0:
                    print(f"    [{stats['calls']}] qualified={stats['qualified']} "
                          f"tokens={stats['in_tokens'] + stats['out_tokens']:,}")
                if max_tokens and (stats["in_tokens"] + stats["out_tokens"]) >= max_tokens:
                    stop_budget = True
            except Exception as e:  # noqa: BLE001 — keep the run alive
                stats["errors"] += 1
                consec += 1
                errors_fh.write(json.dumps({"index": idx, "error": str(e)[:300]}) + "\n")
                errors_fh.flush()
                if consec >= 20:
                    print("    20 consecutive errors — aborting batch (check key/connectivity).")
                    raise
            finally:
                queue.task_done()

    workers = [asyncio.create_task(worker()) for _ in range(concurrency)]
    try:
        for item in candidates:
            if stop_budget:
                break
            await queue.put(item)
        for _ in range(concurrency):
            await queue.put(None)
        await queue.join()
    finally:
        for w in workers:
            w.cancel()
    if stop_budget:
        stats["budget_stopped"] = True
    return results


# ---------------------------------------------------------------------------
# Main per-subreddit loop (chunked, atomic write — mirrors phase2_nlp.py)
# ---------------------------------------------------------------------------

async def process_subreddit(subreddit: str, args, stats: Dict[str, Any], errors_fh, client) -> None:
    pl = _pl()
    duckdb = _duck()

    subreddit_dir = os.path.join(args.data_dir, sanitize_for_filesystem(subreddit[:2]),
                                 sanitize_for_filesystem(subreddit))
    if not os.path.isdir(subreddit_dir):
        print(f"  [skip] no data dir for r/{subreddit}")
        return

    glob_pat = os.path.join(subreddit_dir, "**", "*.parquet")
    with duckdb.connect(":memory:") as con:
        total = con.execute(f"SELECT COUNT(*) FROM '{glob_pat}'").fetchone()[0]
    if not total:
        print(f"  [skip] r/{subreddit}: 0 rows")
        return

    print(f"  r/{subreddit}: {total:,} rows")

    tmp_dir = f"{subreddit_dir}.tmp"
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir)

    chosen_total = 0
    try:
        for offset in range(0, total, args.chunk_size):
            query = f"SELECT * FROM '{glob_pat}' ORDER BY created_utc LIMIT {args.chunk_size} OFFSET {offset}"
            with duckdb.connect(":memory:") as con:
                df = con.execute(query).pl()
            if df.height == 0:
                continue

            df = _add_missing_ts_columns(df)
            df = df.with_row_index("_uid")
            df = df.with_columns(
                pl.from_epoch("created_utc", time_unit="s").dt.strftime("%m%y").alias("_mmyy"))

            cand_df = df.filter(select_candidates(df, args)) if not stats.get("budget_stopped") else df.head(0)
            if args.fraction < 1.0 and cand_df.height:
                cand_df = cand_df.sample(fraction=args.fraction, seed=args.seed)

            decisions: Dict[int, Dict[str, Any]] = {}
            if cand_df.height:
                done = stats.get("chosen_total_run", 0)
                remaining = max(args.limit - done, 0) if args.limit else None
                cand_rows = cand_df.head(remaining) if remaining is not None else cand_df
                stats["chosen_total_run"] = done + cand_rows.height
                chosen_total += cand_rows.height
                pairs = []
                for r in cand_rows.iter_rows(named=True):
                    ev = clean_for_eval(r.get("body") or "")
                    if len(ev) < 10:
                        continue
                    pairs.append((r["_uid"], build_state(r, ev)))
                if pairs:
                    print(f"    chunk @{offset}: evaluating {len(pairs)} candidates (TypeSafe)")
                    decisions = await evaluate_batch(
                        client, pairs, args.concurrency, args.model, stats,
                        args.max_tokens, errors_fh)

            if decisions:
                df = _apply_decisions(df, decisions, args, stats)

            for (mmyy,), part in df.drop("_uid").group_by("_mmyy"):
                out_dir = os.path.join(tmp_dir, str(mmyy))
                os.makedirs(out_dir, exist_ok=True)
                part.drop("_mmyy").write_parquet(os.path.join(out_dir, f"{uuid.uuid4()}.parquet"))

        shutil.rmtree(subreddit_dir)
        os.rename(tmp_dir, subreddit_dir)
        stats["subreddits_done"] += 1
        print(f"  r/{subreddit}: done ({chosen_total} candidates evaluated this run)")
    except Exception:
        if os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _apply_decisions(df, decisions: Dict[int, Dict[str, Any]], args, stats: Dict[str, Any]):
    """Write decision columns back onto the chunk (and optionally refine is_idea)."""
    pl = _pl()
    uids = df["_uid"].to_list()
    current_is_idea = df["is_idea"].to_list()

    cols: Dict[str, List[Any]] = {c: [] for c in TS_COLUMNS}
    new_is_idea: List[Any] = []
    for uid, current in zip(uids, current_is_idea):
        dec = decisions.get(uid)
        if dec is None:
            for c in TS_COLUMNS:
                cols[c].append(None)
            new_is_idea.append(current)
            continue
        for c in TS_COLUMNS:
            cols[c].append(dec.get(c))
        refined = bool(dec.get("ts_idea"))
        new_is_idea.append(refined)
        if current is not None:
            if not current and refined:
                stats["is_idea_flips_up"] += 1
            elif current and not refined:
                stats["is_idea_flips_down"] += 1

    df = df.with_columns([pl.Series(c, cols[c]) for c in TS_COLUMNS])
    if args.update_is_idea:
        df = df.with_columns(pl.Series("is_idea", [bool(v) for v in new_is_idea]))
    return df


# ---------------------------------------------------------------------------
# Dry run (no API calls): selection counts + ready-to-send payload sample
# ---------------------------------------------------------------------------

def dry_run(args) -> None:
    duckdb = _duck()
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    subs = find_subreddits(args.data_dir)
    if args.subreddits != "all":
        want = {s.strip().lower() for s in args.subreddits.split(",") if s.strip()}
        subs = [s for s in subs if s.lower() in want]
    if not subs:
        sys.exit(f"No subreddits found under {args.data_dir}")

    total_candidates = 0
    samples: List[Dict[str, Any]] = []
    report = {}
    for sub in subs:
        sub_dir = os.path.join(args.data_dir, sanitize_for_filesystem(sub[:2]),
                               sanitize_for_filesystem(sub))
        glob_pat = os.path.join(sub_dir, "**", "*.parquet")
        if not os.path.exists(sub_dir):
            continue
        with duckdb.connect(":memory:") as con:
            df = con.execute(f"SELECT * FROM '{glob_pat}'").pl()
        if df.height == 0:
            continue
        df = _add_missing_ts_columns(df)
        mask = select_candidates(df, args)
        cand = df.filter(mask)
        report[sub] = {"rows": df.height, "candidates": cand.height}
        total_candidates += cand.height
        if len(samples) < args.sample_payloads:
            for r in cand.head(args.sample_payloads - len(samples)).iter_rows(named=True):
                samples.append({"state": build_state(r, clean_for_eval(r.get("body") or "")),
                                "model": args.model, "questions": QUESTIONS})
        print(f"  r/{sub}: {cand.height:,} candidates / {df.height:,} rows")

    with open(DRY_RUN_FILE, "w") as f:
        json.dump({"mode": args.mode, "score_lo": args.score_lo, "score_hi": args.score_hi,
                   "per_subreddit": report, "total_candidates": total_candidates,
                   "sample_payloads": samples}, f, indent=2)
    print(f"\nDRY RUN — total candidates for mode '{args.mode}': {total_candidates:,}")
    print(f"Payload samples -> {DRY_RUN_FILE}")
    print(f"Estimated API calls at these settings: {min(total_candidates, args.limit or total_candidates):,}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Phase 2.5 — TypeSafe System One qualification of Phase-2 candidates.")
    ap.add_argument("--data-dir", default=default_data_dir(),
                    help="processed/ dir (default: config.PROCESSED_DATA_DIR / BF_PROCESSED_DIR)")
    ap.add_argument("--subreddits", default="all", help="Comma list or 'all'.")
    ap.add_argument("--mode", choices=["borderline", "all", "everything"], default="borderline",
                    help="Which rows to evaluate. Default: only ambiguous local-classifier rows.")
    ap.add_argument("--score-lo", type=float, default=0.30, help="Borderline band lower bound (nlp_top_score).")
    ap.add_argument("--score-hi", type=float, default=0.80, help="Borderline band upper bound.")
    ap.add_argument("--fraction", type=float, default=1.0, help="Random subsample of candidates (0-1].")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--min-len", type=int, default=80, help="Min body chars to evaluate (0=off).")
    ap.add_argument("--limit", type=int, default=0, help="Max candidates per run (0=unlimited).")
    ap.add_argument("--chunk-size", type=int, default=50_000)
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--model", default=os.environ.get("TYPESAFE_DEFAULT_MODEL", "jev-latest"))
    ap.add_argument("--max-tokens", type=int, default=0,
                    help="Stop enqueueing once cumulative tokens reach this (0=no cap).")
    ap.add_argument("--update-is-idea", dest="update_is_idea", action="store_true", default=True,
                    help="Write refined is_idea for evaluated rows (default: on).")
    ap.add_argument("--no-update-is-idea", dest="update_is_idea", action="store_false")
    ap.add_argument("--redo", action="store_true", help="Re-evaluate rows that already have ts_at.")
    ap.add_argument("--dry-run", action="store_true", help="No API calls; counts + payload samples.")
    ap.add_argument("--sample-payloads", type=int, default=3)
    ap.add_argument("--report", default=str(RUN_REPORT_FILE), help="Where to write the run summary JSON.")
    return ap.parse_args()


async def _run_live(args, subs: List[str], stats: Dict[str, Any]) -> None:
    from typesafe_sdk import AsyncTypeSafeClient

    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    async with AsyncTypeSafeClient(model=args.model) as client:
        with open(ERRORS_FILE, "a") as errors_fh:
            for sub in subs:
                try:
                    await process_subreddit(sub, args, stats, errors_fh, client)
                except Exception as e:  # noqa: BLE001
                    print(f"  !! r/{sub} failed: {e}")
                    stats["errors"] += 1


def main() -> None:
    args = parse_args()
    _load_env_file(ROOT / ".env")

    if not args.data_dir:
        sys.exit("No data dir. Set --data-dir, BF_PROCESSED_DIR, or config.PROCESSED_DATA_DIR.")

    if args.dry_run:
        dry_run(args)
        return

    if not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY missing (env or repo .env). Get one at https://console.typesafe.ai/")
    try:
        import typesafe_sdk  # noqa: F401
    except ImportError:
        sys.exit("Live mode needs the SDK:  pip install typesafe-sdk")

    subs = find_subreddits(args.data_dir)
    if args.subreddits != "all":
        want = {s.strip().lower() for s in args.subreddits.split(",") if s.strip()}
        subs = [s for s in subs if s.lower() in want]
    if not subs:
        sys.exit(f"No subreddits found under {args.data_dir}")

    stats: Dict[str, Any] = {"calls": 0, "in_tokens": 0, "out_tokens": 0, "qualified": 0,
                             "low_conf": 0, "errors": 0, "subreddits_done": 0,
                             "is_idea_flips_up": 0, "is_idea_flips_down": 0, "budget_stopped": False}
    t0 = time.time()

    print(f"Phase 2.5 — TypeSafe qualification | mode={args.mode} | subs={len(subs)} | "
          f"model={args.model} | update_is_idea={args.update_is_idea}")

    asyncio.run(_run_live(args, subs, stats))

    elapsed = time.time() - t0
    summary = {
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": round(elapsed, 1),
        "mode": args.mode, "model": args.model,
        "calls": stats["calls"],
        "tokens": {"input": stats["in_tokens"], "output": stats["out_tokens"],
                   "avg_per_call": round((stats["in_tokens"] + stats["out_tokens"]) / max(stats["calls"], 1))},
        "qualified": stats["qualified"], "low_confidence": stats["low_conf"],
        "is_idea_flips": {"false_to_true": stats["is_idea_flips_up"], "true_to_false": stats["is_idea_flips_down"]},
        "errors": stats["errors"], "subreddits_done": stats["subreddits_done"],
        "budget_stopped": stats["budget_stopped"],
    }
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    with open(args.report, "w") as f:
        json.dump(summary, f, indent=2)

    print(f"\nDone in {elapsed:.0f}s — {stats['calls']} TypeSafe calls, "
          f"{stats['qualified']} qualified, {stats['errors']} errors")
    print(f"tokens: in={stats['in_tokens']:,} out={stats['out_tokens']:,} "
          f"(avg {(stats['in_tokens'] + stats['out_tokens']) // max(stats['calls'], 1):,}/call)")
    print(f"is_idea refined: +{stats['is_idea_flips_up']} rescued, -{stats['is_idea_flips_down']} removed")
    print(f"report -> {args.report}")


if __name__ == "__main__":
    main()
