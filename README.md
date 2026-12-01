<div align="center">

# MarketLens

**See your market differently.**

Competitive intelligence for modern retailers.

[![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](backend/requirements.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi&logoColor=white)](backend/requirements.txt)
[![Pydantic](https://img.shields.io/badge/Pydantic-2-E92063?logo=pydantic&logoColor=white)](backend/requirements.txt)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](frontend/package.json)
[![TypeScript](https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&logoColor=white)](frontend/package.json)
[![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)](frontend/package.json)
[![SQLite](https://img.shields.io/badge/SQLite-review%20store-003B57?logo=sqlite&logoColor=white)](docs/competitor-review.md)

[Overview](#overview) · [Capabilities](#key-capabilities) · [Screenshots](#product-screenshots) · [How it works](#how-it-works) · [Getting started](#getting-started) · [Current demo](#current-demo-and-validation) · [Limitations](#limitations-and-roadmap)

</div>

MarketLens finds the retailers competing with you, locates the products they sell that match yours,
and reads their current prices and stock status straight from their product pages. Every fact it
shows links back to the page it came from, with the exact text that supports it. AI models do the
searching and reading; deterministic code decides what counts as a match and which prices can be
compared.

The current demonstration runs on the catalogue of **Stompbox**, a UK musical-instrument retailer.

<p align="center">
  <img src="frontend/public/landing/overview.webp" alt="MarketLens Overview page showing exact matches, a match distribution bar and two price comparisons for a recorded run" width="900">
  <br>
  <sub><em>Overview of a recorded demo run (20 Nov 2026): exact matches across two competitors and the price comparisons that passed every eligibility check.</em></sub>
</p>

---

## Overview

### The problem

Knowing where you stand on price and range means answering, product by product: who else sells
this, is it really the same item, what does it cost there today, and can a customer buy it? Done by
hand, this is slow and error-prone. Done by naive automation, it confuses a left-handed guitar
with a right-handed one, a used item with a new one, or a "was" price with the current one.

### What MarketLens does

1. **Pick products** from your catalogue (up to five per run).
2. **Find competitors.** MarketLens reuses your known competitors and searches the web for other
   retailers selling the same kind of product.
3. **Review new domains.** Newly found companies are classified and queued; a person approves or
   rejects them before they are treated as trusted competitors.
4. **Search and read product pages** on approved competitor sites.
5. **Extract and verify.** Product identity, price and availability are extracted, and every value
   must be backed by a verbatim quote from the page.
6. **Match and compare.** Rule-based matching decides whether each listing is the exact product, a
   cosmetic variant, a similar alternative or not a match. Only verified, current prices for exact
   matches from benchmark competitors are compared with yours.
7. **Watch it happen** in a live dashboard, and open the evidence behind any result.

### Why it matters

- **Trustworthy comparisons.** A price difference appears only when the match, the price and the
  seller all pass explicit checks. Everything else is labelled, not hidden.
- **Traceable results.** Source URL, retrieval time and supporting quote are kept for each fact.
- **Human control where it counts.** New competitors need a reviewer's decision before they become
  price benchmarks.

---

## Key capabilities

| Capability | What it does |
|---|---|
| **Competitor discovery** | Reuses configured competitors and searches the web for further retailers selling the selected products. Company names and cited URLs must appear in the search evidence; nothing is invented. |
| **Classification and human review** | Each new domain gets a company type (retailer, specialist retailer, manufacturer, marketplace, directory, other) and a competitor class (Direct Competitor, Related Retailer, Needs Review). Reviewers approve or reject in the dashboard; decisions are versioned and persist between runs. |
| **Product search across competitor domains** | Global and domain-restricted searches. Only configured, reviewer-approved and (optionally, capped per run) automatically eligible domains are searched. Pending and rejected domains never are. |
| **Product information and price extraction** | Title, brand, model, SKU, specifications, current displayed price and currency, availability and product options are extracted from the retrieved page. |
| **Evidence-backed extraction** | Every extracted value needs a verbatim quote that code finds in the page text. Unsupported values stay empty with an explicit status. Was / RRP / finance / delivery amounts are excluded. |
| **Product matching and variant handling** | Deterministic checks on brand, model identifier, handedness, finish, string count, size, configuration, electronics, bundles and condition. Similar products are never labelled exact; uncertain cases go to review. |
| **Price-comparison eligibility** | A price is compared only if it is a valid, verified, current GBP price, on an exact match, from a benchmark-eligible competitor, for a comparable (new) condition. Alternative-product prices are shown separately and never compared. |
| **Live dashboard and review workflow** | Run products, follow seven pipeline stages over Server-Sent Events, review discovered domains, and inspect price, identity and source evidence per listing. |
| **Product images** | Catalogue and competitor listing images from each product's own page, served through a backend cache. Display only: images never influence a match. |

---

## Product screenshots

All screenshots come from a real recorded run in the Stompbox demonstration (20 Nov 2026). They
were captured before catalogue images were collected, so product thumbnails show placeholders.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="frontend/public/landing/products.webp" alt="Product Intelligence page comparing competitor listings for the Boss RC-5">
      <br><sub><b>Product Intelligence.</b> One catalogue product against each competitor listing: match status, condition, availability, validated price and the difference to Stompbox. Similar alternatives appear in a separate section without a difference.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="frontend/public/landing/evidence.webp" alt="Evidence drawer showing the verbatim price quote, source URL and retrieval time">
      <br><sub><b>Evidence drawer.</b> The verbatim page text behind a price, the source URL, retrieval time and how the comparison was calculated. Identity and source evidence are on the other tabs.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="frontend/public/landing/runs.webp" alt="Live Runs page showing seven completed pipeline stages and per-product progress">
      <br><sub><b>Live Runs.</b> The seven pipeline stages, per-product progress and reported usage for a run, streamed live while it executes.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="frontend/public/landing/domains.webp" alt="Domain Review page with pending competitor domains and approve and reject controls">
      <br><sub><b>Domain Review.</b> Domains discovered by a run, why each was or was not searched, and approve / reject decisions that apply from the next run.</sub>
    </td>
  </tr>
</table>

> The SB-001 price difference shown in these screenshots uses a Stompbox baseline price that has
> not been confirmed. It illustrates the comparison workflow, not Stompbox's competitive position.

---

## How it works

MarketLens splits the work between two language models that **propose** and deterministic Python
that **decides**.

| Component | Responsibility | Decides? |
|---|---|---|
| **LLM 1: Competitor Discovery** | Plans discovery searches; proposes company name, type, categories and competitor class for each new domain, citing search evidence. | No. Proposals only. |
| **LLM 2: Product Intelligence** | Per retrieved page: extracts product fields with verbatim quotes, then proposes a match relationship (exact, equivalent variant, similar, not a match). | No. Proposals only; it can only push a result towards human review. |
| **Python rules** | Domain normalisation and deduplication, search eligibility, quote verification, price parsing and sale-price exclusion, variant checks, final match status, price-comparison eligibility, and differences. | **Yes.** |
| **Orchestrator** | Runs the seven stages, isolates failures per stage, domain and product, supports timeouts and cancellation, and streams events. | Yes (state transitions). |
| **Exa** | Primary search and page-retrieval provider, behind a provider interface. | n/a |
| **OpenRouter** | LLM routing for both models, with strict structured output. | n/a |
| **SQLite** | Persistent reviewer decisions, decision history and the evidence snapshot per discovered domain. Run state itself is in memory. | n/a |
| **Dashboard** | Run control, live progress, review and evidence inspection. | n/a |

Without an OpenRouter key, both agents run in a no-LLM mode: real search and retrieval still run,
new domains wait for review, and nothing is extracted or invented.

### Architecture

```mermaid
flowchart TD
    A["Catalogue workbook<br/>products and configured competitors"] --> B["Selected products<br/>1 to 5 per run"]
    B --> C["LLM 1: competitor discovery<br/>search via Exa"]
    C --> D["Python: domain rules<br/>normalise, deduplicate, eligibility"]
    D --> E[("SQLite review queue<br/>and decisions")]
    E <--> R["Reviewer approves or rejects<br/>in the dashboard"]
    E --> F["Python: search targets<br/>configured + approved + capped automatic"]
    F --> G["Exa: product search<br/>global and domain-restricted"]
    G --> H["Exa: page retrieval"]
    H --> I["LLM 2: extraction<br/>fields with verbatim quotes"]
    I --> J["Python: evidence checks<br/>quotes, prices, availability"]
    J --> K["LLM 2: match proposal"]
    K --> L["Python: matching<br/>identity, variants, condition, bundles"]
    L --> M["Python: price eligibility<br/>exact + verified + benchmark + GBP"]
    M --> N["In-memory run state"]
    N -->|Server-Sent Events| O["Live dashboard"]
```

Domains discovered in a run are queued for review and are not searched in that run unless they
pass the automatic eligibility rules and automatic search is switched on. Approvals take effect
from the next run.

---

## Technology stack

| Area | Technologies |
|---|---|
| **Backend** | Python 3.13, FastAPI, Uvicorn, Pydantic and pydantic-settings, HTTPX, openpyxl (catalogue workbook), publicsuffixlist (domain normalisation) |
| **Frontend** | React 19, TypeScript, Vite; no UI or charting libraries (hash routing, inline SVG icons, CSS tokens) |
| **AI and search** | OpenRouter (both LLMs; evaluated with `openai/gpt-6-luna`), Exa (search and retrieval); Tavily implemented as an optional provider |
| **Storage** | SQLite via the standard-library `sqlite3` (review decisions); Excel workbook and a JSON sidecar (catalogue and images); in-memory run state |
| **Live updates** | Server-Sent Events, resumable with `Last-Event-ID` |
| **Testing and quality** | pytest (backend, network mocked); Vitest, Testing Library and jsdom (frontend); oxlint |

---

## Getting started

### Prerequisites

- Python 3.13
- Node.js 24 and npm 11
- An [Exa](https://exa.ai) API key to run searches
- Optional: an [OpenRouter](https://openrouter.ai) API key to enable LLM 1 and LLM 2

The catalogue workbook is expected at
`data/catalogue/Stompbox_100_Product_Catalogue_No_Sale_Pricing.xlsx`. The backend validates it at
startup and refuses to start if it is missing or any row is invalid.

### 1. Backend

```bash
cd backend
python -m venv .venv
.venv/Scripts/activate            # Windows; use `source .venv/bin/activate` on macOS/Linux
pip install -r requirements-dev.txt
cp .env.example .env              # then add your keys (see below)
uvicorn app.main:app --reload
```

The API runs at <http://127.0.0.1:8000>, with interactive API docs at
<http://127.0.0.1:8000/docs>.

### 2. Configuration

All settings come from environment variables or `backend/.env`, which is git-ignored. Start from
[backend/.env.example](backend/.env.example); never commit keys.

| Variable | Needed for |
|---|---|
| `SEARCH_PROVIDER=exa` | Selects Exa (already set in the example file) |
| `EXA_API_KEY` | Any discovery or product search. Without it, the catalogue still loads but runs are refused. |
| `OPENROUTER_API_KEY` | LLM 1 and LLM 2. Without it, both run in no-LLM mode. |
| `LLM1_MODEL`, `LLM2_MODEL` | The OpenRouter model ids. There is no default; the model must support structured outputs. |
| `PIPELINE_SEARCH_AUTO_APPROVED` | Whether automatically eligible discovered retailers are searched (capped by `MAX_AUTO_SEARCH_TARGETS`). |

Timeouts, retries, run limits and other tuning options are documented in the example file.

### 3. Frontend

In a second terminal, with the backend running:

```bash
cd frontend
npm install
npm run dev
```

| URL | Page |
|---|---|
| <http://localhost:5173/> | Product landing page |
| <http://localhost:5173/#/dashboard> | Dashboard (Overview, Product Intelligence, Live Runs, Domain Review) |

The Vite dev server proxies `/api` to the backend on `127.0.0.1:8000`.

### 4. Tests

```bash
# from backend/
pytest                            # backend suite; no network, HTTP is mocked

# from frontend/
npm test                          # Vitest + Testing Library; no backend needed
npm run lint                      # oxlint
npm run build                     # type-check and production build
```

---

## Project structure

```text
backend/
  app/
    api/             HTTP routes: catalogue, discovery, review, intelligence, matching, runs, images
    agents/
      discovery/     LLM 1 competitor discovery: agent, rules, prompts, CLI
      intelligence/  LLM 2 product intelligence: extraction, evidence checks, match proposals
    services/
      search/        Provider interface with Exa, Tavily and Brave adapters
      llm/           OpenRouter client with strict structured output
      matching/      Deterministic matching, price validation and comparison eligibility
      images/        Product image extraction, safe fetching and catalogue image collector
      review_store.py  SQLite review queue, decisions and history
    orchestration/   Pipeline stages, in-memory run store, SSE events
    schemas/         Pydantic models and shared status enums
    stage9/          Budget-controlled evaluation tooling (ledger, harness, scoring, replay)
    core/            Environment-driven settings
  tests/             pytest suite
frontend/
  src/
    app/             Shell, sidebar, router, run context
    pages/           Overview, Product Intelligence, Live Runs, Domain Review
    dashboard/       Run controls, pipeline stepper, comparison table, evidence panel
    components/      Shared UI components
    landing/         Product landing page
  public/landing/    Screenshots of a recorded run
data/catalogue/      Catalogue workbook and product image sidecar
docs/                Design notes and evaluation records
```

### Documentation

| Topic | Document |
|---|---|
| Competitor discovery and classification | [docs/competitor-discovery.md](docs/competitor-discovery.md) |
| Domain review workflow | [docs/competitor-review.md](docs/competitor-review.md) |
| Search provider evaluation | [docs/search-provider-evaluation.md](docs/search-provider-evaluation.md) |
| Product intelligence (LLM 2) | [docs/product-intelligence.md](docs/product-intelligence.md) |
| Matching and price rules | [docs/product-matching.md](docs/product-matching.md) |
| Pipeline, stages and events | [docs/pipeline.md](docs/pipeline.md) |
| Dashboard | [docs/dashboard.md](docs/dashboard.md) |
| Product images | [docs/product-images.md](docs/product-images.md) |
| End-to-end evaluation | [docs/stage9/README.md](docs/stage9/README.md), [docs/stage9-budget.md](docs/stage9-budget.md) |

---

## Current demo and validation

| | |
|---|---|
| **Demonstration** | Stompbox, a UK musical-instrument retailer |
| **Catalogue** | 100 products, with 13 configured competitors |
| **Catalogue images** | 99 of 100 found and verified. SB-044 (a left-handed guitar) is deliberately withheld because the available images appear to show a right-handed instrument. |
| **End-to-end evaluation** | Complete (signed off 1 Dec 2026): live, budget-controlled runs on six products across four categories, with competitor discovery on |
| **Human verification** | 48 of 48 sampled results accepted, 0 rejected |
| **Backend tests** | 1,479 passed |

The 48 human-verified items covered:

| Group | Items | Result |
|---|---|---|
| Proposed exact matches: correct product and variant? | 22 | All accepted |
| Price-eligible results: correct current standard GBP price? | 9 | All accepted |
| Similar-match and review-required samples | 15 | All accepted |
| Possible missed matches | 2 | Both confirmed as correct non-matches |

**How to read these results.** They describe a small, purposely chosen evaluation set on one
retailer's catalogue. They are not a measure of general model accuracy or market-wide matching
precision. Discovery relevance, availability and full extraction accuracy were outside the human
review.

**Price competitiveness has not been demonstrated.** The only direct price comparisons in the
evaluation are for SB-001 and SB-028, and their Stompbox baseline prices remain unconfirmed.

---

## Limitations and roadmap

### Current limitations

- **Single demonstration.** Validated only on the Stompbox catalogue and UK musical-instrument
  retailers. The design is not tied to an industry, but no other retail sector has been tested.
- **Demo scale.** Runs cover one to five selected products; there is no full-catalogue batch mode.
- **No history.** Run state lives in memory and is cleared on restart. There is no price history
  or scheduled monitoring.
- **Standard prices only.** Sale analysis, discounts and crossed-out prices are out of scope.
- **Unconfirmed baselines.** Two Stompbox prices used in comparisons (SB-001, SB-028) are
  unconfirmed.
- **Local use.** The backend has no authentication or rate limiting and is not hardened for
  public exposure.
- **Cost and latency** have been measured only on the small evaluation runs, not at scale.

### Possible next steps

These are planned directions, not implemented features:

- Validation with additional retailers and other retail categories.
- Confirmed baseline prices and a broader price-comparison evaluation.
- Further matching improvements for hard variant cases.
- Broader image coverage, including listings where the source image is unreliable.
- Optional persistence for run history.

---

## License and contributions

No license has been published for this repository, and contribution guidelines have not been
established. Please contact the repository owner before reusing the code or proposing changes.
