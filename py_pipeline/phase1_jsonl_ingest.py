#!/usr/bin/env python3
"""
Phase 1 (JSONL variant) — Ingest Arctic-Shift JSONL dumps into the pipeline's
normalized `processed/` Parquet layout.

The original Phase-1 ingestor streams .zst archives. This variant ingests the
CURRENT working corpus: per-subreddit JSONL dumps produced by
`LLM_Wiki/reddit/arctic_download.py` (a `comments/` and a `posts/` folder, one
JSON object per line, Pushshift-style schema).

It applies the same normalization and filters as `phase1_ingestion.py`, so
every downstream phase (2, 2.5, 3, ...) runs unchanged:

    raw JSONL  ->  normalize + filter  ->  {out}/{prefix}/{subreddit}/{mmyy}/*.parquet

Semantics
---------
- Idempotent *by content*: ids already present in the output lake are never
  duplicated, even if source files were re-downloaded/appended between runs.
- Resumable: source files whose size+mtime are unchanged since the last run are
  skipped (state kept in py_pipeline/checkpoint/phase1_jsonl_ingest_state.json);
  use --force to reprocess everything.
- Safe against a running downloader: read up to EOF, skip unparsable trailing
  lines; a later re-run picks up the newly appended rows.

Usage
-----
    # full ingest (comments + posts) into the repo-local lake
    python py_pipeline/phase1_jsonl_ingest.py \
        --source ~/Documents/LLM_Wiki/reddit \
        --out data/lake/processed

    # subset while testing
    python py_pipeline/phase1_jsonl_ingest.py --source ... --only marketing,retail

    # comments only
    python py_pipeline/phase1_jsonl_ingest.py --source ... --datatype comments
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
CHECKPOINT_DIR = Path(__file__).resolve().parent / "checkpoint"
STATE_FILE = CHECKPOINT_DIR / "phase1_jsonl_ingest_state.json"

try:
    import config  # repo-root config.py — reuse the exact same filter constants
    IDEA_PATTERN = config.IDEA_KEYWORD_PATTERN_STRING
    EXCLUDE_PATTERN = config.EXCLUDE_PATTERN_STRING
    DEFAULT_CHUNK = config.CHUNK_SIZE
except Exception:  # pragma: no cover — fallback mirrors config.py values
    IDEA_PATTERN = "idea|solution|concept|opportunity|build|create|develop|imagine|what if|improve|new way|innovate"
    EXCLUDE_PATTERN = (r"why doesn't someone|wouldn't it be cool if|in a perfect world|they should just|"
                       r"if I won the lottery|magical solution|cure for cancer|world peace|free .* for everyone")
    DEFAULT_CHUNK = 300_000

# Same schema as phase1_ingestion.py (extra JSON fields are ignored by json_decode).
SCHEMA = {
    "id": pl.Utf8, "name": pl.Utf8, "link_id": pl.Utf8, "parent_id": pl.Utf8,
    "subreddit": pl.Utf8, "author": pl.Utf8, "title": pl.Utf8, "selftext": pl.Utf8,
    "body": pl.Utf8, "permalink": pl.Utf8, "created_utc": pl.Float64,
    "ups": pl.Float64, "downs": pl.Float64, "distinguished": pl.Utf8,
}


def sanitize_for_filesystem(text: str) -> str:
    if not text:
        return "_"
    return re.sub(r"[^A-Za-z0-9\-_]", "", text).lower()


def load_state() -> Dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"files": {}, "totals": {}}


def save_state(state: Dict[str, Any]) -> None:
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, STATE_FILE)


def existing_ids(out_dir: Path) -> set:
    """All ids already in the lake — the cross-run dedupe guarantee."""
    if not out_dir.exists():
        return set()
    import duckdb
    try:
        with duckdb.connect(":memory:") as con:
            rows = con.execute(
                f"SELECT DISTINCT id FROM read_parquet('{out_dir.as_posix()}/**/*.parquet')"
            ).fetchall()
        return {r[0] for r in rows if r[0]}
    except Exception as e:
        print(f"[ingest] warning: could not load existing ids ({e}) — continuing without")
        return set()


def normalize(df: pl.DataFrame, item_type: str) -> pl.DataFrame:
    """Mirror of phase1_ingestion.py's per-type normalization."""
    if item_type == "submission":
        df = df.select([
            pl.col("id").fill_null("").alias("id"),
            pl.col("name").fill_null("").alias("link_id"),
            pl.lit(None, dtype=pl.Utf8).alias("parent_id"),
            pl.col("subreddit").fill_null("").alias("subreddit"),
            pl.col("author").fill_null("").alias("author"),
            (pl.col("title").fill_null("") + "\n" + pl.col("selftext").fill_null("")).alias("body"),
            pl.col("permalink").fill_null("").alias("permalink"),
            pl.col("created_utc").fill_null(0).alias("created_utc"),
            pl.col("ups").fill_null(0).alias("ups"),
            pl.col("downs").fill_null(0).alias("downs"),
            pl.col("distinguished").fill_null("").alias("distinguished"),
        ])
    elif item_type == "comment":
        df = df.select([
            pl.col("id").fill_null("").alias("id"),
            pl.col("link_id").fill_null("").alias("link_id"),
            pl.col("parent_id").fill_null("").alias("parent_id"),
            pl.col("subreddit").fill_null("").alias("subreddit"),
            pl.col("author").fill_null("").alias("author"),
            pl.col("body").fill_null("").alias("body"),
            pl.col("permalink").fill_null("").alias("permalink"),
            pl.col("created_utc").fill_null(0).alias("created_utc"),
            pl.col("ups").fill_null(0).alias("ups"),
            pl.col("downs").fill_null(0).alias("downs"),
            pl.col("distinguished").fill_null("").alias("distinguished"),
        ])
    else:
        raise ValueError(f"unknown item_type {item_type}")

    return df.with_columns([
        pl.col("subreddit").str.slice(0, 2).alias("subreddit_prefix"),
        pl.from_epoch("created_utc", time_unit="s").dt.strftime("%m%y").alias("mmyy"),
    ]).with_columns(
        pl.col("subreddit_prefix").map_elements(sanitize_for_filesystem, return_dtype=pl.Utf8).alias("sanitized_prefix")
    )


