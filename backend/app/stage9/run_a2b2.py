"""Stage 9.2 re-runs A2 and B2 under amendment stage9-a2b2 (discovery ON, 24 search targets).

    python -m app.stage9.run_a2b2 check --run A2 --dir DIR PRICES   # preflight: no network, no paid call
    python -m app.stage9.run_a2b2 run   --run A2 --dir DIR PRICES   # the paid run (only when authorised)

PRICES = --exa-search-usd --exa-page-usd --llm-input-usd-per-token --llm-output-usd-per-token

The scope comes from the amendment (docs/stage9/amendment-a2b2.json), which must be APPROVED and
must pin the current, approved answer key. Fixed by this command:
  - A2 = SB-001, SB-028, SB-017 and B2 = SB-030, SB-090, SB-055, LLM 1 discovery on;
  - searched: exactly the 13 configured + 11 reviewer-approved domains, passed explicitly as the
    run's domain list; automatic search forced off, so discovered candidates stay pending and
    unsearched; the runner writes no reviewer decision;
  - the evaluation database must hold exactly the amendment's 11 approvals (benchmark false) and
    2 rejections, byte-identical before and after the run;
  - $0.90 reservation cap per run, $1.80 for A2 + B2 together, inside the existing $3.00 ledger
    (user authorisation of 1 Dec 2026);
  - A2 before B2: B2 needs a reconciled, untruncated A2 with clean post-run checks;
  - each run once: an existing A2 / B2 artifact folder refuses a repeat;
  - the pinned Run A / B artifacts must be unchanged;
  - a projection from the base run's real costs: a run whose projected spend (plus one LLM
    call's worst case, the meter's headroom) does not fit the cap is refused unless
    --accept-truncation-risk is given (the meter still enforces the cap either way).

Everything else is the smoke-test preflight and execution path (`smoke.preflight`, the harness
driving POST /api/runs on the real app in budget mode). Nothing here changes .env.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from app.stage9 import run_ab, smoke
from app.stage9.amendment import (
    DEFAULT_A2B2_AMENDMENT,
    SpecAmendment,
    check_amendment,
    check_base_artifacts,
    load_amendment,
    sha256_file,
)
from app.stage9.budget import BudgetLedger, LedgerError, UnitPrices, estimate_run
from app.stage9.evaluation import DEFAULT_ANSWER_KEY, answer_key_sha256, load_answer_key

RUN_NAMES = ("A2", "B2")
RUN_CAP_USD = Decimal("0.90")  # user authorisation of 1 Dec 2026 (was 0.75 in the draft)
COMBINED_CAP_USD = Decimal("1.80")
POST_RUN_CHECKS = "a2b2-checks.json"


# --------------------------------------------------------------------------- helpers


def run_folders(paths: smoke.Paths, label: str) -> list[Path]:
    if not paths.runs.is_dir():
        return []
    return sorted(p for p in paths.runs.iterdir() if p.is_dir() and f"-run{label}-" in p.name)


def decision_snapshot(db: Path) -> dict[str, list]:
    """Every decision row and history row, read through a read-only connection."""
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return {"domain_decisions": [list(r) for r in conn.execute(
                    "SELECT domain, decision, version, record FROM domain_decisions ORDER BY domain")],
                "decision_history": [list(r) for r in conn.execute(
                    "SELECT id, domain, version, record FROM decision_history ORDER BY id")]}  # fmt: skip


def candidate_domains(db: Path) -> set[str]:
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return {r[0] for r in conn.execute("SELECT domain FROM review_candidates")}


def check_decisions(db: Path, amendment: SpecAmendment) -> list[str]:
    """The evaluation database holds exactly the amendment's approvals and rejections."""
    scope = amendment.search_scope
    try:
        rows = decision_snapshot(db)["domain_decisions"]
    except sqlite3.Error as e:
        return [f"cannot read the evaluation database decisions: {e}"]
    problems = []
    approved = {d for d, dec, _, _ in rows if dec == "APPROVED"}
    rejected = {d for d, dec, _, _ in rows if dec == "REJECTED"}
    if approved != set(scope.approved_domains):
        problems.append(f"approved domains differ from the amendment: missing {sorted(set(scope.approved_domains) - approved)}, "
                        f"extra {sorted(approved - set(scope.approved_domains))}")  # fmt: skip
    if rejected != set(scope.rejected_domains):
        problems.append(f"rejected domains differ from the amendment: missing {sorted(set(scope.rejected_domains) - rejected)}, "
                        f"extra {sorted(rejected - set(scope.rejected_domains))}")  # fmt: skip
    other = {d for d, dec, _, _ in rows if dec not in ("APPROVED", "REJECTED")}
    if other:
        problems.append(f"unexpected decisions: {sorted(other)}")
    for d, dec, _, record in rows:
        rec = json.loads(record)
        if rec.get("benchmark_eligible"):
            problems.append(f"{d} has benchmark permission; the amendment requires false for every decision")
        if dec == "APPROVED" and rec.get("company_type") == "directory":
            problems.append(f"{d} is approved as a directory: it would not be searched")
    return problems


