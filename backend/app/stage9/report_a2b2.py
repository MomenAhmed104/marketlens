"""Stage 9.2 demo evaluation report: Runs A / B against A2 / B2, from saved artifacts only.

    python -m app.stage9.report_a2b2 --dir ../data/stage9 [--out DIR]

Reads the pinned A / B artifact folders (amendment stage9-a2b2), the A2 / B2 folders, the
evaluation database (read-only) and any human `verifications.run<X>.json` under DIR/review/.
No network and no paid call. Writes a2b2-report.json and a2b2-report.md (default DIR/review/).

Every number comes from the artifacts (VERIFIED as "what the run recorded"). Statements that
need a human check of the source pages stay UNKNOWN until a Verifications file exists, and
interpretations are labelled HYPOTHESIS. Outcome classes follow the amendment: system failures
and budget truncation are counted apart from legitimate NO_MATCH and unknown coverage.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.stage9 import smoke
from app.stage9.amendment import DEFAULT_A2B2_AMENDMENT, SpecAmendment, load_amendment
from app.stage9.evaluation import DEFAULT_ANSWER_KEY, load_answer_key
from app.stage9.run_a2b2 import POST_RUN_CHECKS, run_folders
from app.stage9.scoring import Verifications, score_run

MATCH_STATUSES = ("EXACT_MATCH", "EQUIVALENT_VARIANT", "SIMILAR_MATCH", "REVIEW_REQUIRED", "NO_MATCH")
PAIRS = (("A", "A2"), ("B", "B2"))


def _load(folder: Path, name: str) -> Any:
    p = folder / name
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _usd(x) -> Decimal:
    return Decimal(str(x)) if x not in (None, "") else Decimal(0)


def _count(x) -> int:
    """A count, or the length of a list (summaries store counts)."""
    return len(x) if isinstance(x, list) else int(x or 0)


def summarize(folder: Path, approved: set[str]) -> dict:
    """Counts for one run, from its artifact folder."""
    manifest, run, result, ledger = (_load(folder, n) for n in ("manifest.json", "run.json", "result.json", "ledger.json"))
    result = result or {}
    products = result.get("products") or []
    targets = result.get("search_targets") or []
    usage = result.get("intelligence_usage") or {}
    disc = result.get("discovery") or {}
    entry = (ledger or {}).get("run") or {}

    searched: set[str] = set()
    page_status, extraction, proposals = Counter(), Counter(), Counter()
    outcomes = Counter()
    per_product, on_approved, failures = {}, [], []
    domains_with_page: set[str] = set()
    comparable = alternative = 0
    for p in products:
        pid = p["product_id"]
        intel = p.get("intelligence") or {}
        dom_rows = intel.get("domains") or []
        p_searched = {d["domain"] for d in dom_rows if d.get("queries")}
        searched |= p_searched
        for d in dom_rows:
            for err in d.get("errors") or []:
                failures.append({"class": "SYSTEM_FAILURE", "kind": "search", "product_id": pid, "domain": d["domain"],
                                 "detail": str(err)[:200]})  # fmt: skip
        cands = intel.get("candidates") or []
        with_page = {c["competitor"]["domain"] for c in cands}
        domains_with_page |= with_page
        for c in cands:
            st = (c.get("page") or {}).get("status") or "NOT_FETCHED"
            page_status[st] += 1
            extraction[c.get("extraction_status")] += 1
            if c.get("match_proposal_status"):
                proposals[c["match_proposal_status"]] += 1
            if st != "OK":
                failures.append({"class": "SYSTEM_FAILURE", "kind": f"retrieval {st}", "product_id": pid,
                                 "domain": c["competitor"]["domain"], "detail": c["product_url"]})  # fmt: skip
            elif c.get("extraction_status") == "FAILED":
                failures.append({"class": "SYSTEM_FAILURE", "kind": "extraction FAILED", "product_id": pid,
                                 "domain": c["competitor"]["domain"], "detail": (c.get("extraction_error") or "")[:200]})  # fmt: skip
            if c.get("match_proposal_status") == "FAILED":
                failures.append({"class": "SYSTEM_FAILURE", "kind": "Task A FAILED", "product_id": pid,
                                 "domain": c["competitor"]["domain"], "detail": (c.get("match_proposal_error") or "")[:200]})  # fmt: skip
        m = p.get("matching") or {}
        counts = {s: int((m.get("counts") or {}).get(s) or 0) for s in MATCH_STATUSES}
        n_cmp, n_alt = _count(m.get("comparable_prices")), _count(m.get("alternative_prices"))
        comparable += n_cmp
        alternative += n_alt
        for mc in m.get("candidates") or []:
            retrieved = (mc.get("page") or {}).get("retrieved")
            ok = retrieved and mc.get("extraction_status") == "COMPLETED"
            if mc["match_status"] == "NO_MATCH":
                outcomes["LEGITIMATE_NO_MATCH" if ok else "SYSTEM_FAILURE"] += 1
            elif not ok:
                outcomes["SYSTEM_FAILURE"] += 1
            if mc["competitor"]["domain"] in approved:
                on_approved.append({"product_id": pid, "domain": mc["competitor"]["domain"],
                                    "match_status": mc["match_status"], "price_kind": mc.get("price_kind"),
                                    "url": mc["product_url"]})  # fmt: skip
        outcomes["NOT_FOUND_IN_SEARCH"] += len(p_searched - with_page)
        per_product[pid] = {"status": p.get("status"), "error": p.get("error"), "domains_searched": len(p_searched),
                            "domains_with_candidate": len(with_page & p_searched), "candidates": len(cands),
                            "matches": counts, "comparable_prices": n_cmp, "alternative_prices": n_alt}  # fmt: skip
        if p.get("status") not in ("COMPLETED",):
            failures.append({"class": "SYSTEM_FAILURE", "kind": f"product {p.get('status')}", "product_id": pid,
                             "domain": None, "detail": (p.get("error") or "")[:200]})  # fmt: skip
    stages = {s["name"]: s["status"] for s in (run or {}).get("stages") or []}
    for name, st in stages.items():
        if st in ("FAILED", "PARTIAL"):
            failures.append({"class": "SYSTEM_FAILURE", "kind": f"stage {name} {st}", "product_id": None,
                             "domain": None, "detail": None})  # fmt: skip
    if entry.get("refused_attempts"):
        failures.append({"class": "BUDGET_TRUNCATION", "kind": "meter refused attempts", "product_id": None,
                         "domain": None, "detail": f"{entry['refused_attempts']} refused"})  # fmt: skip
    total = _usd(entry.get("charged_exa_usd")) + _usd(entry.get("charged_openrouter_usd"))
    cands = disc.get("candidates") or []
    return {
        "folder": folder.name, "run_id": (manifest or {}).get("run_id"), "status": (run or {}).get("status"),
        "duration_s": (manifest or {}).get("duration_s"), "stages": stages,
        "product_ids": [p["product_id"] for p in products],
        "coverage": {"targets": len(targets),
                     "targets_by_status": dict(Counter(t.get("approval_status") for t in targets)),
                     "domains_searched": len(searched), "search_requests": usage.get("search_requests"),
                     "search_errors": usage.get("search_errors"),
                     "domains_with_candidate_page": len(domains_with_page & searched),
                     "approved_domains_searched": len(searched & approved)},
        "pages": {"requested": usage.get("pages_requested"), "retrieved_ok": usage.get("pages_ok"),
                  "by_status": dict(page_status), "retrieval_errors": usage.get("retrieval_errors")},
        "extraction": {"by_status": dict(extraction), "task_a_by_status": dict(proposals),
                       "llm_calls": usage.get("llm_calls"), "llm_failures": usage.get("llm_failures")},
        "matches": {s: sum(pp["matches"][s] for pp in per_product.values()) for s in MATCH_STATUSES},
        "comparable_prices": comparable, "alternative_prices": alternative,
        "outcome_classes": dict(outcomes), "per_product": per_product, "on_approved_domains": on_approved,
        "discovery": {"mode": disc.get("mode"), "candidates": len(cands),
                      "domains": sorted(c["domain"] for c in cands),
                      "auto_eligible": sorted(c["domain"] for c in cands if c.get("approval_status") == "AUTO_APPROVED"),
                      "pending": sorted(result.get("new_pending_domains") or []),
                      "search_requests": (disc.get("usage") or {}).get("search_requests"),
                      "llm_calls": (disc.get("usage") or {}).get("llm_calls")},
        "failures": failures,
        "cost": {"ledger_status": entry.get("status"), "reserved_usd": entry.get("reserved_usd"),
                 "charged_exa_usd": entry.get("charged_exa_usd"), "charged_openrouter_usd": entry.get("charged_openrouter_usd"),
                 "charged_total_usd": str(total), "per_product_usd": str((total / len(products)).quantize(Decimal("0.0001")))
                 if products else None, "refused_attempts": entry.get("refused_attempts"),
                 "unreported_attempts": entry.get("unreported_attempts")},
        "post_run_checks": _load(folder, POST_RUN_CHECKS),
    }  # fmt: skip


def _decisions(db: Path) -> list[dict]:
    if not Path(db).is_file():
        return []
    with closing(sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)) as conn:
        return [json.loads(r[0]) for r in conn.execute("SELECT record FROM domain_decisions ORDER BY domain")]


def _scorecard(key, folder: Path, label: str, review_dir: Path, decisions: list[dict], catalogue) -> dict:
    vfile = review_dir / f"verifications.run{label}.json"
    ver = Verifications.model_validate_json(vfile.read_text(encoding="utf-8")) if vfile.is_file() else None
    prices = {pid: p.displayed_price for pid, p in catalogue.products.items() if p.displayed_price is not None} \
        if catalogue is not None else None  # fmt: skip
    manifest = _load(folder, "manifest.json") or {}
    card = score_run(key, _load(folder, "run.json"), _load(folder, "result.json"), ledger=_load(folder, "ledger.json"),
                     duration_s=manifest.get("duration_s"), verifications=ver, review_decisions=decisions,
                     catalogue_prices=prices, catalogue=catalogue)  # fmt: skip
    keep = ("exact_match_precision", "price_comparison_correctness", "retrieval_vs_answer_key", "domain_eligibility",
            "similar_match_handling", "extraction_accuracy", "discovery_relevance")
    return {"human_verified": ver is not None, **{k: card.metrics[k] for k in keep}}


def _delta(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return b - a
    try:
        return str(Decimal(str(b)) - Decimal(str(a)))
    except Exception:
        return None


def compare(base: dict, new: dict, known_before: set[str]) -> dict:
    rows = {
        "targets": (base["coverage"]["targets"], new["coverage"]["targets"]),
        "domains_searched": (base["coverage"]["domains_searched"], new["coverage"]["domains_searched"]),
        "search_requests": (base["coverage"]["search_requests"], new["coverage"]["search_requests"]),
        "domains_with_candidate_page": (base["coverage"]["domains_with_candidate_page"],
                                        new["coverage"]["domains_with_candidate_page"]),
        "pages_requested": (base["pages"]["requested"], new["pages"]["requested"]),
        "pages_retrieved_ok": (base["pages"]["retrieved_ok"], new["pages"]["retrieved_ok"]),
        **{s: (base["matches"][s], new["matches"][s]) for s in MATCH_STATUSES},
        "comparable_prices": (base["comparable_prices"], new["comparable_prices"]),
        "alternative_prices": (base["alternative_prices"], new["alternative_prices"]),
        "system_failures": (sum(f["class"] == "SYSTEM_FAILURE" for f in base["failures"]),
                            sum(f["class"] == "SYSTEM_FAILURE" for f in new["failures"])),
        "charged_total_usd": (base["cost"]["charged_total_usd"], new["cost"]["charged_total_usd"]),
        "duration_s": (base["duration_s"], new["duration_s"]),
    }  # fmt: skip
    newly = sorted(set(new["discovery"]["domains"]) - known_before)
    return {"rows": {k: {"base": a, "new": b, "delta": _delta(a, b) if a is not None and b is not None else None}
                     for k, (a, b) in rows.items()},
            "newly_discovered_domains": newly,
            "newly_discovered_auto_eligible": sorted(set(newly) & set(new["discovery"]["auto_eligible"])),
            "candidates_on_approved_domains": new["on_approved_domains"]}  # fmt: skip


def build_report(stage9_dir: Path, amendment: SpecAmendment, key, catalogue=None) -> dict:
    paths = smoke.Paths(stage9_dir)
    approved = set(amendment.search_scope.approved_domains)
    review_dir = paths.root / "review"
    decisions = _decisions(paths.review_db)
    runs: dict[str, dict] = {}
    cards: dict[str, dict] = {}
    notes: list[str] = []
    folders = {name: paths.runs / art.folder for name, art in amendment.base_artifacts.items()}
    for label in ("A2", "B2"):
        found = run_folders(paths, label)
        if len(found) > 1:
            notes.append(f"{label}: {len(found)} artifact folders; the first is used")
        if found:
            folders[label] = found[0]
    for label, folder in folders.items():
        if not folder.is_dir():
            notes.append(f"{label}: artifact folder missing")
            continue
        runs[label] = summarize(folder, approved)
        cards[label] = _scorecard(key, folder, label, review_dir, decisions, catalogue)
    comparisons = {}
    for base, new in PAIRS:
        if base in runs and new in runs:
            checks = runs[new].get("post_run_checks") or {}
            known = set(checks.get("candidates_before") or []) or set(runs["A"]["discovery"]["domains"]) | \
                set(runs.get("B", {}).get("discovery", {}).get("domains", []))  # fmt: skip
            comparisons[f"{base}->{new}"] = compare(runs[base], runs[new], known)
        else:
            notes.append(f"{new}: not run; no comparison with {base}")
    total_new = sum((_usd(runs[n]["cost"]["charged_total_usd"]) for n in ("A2", "B2") if n in runs), Decimal(0))
    return {"amendment": f"{amendment.amendment_id} v{amendment.version}", "amendment_status": amendment.status,
            "runs": runs, "scorecards": cards, "comparisons": comparisons, "a2b2_total_usd": str(total_new),
            "notes": notes}  # fmt: skip


# --------------------------------------------------------------------------- markdown


def _pct(metric: dict) -> str:
    return "n/a" if metric.get("pct") is None else f"{metric['pct']}% ({metric['numerator']}/{metric['denominator']})"


def render(report: dict) -> str:
    L = ["# Stage 9.2 demo evaluation: A / B vs A2 / B2", "",
         f"Amendment {report['amendment']} ({report['amendment_status'].split(':')[0]}). Generated from saved "
         "artifacts only; no API calls.", "",
         "Labels: **VERIFIED** = recorded in the run artifacts or ledger; **HYPOTHESIS** = interpretation; "
         "**UNKNOWN** = needs a human check of the source pages.", ""]  # fmt: skip
    for note in report["notes"]:
        L.append(f"- Note: {note}")
    for name, cmp_ in report["comparisons"].items():
        base, new = name.split("->")
        L += ["", f"## {base} vs {new} (VERIFIED counts)", "", f"| Measure | {base} | {new} | Change |", "|---|---|---|---|"]
        for k, r in cmp_["rows"].items():
            L.append(f"| {k} | {r['base']} | {r['new']} | {r['delta']} |")
        for label in (base, new):
            c = report["scorecards"].get(label) or {}
            if c:
                L.append("")
                L.append(f"{label} scorer ({'human-verified' if c['human_verified'] else 'rules only, no human verification'}): "
                         f"exact-match precision {_pct(c['exact_match_precision'])}; price-comparison correctness "
                         f"{_pct(c['price_comparison_correctness'])}; retrieval vs key {_pct(c['retrieval_vs_answer_key'])}; "
                         f"domain eligibility {_pct(c['domain_eligibility'])}.")  # fmt: skip
        L += ["", f"Candidates on the 11 approved domains in {new}: {len(cmp_['candidates_on_approved_domains'])}"]
        for c in cmp_["candidates_on_approved_domains"]:
            L.append(f"- {c['product_id']} {c['domain']}: {c['match_status']} ({c['price_kind']}) {c['url']}")
        L += ["", f"Newly discovered domains in {new} (not in the database before the run): "
              f"{', '.join(cmp_['newly_discovered_domains']) or 'none'}; automatically eligible among them "
              f"(pending, not searched): {', '.join(cmp_['newly_discovered_auto_eligible']) or 'none'}. "
              "Their usefulness is UNKNOWN until a human review."]  # fmt: skip
    for label, r in report["runs"].items():
        L += ["", f"## Run {label}: {r['run_id']} ({r['status']})", "",
              f"- Cost (ledger {r['cost']['ledger_status']}): {r['cost']['charged_total_usd']} USD "
              f"(Exa {r['cost']['charged_exa_usd']}, OpenRouter {r['cost']['charged_openrouter_usd']}; reserved "
              f"{r['cost']['reserved_usd']}; refused attempts {r['cost']['refused_attempts']}), "
              f"{r['cost']['per_product_usd']} per product, {r['duration_s']} s.",
              f"- Outcome classes: {r['outcome_classes']}",
              f"- Pages by status: {r['pages']['by_status']}; extraction: {r['extraction']['by_status']}; "
              f"Task A: {r['extraction']['task_a_by_status']}",
              f"- Discovery: {r['discovery']['mode']}, {r['discovery']['candidates']} candidates, "
              f"{len(r['discovery']['pending'])} pending."]  # fmt: skip
        c = report["scorecards"].get(label) or {}
        if c:
            L.append(f"- Scorer ({'human-verified' if c['human_verified'] else 'rules only, no human verification'}): "
                     f"exact-match precision {_pct(c['exact_match_precision'])}; price-comparison correctness "
                     f"{_pct(c['price_comparison_correctness'])}; retrieval vs key {_pct(c['retrieval_vs_answer_key'])}; "
                     f"domain eligibility {_pct(c['domain_eligibility'])}.")  # fmt: skip
        for pid, pp in r["per_product"].items():
            L.append(f"- {pid}: {pp['matches']}, {pp['domains_with_candidate']}/{pp['domains_searched']} searched "
                     f"domains returned a candidate, comparable {pp['comparable_prices']}, alternative "
                     f"{pp['alternative_prices']}")  # fmt: skip
        fails = r["failures"]
        L.append(f"- System failures / truncation: {len(fails)}")
        for f in fails[:40]:
            L.append(f"  - {f['class']} {f['kind']} {f['product_id'] or ''} {f['domain'] or ''} {f['detail'] or ''}".rstrip())
        checks = r.get("post_run_checks")
        if checks is not None:
            L.append(f"- Post-run checks: {checks.get('problems') or 'all passed'}")
    L += ["", f"A2 + B2 total charged: {report['a2b2_total_usd']} USD.", "",
          "Not shown here (UNKNOWN until human verification): whether extracted prices, models and availability "
          "match the live pages; whether newly discovered domains are relevant. NOT_FOUND_IN_SEARCH never means a "
          "retailer does not sell the product.", ""]  # fmt: skip
    return "\n".join(L)


def main(argv: list[str] | None = None, *, amendment_path: Path = DEFAULT_A2B2_AMENDMENT,
         answer_key: Path = DEFAULT_ANSWER_KEY, catalogue=None) -> int:  # fmt: skip
    ap = argparse.ArgumentParser(description="Stage 9.2 A/B vs A2/B2 report from saved artifacts (no network)")
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    if catalogue is None:
        from app.core.config import Settings
        from app.services.catalogue import load_catalogue

        s = Settings()
        catalogue = load_catalogue(s.catalogue_path, s.catalogue_products_sheet, s.catalogue_competitors_sheet)
    report = build_report(args.dir, load_amendment(amendment_path), load_answer_key(answer_key), catalogue)
    out = args.out or (Path(args.dir) / "review")
    out.mkdir(parents=True, exist_ok=True)
    (out / "a2b2-report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    (out / "a2b2-report.md").write_text(render(report), encoding="utf-8")
    print(f"Wrote {out / 'a2b2-report.md'} and {out / 'a2b2-report.json'}")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