def apply_filters(df: pl.DataFrame, min_engagement: float) -> pl.DataFrame:
    """Mirror of phase1_ingestion.py's filtering + derived flags."""
    df = df.filter(~pl.col("author").str.contains("bot", literal=True))
    df = df.filter(~pl.col("distinguished").is_in(["moderator", "admin"]))
    df = df.filter(~pl.col("body").str.contains(EXCLUDE_PATTERN, literal=False))
    engagement = pl.col("ups") * 0.8 + pl.col("body").str.len_chars() * 0.2
    df = df.filter(engagement > min_engagement)
    df = df.with_columns([
        pl.col("body").str.contains(IDEA_PATTERN, literal=False).alias("cpu_filter_is_idea"),
        pl.lit(False, dtype=pl.Boolean).alias("is_idea"),
        pl.lit(None, dtype=pl.Float32).alias("nlp_top_score"),
    ])
    return df.drop("distinguished")


class PartitionWriter:
    """Buffers rows per (prefix, subreddit, mmyy) and flushes Parquet parts."""

    def __init__(self, out_dir: Path, flush_rows: int):
        self.out_dir = out_dir
        self.flush_rows = flush_rows
        self.buffers: Dict[Tuple[str, str, str], List[pl.DataFrame]] = {}
        self.counts: Dict[Tuple[str, str, str], int] = {}
        self.files_written = 0
        self.rows_written = 0

    def add(self, df: pl.DataFrame) -> None:
        # df already carries _out_prefix/_out_sub/_mmyy helper columns
        for (prefix, sub, mmyy), part in df.group_by(["_out_prefix", "_out_sub", "_mmyy"], maintain_order=True):
            key = (prefix, sub, mmyy)
            self.buffers.setdefault(key, []).append(part.drop(["_out_prefix", "_out_sub", "_mmyy"]))
            self.counts[key] = self.counts.get(key, 0) + part.height
            if self.counts[key] >= self.flush_rows:
                self.flush(key)

    def flush(self, key: Tuple[str, str, str]) -> None:
        frames = self.buffers.pop(key, [])
        self.counts.pop(key, None)
        if not frames:
            return
        out = pl.concat(frames)
        prefix, sub, mmyy = key
        dest = self.out_dir / prefix / sub / mmyy
        dest.mkdir(parents=True, exist_ok=True)
        out.write_parquet(dest / f"{uuid.uuid4()}.parquet")
        self.files_written += 1
        self.rows_written += out.height

    def flush_all(self) -> None:
        for key in list(self.buffers.keys()):
            self.flush(key)