def projection(base_folder: Path, products: int, base_targets: int, targets: int, settings, prices: UnitPrices,
               cap: Decimal) -> dict:  # fmt: skip
    """Expected spend from the base run's REAL costs (an estimate, labelled HYPOTHESIS).

    low: the base run's charges plus the extra product searches (same average cost per search).
    high: low plus retrieval and LLM 2 cost for every additional page the pipeline may select,
    up to its per-product page cap, at the base run's cost per page.
    headroom: the meter refuses an attempt whose worst case does not fit, so the run needs one
    LLM call's worst case left at the end to avoid refusals."""
    ledger = json.loads((base_folder / "ledger.json").read_text(encoding="utf-8")) or {}
    result = json.loads((base_folder / "result.json").read_text(encoding="utf-8")) or {}
    entry = ledger.get("run") or {}
    base_total = Decimal(str(entry.get("charged_exa_usd") or 0)) + Decimal(str(entry.get("charged_openrouter_usd") or 0))
    usage = result.get("intelligence_usage") or {}
    n_search = int(usage.get("search_requests") or 0)
    per_search = Decimal(str(usage.get("search_cost_usd") or 0)) / n_search if n_search else prices.exa_search
    extra_searches = products * (targets - base_targets) * settings.intelligence_queries_per_domain
    low = base_total + per_search * extra_searches
    pages = int(usage.get("pages_requested") or 0)
    page_cost = Decimal(str(usage.get("retrieval_cost_usd") or 0)) + Decimal(str(usage.get("llm_cost_usd") or 0))
    per_page = page_cost / pages if pages else Decimal(0)
    max_pages = products * min(settings.intelligence_max_pages_per_product, targets * settings.intelligence_max_pages_per_domain)
    high = low + per_page * max(0, max_pages - pages)
    headroom = prices.llm_call_max(prices.llm_max_request_bytes, settings.llm2_max_completion_tokens)
    if high + headroom <= cap:
        verdict = "FITS"
    elif low + headroom <= cap:
        verdict = "AT_RISK"
    else:
        verdict = "EXCEEDS"
    q = Decimal("0.001")
    return {"label": "HYPOTHESIS", "base_run_id": entry.get("run_id"), "base_charged_usd": str(base_total.quantize(q)),
            "extra_product_searches": extra_searches, "avg_cost_per_product_search_usd": str(per_search.quantize(Decimal("0.00001"))),
            "base_pages_requested": pages, "max_pages": max_pages, "avg_cost_per_page_usd": str(per_page.quantize(Decimal("0.00001"))),
            "projected_low_usd": str(low.quantize(q)), "projected_high_usd": str(high.quantize(q)),
            "meter_headroom_usd": str(headroom.quantize(q)), "cap_usd": str(cap), "verdict": verdict}  # fmt: skip


def a2b2_charged(paths: smoke.Paths) -> tuple[Decimal, list[str]]:
    """What earlier A2 / B2 runs were charged (from their artifacts and the ledger)."""
    total, problems = Decimal(0), []
    led = BudgetLedger(paths.ledger)
    for label in RUN_NAMES:
        for folder in run_folders(paths, label):
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            if not manifest.get("run_id"):
                continue
            e = led.run(manifest["run_id"])
            if e is None:
                problems.append(f"{label}: ledger has no entry for {manifest['run_id']}")
                continue
            total += Decimal(str(e.get("charged_exa_usd") or 0)) + Decimal(str(e.get("charged_openrouter_usd") or 0))
    return total, problems


# --------------------------------------------------------------------------- preflight


