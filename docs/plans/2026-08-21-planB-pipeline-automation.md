# Plan B — Automated Monthly Pipeline: One Command, Zero Intervention

**Date:** 2026-08-21
**Status:** Draft for review
**Decisions locked with owner:** Hybrid refresh (incremental ingest/embed, threshold-triggered re-cluster + selective regeneration) · Runs on the local Mac (MPS for embeddings) · Fully unattended monthly operation.

---

## 1. Problem Statement

The extraction/computation pipeline works but is operationally fragile:

- **14+ manually-invoked stages** across 7 Rust crates and ~15 Python scripts, with no orchestration tying them together.
- **3 duplicate implementations per phase** (Rust-ONNX vs Python-PyTorch vs monolithic scripts), using *different models* per duplicate.
- **Hardcoded paths in ~20 files** (`/Volumes/2TBSSD/reddit/*`, Azure Redis URL baked into ~10 files, absolute dev-machine paths in Rust `constants.rs`).
- **Redis queues are the only coordination** — nothing knows "phase 3 done → start phase 4".
- **State scattered across 10+ checkpoint JSON files** with inconsistent formats.
- A **legacy pipeline in `src/`** (Postgres/Qdrant, different server) still lives in the repo.

Goal: drop a new monthly dump into an inbox and have data flow to the searchable product with zero manual commands — resumable, idempotent, observable.

---

## 2. Current-State Map (verified against code)

| # | Stage | Lang | Input → Output | Today's trigger |
|---|---|---|---|---|
| 1 | Ingest `.zst`→Parquet | Rust (+dup Py) | `raw/` → `intermediate/{prefix}/*.parquet` | manual `cargo run` |
| 1.5 | Compaction | Py (`main.py`) | intermediate → compacted (1M rows) | manual |
| 1.5b | Partition by subreddit/mmyy | Rust/Py (dup) | intermediate → `processed/{prefix}/{sub}/{mmyy}/` | manual |
| 2 | NLP classify (zero-shot) | Rust ONNX + 2 Py dups | processed → `is_idea`, `nlp_top_score` via Redis queues | 3 manual processes |
| 3 | Conversation chains | Rust | processed(`is_idea=true`) → `chains/{prefix}/{sub}/chains.parquet` | manual |
| 4a-b | Embeddings (MiniLM 384-dim) | Rust ONNX + Py MPS (dup) | chains → `embeddings/...` via Redis | 2+ manual processes |
| 4c-d | UMAP+HDBSCAN clustering | Py (3 variants) | embeddings → `clusters/{prefix}/{sub}/clustered.parquet` | manual ingestor+worker |
| 5 | Idea synthesis (Gemini Flash Lite) | Py asyncio | clusters → `ideas/{sub}/ideas.parquet` | manual |
| 6 | Business plans (Gemini) | Py asyncio | ideas → `business_plans/{sub}/plans_*.parquet` | manual |
| — | Merge plans+ideas | Py | both → `merged_dataset/{sub}_merged.parquet` | manual |
| 7 | Elasticsearch indexing | Py (2 variants) | merged/plans → ES `business_plans` index | manual |

Storage is entirely Parquet on one external volume; Postgres serves only Laravel; Azure Redis coordinates workers; ONNX models live in `models/onnx/{minilm,zeroshot}`.

---

## 3. Design Principles

1. **One orchestrator, one DAG.** A single entrypoint walks stages in dependency order. No stage knows about the next.
2. **One implementation per stage.** Pick the best variant, delete the rest (incl. legacy `src/`). Rationale per choice in §5.
3. **Config-driven everything.** One `pipeline.toml` + `.env`; every path/model/queue becomes a config key. Zero hardcoded volumes.
4. **Manifest = single source of state.** A DuckDB manifest replaces all scattered checkpoint JSONs and Redis-as-coordination. Idempotency: a stage skips if its output fingerprint already exists.
5. **Hybrid refresh semantics** (locked decision): incremental ingest/filter/embed per month; re-cluster only on drift; regenerate only new/materially-changed clusters.
6. **Local-first execution.** Orchestrator-managed subprocess pools replace distributed Redis workers. Redis becomes optional (kept only if future scale-out needs it).
7. **Source-agnostic adapters.** Ingestion is pluggable from day one — this is the shared seam with Plan A (Reddit adapter today; HN/GitHub/gov adapters tomorrow).

---

## 4. Target Architecture