def read_lines_chunked(path: Path, chunk_size: int):
    buf: List[str] = []
    with open(path, errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            buf.append(line)
            if len(buf) >= chunk_size:
                yield buf
                buf = []
    if buf:
        yield buf


def ingest_file(path: Path, item_type: str, args, writer: PartitionWriter, seen: set,
                stats: Dict[str, Any]) -> None:
    file_rows = file_kept = file_dupes = file_bad = 0
    for lines in read_lines_chunked(path, args.chunk_size):
        file_rows += len(lines)
        series = pl.Series("json_str", lines, dtype=pl.Utf8)
        struct = series.str.json_decode(dtype=pl.Struct(SCHEMA))
        df = pl.DataFrame(struct.drop_nulls()).unnest("json_str")
        file_bad += len(lines) - df.height
        if df.height == 0:
            continue

        df = normalize(df, item_type)

        # cross-run + cross-file dedupe on bare id (reddit ids are unique across items)
        ids = df["id"].to_list()
        keep = [bool(i) and i not in seen for i in ids]
        if not all(keep):
            df = df.filter(pl.Series(keep))
            file_dupes += len(ids) - df.height
        seen.update(i for i, k in zip(ids, keep) if k and i)

        df = apply_filters(df, args.min_engagement)
        if df.height == 0:
            continue

        df = df.with_columns([
            pl.col("sanitized_prefix").alias("_out_prefix"),
            pl.col("subreddit").map_elements(sanitize_for_filesystem, return_dtype=pl.Utf8).alias("_out_sub"),
            pl.col("mmyy").alias("_mmyy"),
        ])
        writer.add(df)
        file_kept += df.height
        gc.collect()

    stats["rows"] += file_rows
    stats["kept"] += file_kept
    stats["dupes"] += file_dupes
    stats["bad_json"] += file_bad
    print(f"[ingest] {path.parent.name}/{path.name}: {file_rows:,} rows -> {file_kept:,} kept, "
          f"{file_dupes:,} dupes, {file_bad:,} bad json")


def main() -> None:
    ap = argparse.ArgumentParser(description="Ingest Arctic-Shift JSONL dumps into processed/ Parquet.")
    ap.add_argument("--source", required=True, help="Reddit dir containing comments/ and/or posts/ subfolders.")
    ap.add_argument("--out", default=str(ROOT / "data" / "lake" / "processed"), help="Output processed/ dir.")
    ap.add_argument("--datatype", choices=["both", "comments", "posts"], default="both")
    ap.add_argument("--only", default=None, help="Comma-separated subreddit file stems to limit to.")
    ap.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK, help="Lines per JSON-decode chunk.")
    ap.add_argument("--flush-rows", type=int, default=50_000, help="Flush a partition file at N buffered rows.")
    ap.add_argument("--min-engagement", type=float, default=5.0)
    ap.add_argument("--force", action="store_true", help="Reprocess files even if unchanged.")
    args = ap.parse_args()

    source = Path(args.source).expanduser()
    out_dir = Path(args.out).expanduser()
    dirs = []
    if args.datatype in ("both", "comments"):
        dirs.append((source / "comments", "comment"))
    if args.datatype in ("both", "posts"):
        dirs.append((source / "posts", "submission"))
    dirs = [(d, t) for d, t in dirs if d.is_dir()]
    if not dirs:
        sys.exit(f"No comments/ or posts/ folder under {source}")

    only = {s.strip().lower() for s in args.only.split(",")} if args.only else None

    t0 = time.time()
    print(f"[ingest] source={source} -> out={out_dir} | datatypes={[str(d.name) for d, _ in dirs]}")
    seen = set() if args.force else existing_ids(out_dir)
    print(f"[ingest] {len(seen):,} ids already in the lake (dedupe base)")

    state = load_state()
    writer = PartitionWriter(out_dir, args.flush_rows)
    stats: Dict[str, Any] = {"rows": 0, "kept": 0, "dupes": 0, "bad_json": 0, "files": 0, "skipped_files": 0}

    for folder, item_type in dirs:
        for path in sorted(folder.glob("*.jsonl")):
            if only and path.stem.lower() not in only:
                continue
            st = path.stat()
            key = str(path)
            prev = state["files"].get(key)
            out_tag = str(out_dir)
            if (not args.force and prev and prev.get("out") == out_tag
                    and prev.get("size") == st.st_size
                    and abs(prev.get("mtime", 0) - st.st_mtime) < 1e-6):
                stats["skipped_files"] += 1
                continue
            ingest_file(path, item_type, args, writer, seen, stats)
            state["files"][key] = {"size": st.st_size, "mtime": st.st_mtime,
                                   "out": out_tag, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            stats["files"] += 1

    writer.flush_all()
    stats["files_written"] = writer.files_written
    stats["rows_written"] = writer.rows_written
    stats["elapsed_s"] = round(time.time() - t0, 1)
    state["totals"] = stats
    save_state(state)

    print(f"\n[ingest] done in {stats['elapsed_s']}s — {stats['rows']:,} rows read, {stats['kept']:,} kept "
          f"({stats['dupes']:,} dupes, {stats['bad_json']:,} bad json, {stats['skipped_files']} files skipped)")
    print(f"[ingest] wrote {stats['files_written']} parquet parts, {stats['rows_written']:,} rows -> {out_dir}")
    print(f"[ingest] state -> {STATE_FILE}")


if __name__ == "__main__":
    main()
