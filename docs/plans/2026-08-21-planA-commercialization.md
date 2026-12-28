# Plan A — Commercialization Strategy: From Reddit-Dependent to Clean-Provenance Product

**Date:** 2026-08-21
**Status:** Draft for review
**Decision locked with owner:** Hybrid strategy — the existing Reddit-derived corpus becomes internal R&D only; the product relaunches on newly sourced, legally usable data.

---

## 1. Problem Statement

Business Finder currently mines ~3TB of Reddit post/comment dumps, clusters pain points semantically, and sells LLM-generated business plans via a Laravel SaaS. Reddit's ToS prohibits commercial use of its content without a license:

- Commercial API floor is reportedly ~$12K/month (approval-gated, no self-serve).
- ML/AI training on Reddit content requires a separate data licensing agreement.
- Reddit actively enforces: it sued Anthropic (CA Superior Court) and Perplexity (SDNY).

Selling plans derived from unlicensed Reddit content is not viable at scale. The strategic question is how to keep the product, the pipeline investment, and the momentum while changing what legally feeds it.

### The honesty line (read this once)

The legitimate version of "profitable without saying it comes from Reddit" is a product that **genuinely does not come from Reddit anymore**. Rebranding the existing corpus while keeping Reddit provenance hidden would still be a ToS breach and a misrepresentation risk — and the generated plans are derivative works of source content, so they inherit the problem. This plan therefore changes the *inputs*, not the *labels*. Everything below is built on that principle.

*(Not legal advice; confirm final positioning with a lawyer before the paid relaunch.)*

---

## 2. What the Research Says (Summary)

Full landscape research is summarized here; key facts drive the strategy.

| Fact | Implication |
|---|---|
| Reddit licensing ≈ $12K/mo floor + approval gate | Not economic for an indie SaaS. Rules out "license from Reddit" as primary path. |
| Derived aggregate insights (clusters, sentiment, trend velocity) = low legal risk; verbatim redistribution = high risk | Sell **signals**, never content. |
| Government/open data (SEC EDGAR, USPTO, FDA, CPSC, data.gov, data.europa.eu) is public domain, commercial use OK | Free Tier-0 foundation. |
| Hacker News Firebase API permits commercial use; GitHub issues/discussions broadly permissive | High-signal tech/SaaS sources at $0. |
| App store reviews accessible via licensed aggregators (DataForSEO ~pay-per-record, Bright Data ~$0.0025/record) | Paid Tier-1 expansion when revenue justifies. |
| Review platforms: Capterra permissive (quote w/ attribution), G2 needs Professional plan+, Trustpilot Enterprise-only | Partnership-gated Tier-2. |
| Precedents: Exploding Topics ($39–249/mo + $1–4K/mo API), Glimpse ($71/mo), SparkToro ($50/mo), GummySearch ($29/mo) | Market accepts multi-source signal products in this price band. All are multi-source; none sell raw content. |

Sources: redditinc.com/policies/data-api-terms · reuters.com (Google deal, Feb 2024) · hiQ v. LinkedIn, 31 F.4th 1180 (9th Cir. 2022) · dataforseo.com/apis/reviews-api · brightdata.com/pricing/datasets · docs.github.com/site-policy · github.com/HackerNews/API · explodingtopics.io / sparktoro.com pricing pages.

---

## 3. Strategy: Four Pillars

### Pillar 1 — Multi-source data foundation (the moat)

Re-point ingestion at tiered sources. The existing Rust/Python pipeline is source-agnostic after Phase-1 normalization (everything becomes the same normalized Parquet schema), so **only ingestion adapters change; the entire downstream stays**.

| Tier | Sources | Cost | Notes |
|---|---|---|---|
| **0 — free & permissive** | Hacker News (Firebase API), GitHub issues/discussions, SEC EDGAR, USPTO, FDA adverse events, CPSC recalls, data.gov / data.europa.eu, Common Crawl | $0 | Launch set. HN+GitHub alone cover the tech/SaaS niche deeply — which matches the product's stated focus. |
| **1 — cheap licensed** | App Store / Google Play reviews via DataForSEO or Bright Data; Diffbot extracts | ~$0.0025/record | Add when MRR justifies; strongest for mobile/B2C signals. |
| **2 — partnership-gated** | G2 Data API (Professional plan+), Capterra (attribution quoting), Trustpilot Enterprise, Product Hunt (written approval) | Contract-based | Phase 3+; pursue after traction. |