```
pipeline.toml                  # all paths, models, thresholds, spend caps
.env                           # secrets only (GOOGLE_API_KEY, etc.)

data/
  inbox/YYYY-MM/*.zst          # DROP POINT — watcher picks up new months
  lake/
    raw/            intermediate/     processed/    chains/
    embeddings/     clusters/         ideas/        plans/

state/manifest.duckdb          # lineage + job state (replaces checkpoints + Redis coordination)

py_pipeline/                   # unified package "pipeline"
  orchestrator.py              # DAG runner (~300 LOC), CLI: run / resume / status / backfill
  manifest.py                  # DuckDB schema + fingerprinting
  stages/
    ingest.py       partition.py    classify.py   chain.py
    embed.py        cluster.py      synthesize.py generate.py   index.py
  adapters/
    reddit_zst.py   hn.py           github.py     gov.py        # Plan A seam
rust/                          # kept: phase1_ingestor, phase3_chains,
                               # + phase2_consumer/writer (de-queued in M2, see §5)
```

### Manifest schema (DuckDB)

```sql
runs(run_id, month, started_at, finished_at, status, trigger)
stage_runs(run_id, stage, input_fingerprint, status, rows_in, rows_out,
           error, started_at, finished_at, log_path)
items(item_id PRIMARY KEY, source, first_seen_month, content_hash)  -- dedupe across dumps
clusters(cluster_key, subreddit, member_hash, centroid_fp, last_clustered_at,
         drift_score, plan_uuid, plan_state)  -- drives selective regeneration
```

Idempotency rule: `stage_runs` has a unique key on `(stage, input_fingerprint)` — rerunning a completed month is a no-op.

---

## 5. Stage Consolidation Decisions

| Stage | KEEP | DELETE | Why |
|---|---|---|---|
| Ingest | **Rust `phase1_ingestor`** (byte-offset checkpointing, Rayon) | `py_pipeline/phase1_ingestion.py` | Fastest, battle-tested on 3TB |
| Partition | **Rust phase-2 inside ingestor** | `phase1_5_partitioning.py`, `main.py` compaction | Fold compaction into partitioner — one less stage |
| Classify | **Rust ONNX consumer+writer** (xtremedistil-l6-h256 zeroshot) | `phase2_nlp.py`, `phase2_consumer.py` (PyTorch/MobileBERT) | CPU-friendly on Mac, no Python model deps; orchestrator spawns it as subprocess |
| Chains | **Rust `phase3_chains`** | — | Already solid |
| Embed | **Python `phase4_worker.py` core** (PyTorch MPS, MiniLM) | `rust/phase4_worker`, `phase4_analytics.py` | MPS batching is the right fit for local Mac; batched in-process instead of queue-per-file |
| Cluster | **`phase4_clusterer.py` core** (UMAP+HDBSCAN) | `_worker/_ingestor` variants | Drift logic added (§6); orchestrated directly |
| Synthesize+Generate | **Merge phase5+phase6 into one `synthesize.py`** | separate scripts | Same async Gemini engine, one retry/rate-limit layer, one spend cap |
| Index | **Fold merge into `index.py`** (ES 8 mapping from `phase7_2`) | `phase7_indexing.py` | Merge is just a join before bulk-index |
| Legacy `src/` pipeline | — | **Delete entire legacy set** (`data_ingestion.py`, `embedding_and_clustering.py`, `business_plan_generation.py`; keep `api_server.py` only if still serving traffic) | Dead code referencing another server |

Rust crates to keep: `phase1_ingestor`, `phase3_chains`, plus the `phase2_consumer`/`phase2_writer` pair. **De-queue note:** those two currently read/write Azure Redis queues; in M2 they get a minimal `--work-file jobs.jsonl` input mode (the orchestrator materializes the job list the queue would have carried — roughly a 50-line change per crate). Azure Redis is then fully retired from the pipeline. Everything else in `rust/` is deleted or archived once parity is verified.

---

## 6. Hybrid Refresh Semantics (the core logic)