def preflight(run_name: str, paths: smoke.Paths, prices: dict[str, Decimal], settings, *,
              answer_key: Path = DEFAULT_ANSWER_KEY, amendment_path: Path = DEFAULT_A2B2_AMENDMENT,
              accept_truncation_risk: bool = False) -> tuple[list[str], dict]:  # fmt: skip
    """(problems, report). Empty problems = ready. No network and no writes."""
    problems = smoke.preflight(paths, prices, settings, cap=RUN_CAP_USD)
    report: dict = {}
    if run_name not in RUN_NAMES:
        return problems + [f"unknown run {run_name!r}; amended runs are {list(RUN_NAMES)}"], report
    try:
        amendment = load_amendment(amendment_path)
        key = load_answer_key(answer_key)
    except Exception as e:
        return problems + [f"cannot load the answer key or amendment: {e}"], report
    if not amendment.approved:
        problems.append(f"amendment {amendment.amendment_id} v{amendment.version} is not approved (status: "
                        f"{amendment.status.split(':')[0]})")  # fmt: skip
    problems += check_amendment(amendment, key, answer_key_sha256(answer_key))
    planned = amendment.run(run_name)
    if planned is None or not planned.run_discovery:
        problems.append(f"the amendment does not define {run_name} with discovery on")
        return problems, report
    scope = amendment.search_scope
    if Decimal(amendment.budget.per_run_cap_usd) != RUN_CAP_USD or Decimal(amendment.budget.combined_cap_usd) != COMBINED_CAP_USD:
        problems.append("the amendment's budget differs from this command's caps")
    # Settings: discovery with LLM 1, automatic search off, product count.
    if settings.pipeline_search_auto_approved:
        problems.append("automatic search must be off")
    if not settings.llm1_model or not settings.discovery_use_llm or not settings.openrouter_api_key:
        problems.append("LLM 1 is not configured for discovery (LLM1_MODEL / DISCOVERY_USE_LLM / OPENROUTER_API_KEY)")
    if len(planned.product_ids) > settings.pipeline_max_products_per_run:
        problems.append("more products than PIPELINE_MAX_PRODUCTS_PER_RUN")
    # Search scope: 13 configured from the workbook, 11 approvals and 2 rejections in the database.
    configured = run_ab.configured_domains(settings)
    if configured != sorted(scope.configured_domains):
        problems.append(f"the workbook's configured competitors differ from the amendment: {configured}")
    if paths.review_db.is_file():
        problems += check_decisions(paths.review_db, amendment)
    targets = scope.targets
    if len(targets) != scope.expected_target_count:
        problems.append(f"expected {scope.expected_target_count} search targets, found {len(targets)}")
    if len(targets) > 50:
        problems.append("more than 50 domains: RunRequest.domains refuses it")
    # Base artifacts unchanged and reconciled.
    problems += check_base_artifacts(amendment, paths.runs)
    try:
        led = BudgetLedger(paths.ledger)
    except LedgerError:
        led = None  # already reported by smoke.preflight
    base = amendment.base_artifacts.get(planned.base_run)
    if led is not None:
        for name, art in amendment.base_artifacts.items():
            e = led.run(art.run_id)
            if e is None or e["status"] != "RECONCILED":
                problems.append(f"base run {name} ({art.run_id}) is not RECONCILED in the ledger")
    # Order and repeats.
    if run_folders(paths, run_name):
        problems.append(f"{run_name} already has artifacts ({run_folders(paths, run_name)[0].name}); it is not repeated")
    if run_name == "B2":
        problems += a2_gate(paths)
    # Combined cap.
    if led is not None:
        spent, more = a2b2_charged(paths)
        problems += more
        if spent + RUN_CAP_USD > COMBINED_CAP_USD:
            problems.append(f"A2 + B2 would exceed {COMBINED_CAP_USD} USD: {spent} already charged, this run reserves "
                            f"{RUN_CAP_USD}")  # fmt: skip
        report["a2b2_charged_so_far_usd"] = str(spent)
    report.update({"amendment": f"{amendment.amendment_id} v{amendment.version}", "amendment_status": amendment.status,
                   "scope": {"product_ids": planned.product_ids, "run_discovery": True, "domains": targets,
                             "configured": len(scope.configured_domains), "approved": len(scope.approved_domains),
                             "rejected_not_searched": scope.rejected_domains, "automatic_search": False},
                   "cap_usd": str(RUN_CAP_USD), "combined_cap_usd": str(COMBINED_CAP_USD)})  # fmt: skip
    if not [p for p in problems if p.startswith("price ")]:
        up = UnitPrices.from_settings(settings)
        est = estimate_run(settings, up, products=len(planned.product_ids), run_discovery=True,
                           max_targets=len(targets), llm1=True, llm2=True)  # fmt: skip
        report["worst_case"] = {"exa_searches": est.exa_searches, "exa_pages": est.exa_pages,
                                "llm1_calls": est.llm1_calls, "llm2_calls": est.llm2_calls,
                                "attempts_per_call": {"exa": est.exa_attempts_per_call, "llm": est.llm_attempts_per_call},
                                "worst_case_usd": str(est.worst_case_usd),
                                "reservation_usd": str(min(est.worst_case_usd, RUN_CAP_USD))}  # fmt: skip
        if base is not None and (paths.runs / base.folder).is_dir():
            proj = projection(paths.runs / base.folder, len(planned.product_ids), len(scope.configured_domains),
                              len(targets), settings, up, RUN_CAP_USD)  # fmt: skip
            report["projection"] = proj
            if proj["verdict"] != "FITS" and not accept_truncation_risk:
                problems.append(f"projected spend {proj['projected_low_usd']}-{proj['projected_high_usd']} USD plus "
                                f"{proj['meter_headroom_usd']} USD meter headroom does not reliably fit the "
                                f"{RUN_CAP_USD} USD cap ({proj['verdict']}): the meter would refuse the last calls. "
                                "Decide first; --accept-truncation-risk runs anyway")  # fmt: skip
            report["accept_truncation_risk"] = accept_truncation_risk
    return problems, report


