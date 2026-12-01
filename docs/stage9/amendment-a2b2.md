# Amendment stage9-a2b2 v1: A2 / B2 evaluate the complete workflow

**Status: APPROVED by the user on 1 Dec 2026, with the caps raised to $0.90 per run and $1.80 combined.** Machine-readable version:
[amendment-a2b2.json](amendment-a2b2.json). The runner refuses it until its `status` starts with
`APPROVED`. The approved answer key ([answer-key.json](answer-key.json)) is **not edited**: the
amendment pins it by SHA-256 (`5fd8df95…c0ccc`), so any later edit to the key invalidates the
amendment.

## Why

A2 and B2 now evaluate the complete MarketLens demo end to end, not only the effect of the 11
approved retailers: LLM 1 discovery, Python classification and eligibility, human-review
decisions, product search on every eligible domain, page retrieval, LLM 2 extraction with
evidence, matching, price validation and dashboard output. Runs A and B are the baseline.

## What changes

| | Answer key (approved) | Amendment |
|---|---|---|
| A2 / B2 discovery | off | **on** (same limits as A / B) |
| Search targets | "13 configured + 3 approved" (README estimate) | **13 configured + 11 approved = 24**, passed explicitly |

## What is preserved

- Product groups: A2 = SB-001, SB-028, SB-017; B2 = SB-030, SB-090, SB-055.
- Every answer-key entry: identity rules, similar examples, non-match distinctions, retailer
  expectations and their VERIFIED / HYPOTHESIS / UNKNOWN labels, evidence requirements.
- Price exclusions: SB-001 and SB-028 are excluded from price scoring; the others use their
  workbook baselines.
- Scoring rules (`scoring.py`, unchanged).
- Benchmark rule: the 11 approvals are search-only (benchmark false), so their offers can be
  matches or alternative prices but never direct price comparisons.
- Spending control: the existing $3.00 ledger, reservation, per-attempt meter, $0.90 per run ($1.80 for A2 + B2).

## Newly discovered candidates

1. Discovery runs for every product with A / B's limits.
2. Every candidate goes through the existing Python rules unchanged (classification safeguards,
   `is_search_eligible`, exception-based review).
3. Without a reviewer decision a candidate stays **pending** in `data/stage9/review.sqlite3`.
   Automatic search is forced off and the run's domain list is the 24 targets, so no new
   candidate is searched.
4. No candidate receives benchmark permission; the runner writes no decision.
5. The 11 approvals and 2 rejections are kept; the runner checks that all 13 decisions and their
   history are byte-identical before and after each run.
6. New candidates are reported for a later human review (not part of A2 / B2).

## Outcome classes

| Class | Meaning | Scoring |
|---|---|---|
| SYSTEM_FAILURE | Failed search; page FAILED / BLOCKED / timeout; extraction or Task A failure; failed or partial stage; product not finished; discovery failed or without LLM 1 | Listed separately; never NO_MATCH; left out of match metrics |
| BUDGET_TRUNCATION | The meter refused an attempt (reservation nearly used) | An evaluation limit, not a MarketLens failure; B2 does not start after a truncated A2 |
| LEGITIMATE_NO_MATCH | Page retrieved and extracted; Python decided NO_MATCH | Correct outcome; never a failure |
| NOT_FOUND_IN_SEARCH | Domain searched, no candidate page selected | Unknown coverage: never "does not sell it" |
| UNKNOWN_COVERAGE | Domain not searched, or an UNKNOWN expectation | Left out of every metric |

## Expectations for the new domains

- UNKNOWN: the 11 approved domains have no product-level history for the six products, so they
  add nothing to the retrieval-vs-key denominator.
- HYPOTHESIS: 24 domains may add matches, especially for SB-055 and SB-090 (none in Run B).
- VERIFIED: direct price comparisons cannot increase because of the 11 domains (benchmark false).
- HYPOTHESIS: discovery will mostly rediscover the candidates stored from A / B.

## Base artifacts (pinned)

Runs A and B: every artifact file's SHA-256 is in the JSON (`base_artifacts`); the runner
refuses if any changed.

## Commands

```
cd backend
python -m app.stage9.run_a2b2 check --run A2 --dir ../data/stage9 PRICES   # no network
python -m app.stage9.run_a2b2 run   --run A2 --dir ../data/stage9 PRICES   # paid: only when authorised
python -m app.stage9.run_a2b2 run   --run B2 --dir ../data/stage9 PRICES   # after a clean A2
python -m app.stage9.report_a2b2 --dir ../data/stage9                       # report, no network
```

PRICES = `--exa-search-usd 0.007 --exa-page-usd 0.001 --llm-input-usd-per-token 0.00000025
--llm-output-usd-per-token 0.000001`. `--accept-truncation-risk` runs a run whose cost
projection does not reliably fit the cap; the meter still enforces the cap.