Every record carries provenance metadata (`source`, `source_url`, `license_class`, `fetched_at`) from day one — this is what makes the clean product defensible and auditable.

### Pillar 2 — Sell signals, not content

Shift the product surface from "AI-generated business plans" (derivative, hallucination-prone, commoditizing fast) to **demand-signal intelligence**:

- **Pain-point clusters** with evidence *links out* to public sources (never reproducing text).
- **Trend velocity**: month-over-month conversation growth per topic/niche.
- **Demand scores & category heatmaps**; emerging-niche alerts.
- **Business plans become a premium add-on**, generated from the clean corpus, labeled AI-generated, with citations to public evidence.

This mirrors how Exploding Topics/SparkToro structure offers — analysis, not data resale.

### Pillar 3 — Business model (pricing ladder)

| Plan | Price | Contents |
|---|---|---|
| Free | $0 | Weekly digest, top-N trending niches (PLG + SEO capture) |
| Pro | $49/mo | Full signal database, alerts, CSV export |
| Team | $149/mo | Seats, workspaces, saved searches |
| API / Data | $500–2,000/mo | Signal feeds, webhooks, bulk access |

At-scale levers: every cluster renders as an indexable SEO page ("X complaints trend" pages); free tier feeds the funnel; API tier sells the same data twice.

### Pillar 4 — Phased migration

| Phase | When | Actions |
|---|---|---|
| **0 — Quarantine** | now | Move Reddit-derived outputs out of customer reach: audit the Laravel app for any Reddit-derived content shown to users (plans, quotes, permalinks) and redact/remove. Reddit corpus moves to internal-only storage. |
| **1 — Re-source** | weeks 1–4 | Build Tier-0 adapters (HN, GitHub, gov datasets) emitting the existing normalized Parquet schema → run the full downstream pipeline unchanged. *(Depends on Plan B's adapter interface — build them together.)* |
| **2 — Relaunch** | weeks 4–8 | Regenerate clusters + plans from clean sources; relaunch site on new corpus; demote Reddit corpus to an evaluation harness (see §4). |
| **3 — Scale** | months 2–6 | Add Tier-1 paid sources; launch API tier; start SEO flywheel; begin Tier-2 partnership conversations. |

---

## 4. Role of the Existing Reddit Corpus (Internal R&D Only)

Allowed uses (non-shipped artifacts):

1. **Prompt/taxonomy engineering**: tune clustering summaries, viability scoring prompts, and category taxonomies against 3TB of dense real-world signal.
2. **Evaluation benchmark**: frozen Reddit-derived cluster set becomes the gold-standard test set to verify the new-source pipeline detects equivalent-quality signals ("recall parity check").
3. **Schema/backfill testing**: safe fixture data for pipeline development (pairs with Plan B's golden-file tests).

Hard limits:

- ❌ Never shown, sold, or exposed to customers.
- ❌ Never used to train/fine-tune models that ship (Reddit ToS bans ML training without license — a fine-tuned model is a derivative artifact).
- ❌ Never mixed into the production corpus, even partially.

---

## 5. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Signal quality drops vs Reddit's breadth | Multi-source fusion; HN+GitHub+gov data cover B2B/SaaS deeply. Use the Reddit eval harness to measure parity before relaunch. |
| Licensed review data costs | Start Tier-0 ($0). Add paid sources only when MRR covers them. |
| Existing subscribers see content change | Grandfather with clear comms ("data refresh from broader sources"); or quietly sunset old corpus if user base is small. |
| Residual legal exposure | Sell aggregates + outbound links only; never verbatim text; lawyer review before launching the API tier. |
| Gemini generation cost at scale | Plans are premium-tier only; spend caps per run (see Plan B §7). |

---

## 6. Success Criteria

- [ ] Zero Reddit-derived artifacts reachable from the production app (audited).
- [ ] Production corpus ≥ 95% Tier-0/1 sourced, each row carrying provenance metadata.
- [ ] Relaunch live with Free/Pro/Team tiers; first 10 paying Pro customers.
- [ ] Eval harness shows new-corpus cluster quality ≥ baseline (measured against frozen Reddit benchmark).