def a2_gate(paths: smoke.Paths) -> list[str]:
    """B2 starts only after one A2 that reconciled, was not truncated and passed its post-run checks."""
    folders = run_folders(paths, "A2")
    if len(folders) != 1:
        return [f"B2 needs exactly one A2 run first (found {len(folders)})"]
    folder = folders[0]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if not manifest.get("run_id"):
        return ["A2 was refused before it started; B2 waits for a completed A2"]
    e = BudgetLedger(paths.ledger).run(manifest["run_id"])
    problems = []
    if e is None or e["status"] != "RECONCILED":
        problems.append(f"A2 is not RECONCILED in the ledger ({e and e['status']})")
    elif e.get("refused_attempts"):
        problems.append(f"A2 was budget-truncated ({e['refused_attempts']} refused attempt(s)); decide before B2")
    if manifest.get("status") not in ("COMPLETED", "PARTIALLY_COMPLETED"):
        problems.append(f"A2 ended {manifest.get('status')}")
    checks = folder / POST_RUN_CHECKS
    if not checks.is_file():
        problems.append("A2 has no post-run check file")
    elif json.loads(checks.read_text(encoding="utf-8")).get("problems"):
        problems.append("A2 post-run checks reported problems")
    return problems


# --------------------------------------------------------------------------- post-run


def post_run_checks(result: dict, amendment: SpecAmendment, before: dict, after: dict,
                    candidates_before: set[str]) -> list[str]:  # fmt: skip
    scope = amendment.search_scope
    expected = scope.targets
    problems = []
    targets = result.get("search_targets") or []
    if sorted(t["domain"] for t in targets) != expected:
        problems.append(f"search targets were {sorted(t['domain'] for t in targets)}, not the amendment's {len(expected)}")
    for t in targets:
        if t.get("approval_status") == "AUTO_APPROVED":
            problems.append(f"{t['domain']} was an automatic target")
        if t["domain"] in scope.approved_domains and t.get("price_benchmark"):
            problems.append(f"{t['domain']} was a benchmark target")
    searched = {d["domain"] for p in result.get("products") or [] for d in ((p.get("intelligence") or {}).get("domains") or [])
                if d.get("queries")}  # fmt: skip
    if searched - set(expected):
        problems.append(f"searched outside the 24 targets: {sorted(searched - set(expected))}")
    if searched & set(scope.rejected_domains):
        problems.append(f"rejected domain(s) searched: {sorted(searched & set(scope.rejected_domains))}")
    pending = set(result.get("new_pending_domains") or [])
    if pending & searched:
        problems.append(f"pending domain(s) searched: {sorted(pending & searched)}")
    disc = result.get("discovery") or {}
    if not disc:
        problems.append("discovery did not run")
    elif disc.get("mode") != "LLM_ENABLED":
        problems.append(f"discovery ran without LLM 1 ({disc.get('mode')})")
    if before != after:
        problems.append("reviewer decisions or decision history changed during the run")
    new = {c["domain"] for c in disc.get("candidates") or []} - candidates_before
    decided = {r[0] for r in after["domain_decisions"]}
    if new & decided:
        problems.append(f"new candidate(s) received a decision: {sorted(new & decided)}")
    return problems


