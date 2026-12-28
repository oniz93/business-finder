# Plan C — TypeSafe System One Qualification Layer (Phase 2.5)

**Date:** 2026-09-18
**Status:** Implemented & live-tested on the current corpus (§7) — pending review
**Artifacts:** `py_pipeline/phase2_typesafe.py` · `py_pipeline/phase1_jsonl_ingest.py` · `tests/test_typesafe_decide.py` · `tests/generate_typesafe_fixture.py`
**Companion:** the marketing-research variant of this pipeline (LLM_Wiki → `reddit/typesafe_pipeline/`) proved the pattern first; this plan brings the same structure inside Business Finder, aligned with Plan B's stage architecture.

---

## 1. The gap this closes

Phase 2's local zero-shot NLI (MobileBERT / xtremedistil) is free and fast, but:

- binary labels (`pain_point` / `idea`) with a single **uncalibrated** score;
- no notion of specificity, demand, software-shapeability, or solo-founder fit;
- its *least confident* rows are exactly the ones that need a smarter judge;
- downstream **Gemini generation is expensive** — low-quality rows are expensive noise (Plan B §6 already wants selective regeneration).

TypeSafe's System One API (Jev) returns typed, calibrated answers to several **atomic questions in one fast request per row** — the right tool for a precision layer on top of the cheap bulk filter.

## 2. Where it sits (pipeline DAG)

```
phase1 heuristics (phase1_jsonl_ingest or .zst ingestor)
   → phase2 local ONNX (optional on fresh JSONL data)
   → [phase 2.5 TypeSafe]  ← this
   → phase3 chains → phase4 embed/cluster → phase5 ideas → phase6 plans → phase7 ES
```

Cascade principle: pay for precision only where it changes decisions — never on the full corpus.

## 3. The battery — six atomic questions, one request per row

| id | type | gates / feeds |
|---|---|---|
| `signal_type` | Choice (7) | pain_point / business_idea / feature_request / wishful / question / discussion / promo_spam |
| `business_relevance` | Score (4) | specificity ladder; `>=1.5` required to qualify |
| `is_software_shapeable` | Noul | software vs physical/service — mirrors the product's "Is SaaS" facet |
| `solo_founder_fit` | Noul | mirrors "Solo Entrepreneur Possible" |
| `demand_signal` | Noul | willingness to pay / repeated costly pain |
| `spam_or_promo` | Noul | junk gate |

All six are evaluated in parallel against the same state; the code (`decide()`) does the combining. Thresholds live in ONE dict (`TH`) at the top of the module — retune there, not in prompts.

## 4. Modes & write-back

- `--mode borderline` **(default)** — rows where the local model is uncertain (`nlp_top_score` in `[--score-lo, --score-hi]`, default 0.30–0.80).
- `--mode all` — every `cpu_filter_is_idea` row. **Use this for freshly JSONL-ingested data** (no `nlp_top_score` yet).
- `--mode everything` — unfiltered (calibration runs).
- `--fraction` random subsample · `--limit` hard cap (**global across subreddits**) · `--max-tokens` budget stop.
- New columns written back into the same Parquet partitions: `ts_signal_type, ts_confidence, ts_relevance, ts_saas, ts_solo_fit, ts_demand, ts_spam, ts_pain_point, ts_idea, ts_qualified, ts_low_confidence, ts_priority, ts_model, ts_at`.
- **Refined `is_idea`** (opt-out with `--no-update-is-idea`): rescues false negatives, removes false positives — only for evaluated rows. Flips are counted in the run summary.
- Idempotent: rows with `ts_at` are skipped (`--redo` to force). Atomic tmp-dir → rename rewrites, same convention as `phase2_nlp.py` / Plan B §7.

## 5. Cost model (measured, not estimated)

- **~1.2–1.5K tokens per row** (three live runs: 1,424 / 1,235 / 1,361 tok avg).
- Candidate volume is knowable for free: `--dry-run` prints exact candidate counts per subreddit.
- Projection = candidates × ~1.3K tokens. Guardrails: `--dry-run` → `--limit` pilot → phased runs; `--max-tokens` stops enqueueing at the cap.

## 6. Plan A / Plan B alignment

- **Source-agnostic:** operates purely on the normalized schema — any Plan A adapter (HN, GitHub, gov) that emits the same columns inherits the layer unchanged.
- **Plan B stage contract:** destined to become `stages/qualify.py`; stage fingerprint = (mode, band, model, input fingerprint).
- **Plan A parity harness:** run the same battery over new-source items to compare the signal mix against the frozen Reddit benchmark.

