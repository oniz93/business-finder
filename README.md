# Business Finder: Institutional-Grade SaaS Ideation Engine

**Harnessing 3TB of organic market data to identify, validate, and blueprint the next generation of SaaS.**

Business Finder is a high-performance data platform that transforms millions of Reddit conversations into actionable, AI-generated business plans. By combining a distributed Rust/Python ETL pipeline with state-of-the-art NLP and Generative AI, we skip the guesswork of market validation and deliver data-backed SaaS blueprints for solo founders and enterprise teams.

---

## 🚀 The Tech Stack: Performance at Scale

Business Finder is engineered for massive data throughput and precision analysis.

### ⚙️ Data Engineering & ETL (Rust/Python)
*   **High-Speed Ingestion (Rust):** A custom multi-threaded ingestor built with **Rust**, **Rayon**, and **Polars** that stream-processes 3TB+ of Zstandard-compressed Reddit data. It features robust checkpointing, sub-millisecond JSON-to-Parquet normalization, and memory-efficient chunking.
*   **Distributed Processing (Dask):** Utilizes **Dask Bag** to parallelize rule-based heuristic filtering across 20+ CPU cores, reducing noise by 95% before expensive NLP stages.
*   **NLP & Deep Learning:** 
    *   **Phase 2 Classification:** DistilBERT model (HuggingFace Transformers) to isolate "pain points" and "ideas."
    *   **Phase 4 Clustering:** GPU-accelerated **sentence-transformers** (MPS/CUDA) generate high-dimensional embeddings, followed by **HDBSCAN (RAPIDS cuML)** for massive-scale semantic clustering.
*   **Asynchronous AI Generation:** Leverages **Google Gemini 1.5 Pro/Flash** via a custom `asyncio` orchestration layer with intelligent rate-limiting and concurrency management (1,000+ RPM) to generate full-stack business plans in parallel.

### 🌐 Web Platform (PHP/Laravel)
*   **Backend:** **Laravel 12** on **PHP 8.4**, utilizing **Livewire 3** for reactive, SPA-like experiences without the overhead of heavy JS frameworks.
*   **Search Infrastructure:**
    *   **Elasticsearch 8.x:** Full-text keyword search for rapid discovery across thousands of plans.
    *   **Qdrant:** High-performance vector database for semantic/similarity search, enabling "find similar ideas" functionality.
*   **Real-time:** **Laravel Reverb** for WebSocket-based live updates during plan generation.
*   **Storage & Caching:** **PostgreSQL 16** for relational data; **Redis** for job queues and distributed caching.

---

## 🏗️ System Architecture

```mermaid
graph TD
    subgraph "ETL Pipeline (High Performance)"
        A[Raw 3TB Reddit .zst] -->|Rust Ingestor| B[Normalized Parquet]
        B -->|Dask + DistilBERT| C[Filtered Pain Points]
        C -->|GPU Embeddings| D[Semantic Clusters]
        D -->|Async Gemini 1.5| E[Business Plans]
    end

    subgraph "Hybrid Storage Layer"
        E -->|Vector Store| F[Qdrant]
        E -->|Document Store| G[Elasticsearch]
        E -->|Relational| H[PostgreSQL]
    end

    subgraph "Web Interface (Laravel 12)"
        I[Livewire Dashboard] --> G
        I --> F
        I --> H
    end
```

---

## 🛠️ Key Features

*   **Validated Idea Discovery:** Search business plans by niche, viability score, and solo-entrepreneur friendliness.
*   **AI-Generated Blueprints:** Every plan includes an executive summary, TAM/SAM/SOM analysis, go-to-market strategy, and 3-year financial projections.
*   **Solo-Viability Scoring:** Proprietary AI scoring that evaluates if a business can be realistically launched and scaled by a single technical founder.
*   **Trend Velocity:** Identify emerging problems before they become saturated by monitoring conversation frequency shifts.
*   **Interactive Plan Editor:** Custom workspace to refine and pivot AI-generated plans.

---

## 📈 Performance Benchmarks

*   **Ingestion Speed:** ~450MB/s sustained throughput per worker (Rust).
*   **Filtering Efficiency:** 1.2M records/sec throughput on heuristic CPU filters.
*   **Clustering Scalability:** Successfully clustered 10M+ embeddings using GPU-accelerated HDBSCAN in < 15 minutes.
*   **Generation Concurrency:** 50+ concurrent business plans generated per minute via async Gemini API.

---

## 🏁 Quick Start

### Infrastructure
```bash
docker-compose up -d # Spins up Postgres, Redis, Elasticsearch, Qdrant
```

### Data Pipeline
```bash
# Set up Rust ingestor
cd rust/phase1_ingestor && cargo build --release
# Run Python pipeline
pip install -r requirements.txt
python main.py
```

### Web Application
```bash
cd web
composer install && npm install && npm run build
php artisan migrate
php artisan serve
```

---

*Built for founders who build with data.*