def main(argv: list[str] | None = None, *, settings_overrides: dict | None = None, prepare_app=None,
         answer_key: Path = DEFAULT_ANSWER_KEY, amendment_path: Path = DEFAULT_A2B2_AMENDMENT) -> int:  # fmt: skip
    ap = argparse.ArgumentParser(description="Stage 9.2 re-run A2 or B2 (amendment stage9-a2b2: discovery on, 24 targets)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "run"):
        p = sub.add_parser(name)
        p.add_argument("--run", required=True, choices=RUN_NAMES)
        p.add_argument("--dir", type=Path, required=True)
        for flag in ("--exa-search-usd", "--exa-page-usd", "--llm-input-usd-per-token", "--llm-output-usd-per-token"):
            p.add_argument(flag, type=Decimal, required=True)
        p.add_argument("--accept-truncation-risk", action="store_true",
                       help="run although the projection does not reliably fit the cap (the meter still enforces it)")
    args = ap.parse_args(argv)
    paths = smoke.Paths(args.dir)
    prices = smoke._prices(args)
    settings = run_ab.run_settings(paths, prices, **(settings_overrides or {})).model_copy(
        update={"stage9_max_reservation_per_run_usd": RUN_CAP_USD})  # A2 / B2 cap; automatic search off
    problems, report = preflight(args.run, paths, prices, settings, answer_key=answer_key,
                                 amendment_path=amendment_path, accept_truncation_risk=args.accept_truncation_risk)  # fmt: skip
    report = {"run": args.run, **report, "problems": problems}
    print(json.dumps(report, indent=1))
    if problems:
        print("NOT READY: the run will not start.", file=sys.stderr)
        return 2
    if args.cmd == "check":
        print("Preflight passed (nothing was sent).")
        return 0
    from app.stage9.harness import ScenarioRun, run_scenario

    amendment = load_amendment(amendment_path)
    planned = amendment.run(args.run)
    before = decision_snapshot(paths.review_db)
    candidates_before = candidate_domains(paths.review_db)
    cfg = ScenarioRun(label=f"run{args.run}", product_ids=planned.product_ids, review_db=paths.review_db,
                      ledger=paths.ledger, output_dir=paths.runs, run_discovery=True,
                      domains=amendment.search_scope.targets, answer_key=answer_key)  # fmt: skip
    res = run_scenario(cfg, settings=settings, prepare_app=prepare_app)
    entry = BudgetLedger(paths.ledger).run(res.run_id) if res.run_id else None
    result = json.loads((Path(res.artifact_dir) / "result.json").read_text(encoding="utf-8")) or {}
    after_snapshot = decision_snapshot(paths.review_db)
    after = post_run_checks(result, amendment, before, after_snapshot, candidates_before) if res.run_id else \
        ["the run was refused before it started"]  # fmt: skip
    if entry is not None and entry.get("refused_attempts"):
        after.append(f"budget truncation: {entry['refused_attempts']} attempt(s) refused by the meter")
    (Path(res.artifact_dir) / POST_RUN_CHECKS).write_text(json.dumps({
        "amendment": f"{amendment.amendment_id} v{amendment.version}",
        "amendment_sha256": sha256_file(amendment_path),
        "accept_truncation_risk": args.accept_truncation_risk, "preflight": report,
        "candidates_before": sorted(candidates_before), "problems": after}, indent=1), encoding="utf-8")  # fmt: skip
    (Path(res.artifact_dir) / "verifications.template.json").write_text(
        run_ab.verification_template(result).model_dump_json(indent=1), encoding="utf-8")  # fmt: skip
    print(json.dumps({"run_id": res.run_id, "status": res.status, "http_status": res.http_status,
                      "artifacts": str(res.artifact_dir), "ledger_status": entry and entry["status"],
                      "charged_exa_usd": entry and entry["charged_exa_usd"],
                      "charged_openrouter_usd": entry and entry["charged_openrouter_usd"],
                      "refused_attempts": entry and entry.get("refused_attempts"),
                      "post_run_problems": after}, indent=1, default=str))  # fmt: skip
    if entry is None or entry["status"] != "RECONCILED" or after:
        print("STOP: resolve this before any further Stage 9 run.", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