## 7. Verification (live, 2026-09-18)

- **Unit tests:** `python3 tests/test_typesafe_decide.py` → 18/18 passed.
- **Fixture run:** 33 rows → 19 borderline candidates → live: 14 qualified, +1 rescued / −6 removed `is_idea`, avg 1,235 tok/call, 0 errors.
- **Real corpus run:** 4,236,264 rows ingested → 3,230,392 kept → 288 parquet parts (`data/lake/processed`, 80 s); dry-run sized **403,988 candidates** (`--mode all`); live pilot on `retail`+`marketing`: 40 calls, 0 errors, 2 qualified, avg 1,361 tok/call.
- **Marketing variant pilot** (same architecture, 5-question battery): avg 1,424 tok; 1 accepted / 4 review / 15 dropped.

## 8. Runbook

```bash
# -1) ingest the current JSONL corpus (LLM_Wiki dumps) into the lake — re-runnable
#     after each downloader run; ids already in the lake are never duplicated
python py_pipeline/phase1_jsonl_ingest.py \
    --source ~/Documents/LLM_Wiki/reddit --out data/lake/processed

# 0) one-time: SDK + key
pip install typesafe-sdk==0.7.0          # already added to requirements.txt
# key: TYPESAFE_API_KEY in repo .env (set 2026-09-18)

# 1) free: size the work (fresh JSONL data → use --mode all; after phase2 runs → omit for borderline)
python py_pipeline/phase2_typesafe.py --data-dir data/lake/processed --dry-run --mode all

# 2) pilot one subreddit (recommended first)
python py_pipeline/phase2_typesafe.py --data-dir data/lake/processed \
    --subreddits retail --mode all --limit 500 --concurrency 8

# 3) phased production runs (resumable: re-run skips rows with ts_at)
python py_pipeline/phase2_typesafe.py --data-dir data/lake/processed --mode all --max-tokens 2000000
```

Local Mac note: run under a Python ≥ 3.10 env (e.g. `uv run --python 3.12 --with polars --with duckdb --with pyarrow --with typesafe-sdk python ...`).

## 9. Next hooks (not in this change)

1. **Phase 5.5 — plan-field verification gate:** TypeSafe checks Gemini-emitted fields (`is_saas`, `is_solo_entrepreneur_possible`, viability band) on synthesized ideas before ES indexing; confidence-gated (thousands of calls, cheap relative to generation).
2. **ES velocity surfaces** can order by `ts_priority` once backfilled.
3. **A/B measurement:** run `--mode all` on one dense subreddit and compare chain/cluster quality against a frozen baseline (Plan A §4 harness).

## 10. Current dataset & ingest path (2026-09-18)

The old 3TB `.zst` archives were deleted. The current working corpus is the LLM_Wiki Reddit dumps, downloaded with `LLM_Wiki/reddit/arctic_download.py` via the **Arctic Shift API** (`--after 2026-03-01`, 40 subreddits, both posts and comments):

| fact | value |
|---|---|
| source rows (comments + posts) | 4,236,264 |
| kept after normalize + filters | **3,230,392** → 288 Parquet parts (431 MB) in `data/lake/processed/` |
| ingest wall time | **80 s** (single process; polars `json_decode`) |
| TypeSafe candidates (`--mode all`) | **403,988** (~12.5% of kept) — ChatGPT 55.6K · smallbusiness 49.8K · StableDiffusion 28.9K top the list |
| full-pass projection | ≈ **525M tokens** (403,988 × ~1.3K) |

**Bridge:** `py_pipeline/phase1_jsonl_ingest.py` applies the same normalization and filters as `phase1_ingestion.py` (bot/mod exclusion, hype-pattern exclusion, engagement floor, `cpu_filter_is_idea` flags) but reads the Arctic-Shift JSONL layout (`{comments,posts}/*.jsonl`). It is:

- **idempotent by content** — ids already present in the lake are never duplicated, even if source files were re-downloaded or appended;
- **resumable** — files whose size+mtime are unchanged since the last run are skipped (state in `py_pipeline/checkpoint/phase1_jsonl_ingest_state.json`).

So while the downloader keeps adding rows, **just re-run the ingest** to catch up — 80 s on the current volume.