```
new dump month M arrives
 ├─ INGEST (incremental): stream .zst → parquet; skip items whose ID exists in `items`
 │    (monthly Reddit dumps overlap prior months; dedupe by item id + content hash)
 ├─ PARTITION: only new/changed files repartitioned (fingerprint check)
 ├─ CLASSIFY: only unclassified rows scored; labels written back atomically
 ├─ CHAIN: rebuilt incrementally per subreddit-month shard
 ├─ EMBED: only unseen chain items embedded (384-dim, MPS batch)
 ├─ CLUSTER (drift-gated):
 │    drift = share of new points assigned to HDBSCAN noise / low-confidence
 │    drift < THRESHOLD (default 0.15)  → assign new points to nearest existing cluster
 │    drift ≥ THRESHOLD               → full re-cluster of that subreddit
 ├─ SYNTHESIZE/GENERATE (selective):
 │    plan_state ∈ {new_cluster, member_hash_changed, centroid_drift > ε} → (re)generate
 │    else → keep existing plan, bump `last_refreshed`
 └─ INDEX: incremental ES bulk upsert by plan UUID (no more drop-and-recreate)
```

Thresholds live in `pipeline.toml` (`cluster.drift_threshold`, `cluster.centroid_epsilon`). Guardrail: per-run Gemini spend cap (`llm.max_spend_usd`) — synthesize stage stops enqueueing when cap hit and marks remainder `pending_next_run`.

---

## 7. Unattended Operation

- **Arrival**: `fswatch`/launchd watches `data/inbox/`; a complete month folder triggers `pipeline run --month YYYY-MM`. Manual download stays acceptable initially; auto-download can be added later as another adapter.
- **Scheduling**: launchd plist (macOS-native) runs `pipeline run --all-pending` nightly at 02:00 — catches manually dropped dumps without a watcher dependency.
- **Failure handling**: per-stage retry (2×, exponential); failed stage → `status=failed` in manifest; run halts safely; `pipeline resume` continues from last good fingerprint. Crash-safe: every stage writes outputs atomically (tmp→rename) before marking done.
- **Notifications**: end-of-run summary (rows in/out, new clusters, plans generated, $ spent, errors) via email/webhook/Telegram (configurable).
- **Post-run**: ES auto-index + Laravel-facing store refresh; `pipeline status` CLI reads the manifest for a one-glance health view.

---

## 8. Delivery Milestones

| Milestone | Scope | Exit criteria |
|---|---|---|
| **M1 — Wrap (week 1)** | `pipeline.toml` + manifest DB + orchestrator skeleton invoking EXISTING binaries/scripts unchanged, in order, with fingerprints | `pipeline run --month X` executes current pipeline end-to-end with zero manual steps; rerun = no-op |
| **M2 — Dedupe (week 2)** | Delete duplicate implementations per §5; kill hardcoded paths; incremental ingest w/ `items` dedupe | Only chosen impls remain; second month ingests only delta rows |
| **M3 — Hybrid refresh (week 3)** | Drift-gated clustering + selective regeneration + spend caps | Subreddit with small delta doesn't re-cluster or regenerate; drifted one does |
| **M4 — Unattended (week 4)** | launchd + inbox watcher + notifications + incremental ES + status CLI | Drop dump → walk away → next morning ES updated, summary email received, zero commands typed |

Each milestone ships independently usable value; M1 alone removes most operational pain.

---

## 9. Testing Strategy

- **Golden-file tests**: tiny synthetic dump fixture (100 posts incl. a known thread chain) → assert exact parquet outputs per stage.
- **Idempotency test**: run same month twice → identical manifest state, zero reprocessing.
- **Crash-recovery test**: SIGKILL mid-stage → `resume` completes correctly, no partial files (atomic-rename guarantee).
- **Drift unit tests**: synthetic embedding sets above/below threshold → correct gate decision.
- **Dedup test**: overlapping dumps → `items` table shows no double-count.
- **Rehearsal**: real previous-month dump run twice before trusting automation.

---

## 10. Explicit Non-Goals (YAGNI)

- No Airflow/Dagster/Prefect — a 300-LOC DAG runner over DuckDB is enough for one machine; migrating later is mechanical because stages are pure functions of fingerprints.
- No Kubernetes/cloud — locked decision: local Mac.
- No multi-machine worker distribution — Redis queues retire unless scale-out returns.
- No schema changes to downstream artifacts — Laravel app keeps reading the same ES index shape.

## 11. Success Criteria

- [ ] New monthly dump → fully updated ES + product data with **zero human commands**.
- [ ] Re-running any month is a no-op (idempotent).
- [ ] Any failure resumes with one command; no corrupted/partial state ever visible downstream.
- [ ] Codebase: one implementation per stage; zero hardcoded machine paths; legacy `src/` pipeline removed.
- [ ] Monthly LLM spend ≤ configured cap, reported in every run summary.
