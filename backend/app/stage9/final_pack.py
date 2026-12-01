"""Stage 9 final human-verification pack for Runs A, B, A2 and B2 (artifacts only, no network).

    python -m app.stage9.final_pack build --dir ../data/stage9    # write the pack (refuses to overwrite decisions)
    python -m app.stage9.final_pack check --dir ../data/stage9    # validate the filled decisions file

`build` writes DIR/review/final-verification/:
  verification-pack.md / .json   every EXACT_MATCH, every price-comparison-eligible result, a sample of
                                 SIMILAR_MATCH and REVIEW_REQUIRED, and NO_MATCH spot checks, with the
                                 page evidence the run recorded. Every item is UNVERIFIED.
  verification-decisions.csv     one row per item; the reviewer fills decision / reviewer / checked_at /
                                 notes. It is never overwritten once it exists.
`check` validates the decisions file and writes verification-decisions.validated.json. Run artifacts,
the ledger and the evaluation database are only read.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from app.stage9 import smoke
from app.stage9.amendment import DEFAULT_A2B2_AMENDMENT, load_amendment
from app.stage9.evaluation import DEFAULT_ANSWER_KEY, load_answer_key
from app.stage9.run_a2b2 import run_folders

UNVERIFIED = "UNVERIFIED (awaiting human check)"
DECISIONS = ("ACCEPT", "REJECT", "UNSURE")
CSV_FIELDS = ("item_id", "section", "run", "product_id", "domain", "match_status", "price_eligible", "product_url",
              "question", "decision", "reviewer", "checked_at", "notes")  # fmt: skip
# Per product and status, at most this many SIMILAR / REVIEW items are sampled (A2 / B2 first).
SAMPLE_PER_PRODUCT = 2
# NO_MATCH results the evaluator flagged for a spot check (possible false negatives), by URL fragment.
NO_MATCH_SPOT_CHECKS = ("giggear.co.uk/ashdown-artisan-flame-4-string-bass-guitar",
                        "audiodirect.co.uk/products/ashdown-roasted-saint-soap-bass-guitar-ice-blue")  # fmt: skip


def run_dirs(root: Path) -> dict[str, Path]:
    amendment = load_amendment(DEFAULT_A2B2_AMENDMENT)
    out = {n: root / "runs" / a.folder for n, a in amendment.base_artifacts.items()}
    for label in ("A2", "B2"):
        found = run_folders(smoke.Paths(root), label)
        if found:
            out[label] = found[0]
    return out


def _evidence(intel: dict, field: str) -> dict | None:
    return next((e for e in intel.get("field_evidence") or [] if e.get("field") == field), None)


def _quote(intel: dict, field: str) -> str | None:
    e = _evidence(intel, field)
    return e and e.get("quote")


def item(run: str, run_id: str, product: dict, m: dict, intel: dict, scorer_flags: list[str],
         price_excluded: bool) -> dict:  # fmt: skip
    price, comp, avail = m.get("price") or {}, m.get("comparison") or {}, m.get("availability") or {}
    proposal = intel.get("match_proposal") or {}
    variants = [{"attribute": v["attribute"], "result": v["result"], "expected": v.get("expected"), "note": v.get("note")}
                for v in m.get("variants") or [] if v.get("result") not in ("NOT_APPLICABLE",)]  # fmt: skip
    uncertainties = list(((m.get("intelligence") or {}).get("uncertainties")) or [])
    uncertainties += [f"{i.get('kind') or i.get('type')}: {i.get('description') or i.get('text') or ''}".strip()
                      for i in intel.get("extraction_issues") or [] if isinstance(i, dict)]  # fmt: skip
    uncertainties += [f"review: {r}" for r in m.get("review_reasons") or [] if not any(r in u for u in uncertainties)]
    if m.get("proposed_match") and m.get("proposal_agreement") not in (None, "AGREES"):
        uncertainties.append(f"LLM 2 proposed {m.get('proposed_match')} ({m.get('proposal_agreement')}); Python decides")
    if (intel.get("page") or {}).get("status") == "OK" and (intel.get("page") or {}).get("cache_source") == "cached":
        uncertainties.append("page content came from the provider cache: retrieval time is not the retailer's update time")
    pid = product["product_id"]
    return {
        "item_id": f"{run}:{m['candidate_id']}", "verification_status": UNVERIFIED, "run": run, "run_id": run_id,
        "product": {"id": pid, "name": product.get("product_name"), "brand": product.get("brand"),
                    "model": product.get("manufacturer_model"), "stompbox_price": product.get("stompbox_price")},
        "competitor": {"domain": m["competitor"]["domain"], "name": m["competitor"].get("company_name"),
                       "type": m["competitor"].get("company_type"), "basis": m["competitor"].get("approval_status"),
                       "price_benchmark": m["competitor"].get("price_benchmark")},
        "source_url": m["product_url"], "retrieved_at": (intel.get("page") or {}).get("retrieved_at"),
        "page_status": (intel.get("page") or {}).get("status"), "page_type": intel.get("page_type"),
        "extracted": {"title": intel.get("product_title"), "title_quote": _quote(intel, "product_title"),
                      "brand": intel.get("brand"), "model": intel.get("model"), "model_quote": _quote(intel, "model"),
                      "sku": intel.get("sku"), "sku_quote": _quote(intel, "sku")},
        "match": {"status": m["match_status"], "confidence": m.get("match_confidence"), "reasons": m.get("match_reasons"),
                  "variant_checks": variants, "condition": (m.get("condition") or {}).get("condition"),
                  "condition_note": (m.get("condition") or {}).get("note"),
                  "llm2_proposal": m.get("proposed_match"), "agreement": m.get("proposal_agreement"),
                  "llm2_reasons": [{"text": r.get("text"), "quote": r.get("quote"), "verified": r.get("verified")}
                                   for r in proposal.get("reasons") or []]},
        "price": {"status": price.get("status"), "evidence_status": price.get("evidence_status"),
                  "amount": price.get("price"), "currency": price.get("currency"), "quote": price.get("quote"),
                  "kind": m.get("price_kind"), "reasons": price.get("reasons")},
        "availability": {"status": avail.get("status"), "quote": avail.get("quote"), "reason": avail.get("reason")},
        "comparison": {"eligible": bool(comp.get("eligible")), "reasons": comp.get("reasons"),
                       "stompbox_price": comp.get("stompbox_price"), "competitor_price": comp.get("competitor_price"),
                       "difference_gbp": comp.get("difference_gbp"),
                       "price_scoring_excluded_by_answer_key": price_excluded,
                       "baseline_note": "SB-028 Stompbox price £579 is an UNCONFIRMED (sale) baseline" if pid == "SB-028"
                       else None},
        "uncertainties": uncertainties, "scorer_flags": scorer_flags,
    }  # fmt: skip


def collect(root: Path) -> dict:
    key = load_answer_key(DEFAULT_ANSWER_KEY)
    excluded = {e.product_id for e in key.entries if not e.price_scoring_eligible}
    report_flags = _scorer_flags(root)
    sections: dict[str, list[dict]] = {"A_exact_matches": [], "B_price_eligible": [], "C_similar_sample": [],
                                       "C_review_sample": [], "D_no_match_spot_checks": []}  # fmt: skip
    sampled: dict[tuple, int] = {}
    order = ["A2", "B2", "A", "B"]  # sample from the final runs first
    dirs = run_dirs(root)
    for run in order:
        folder = dirs.get(run)
        if folder is None:
            continue
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        run_id = json.loads((folder / "manifest.json").read_text(encoding="utf-8")).get("run_id")
        for p in result.get("products") or []:
            intel_by_id = {c["candidate_id"]: c for c in (p.get("intelligence") or {}).get("candidates") or []}
            product = p.get("matching") or {}
            for m in sorted(product.get("candidates") or [], key=lambda c: c["product_url"]):
                intel = intel_by_id.get(m["candidate_id"], {})
                flags = report_flags.get((run, m["product_url"]), [])
                it = item(run, run_id, product, m, intel, flags, p["product_id"] in excluded)
                st = m["match_status"]
                if st == "EXACT_MATCH":
                    sections["A_exact_matches"].append(it)
                if it["comparison"]["eligible"]:
                    sections["B_price_eligible"].append(it)
                if st in ("SIMILAR_MATCH", "REVIEW_REQUIRED"):
                    k = (st, p["product_id"])
                    if sampled.get(k, 0) < SAMPLE_PER_PRODUCT and run in ("A2", "B2"):
                        sampled[k] = sampled.get(k, 0) + 1
                        sections["C_similar_sample" if st == "SIMILAR_MATCH" else "C_review_sample"].append(it)
                if st == "NO_MATCH" and run in ("A2", "B2") and any(f in m["product_url"] for f in NO_MATCH_SPOT_CHECKS):
                    sections["D_no_match_spot_checks"].append(it)
    for v in sections.values():
        v.sort(key=lambda i: (["A", "A2", "B", "B2"].index(i["run"]), i["product"]["id"], i["competitor"]["domain"],
                              i["source_url"]))  # fmt: skip
    return {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "runs": {k: v.name for k, v in dirs.items()}, "verification_status": UNVERIFIED,
            "sample_rule": f"C: up to {SAMPLE_PER_PRODUCT} per product and status from A2 / B2, in URL order",
            "sections": sections}  # fmt: skip


def _scorer_flags(root: Path) -> dict[tuple, list[str]]:
    """Exact-match failures the rule-based scorer reported (from the saved A2 / B2 report, if built)."""
    path = root / "review" / "a2b2-report.json"
    if not path.is_file():
        return {}
    report = json.loads(path.read_text(encoding="utf-8"))
    out: dict[tuple, list[str]] = {}
    for run, card in (report.get("scorecards") or {}).items():
        for f in (card.get("exact_match_precision") or {}).get("failures") or []:
            url, _, why = f.partition(": ")
            out.setdefault((run, url), []).append(f"scorer rule: {why}")
    return out


QUESTIONS = {
    "A_exact_matches": "Is this page the same product and the required variant, new, single item (not a bundle)?",
    "B_price_eligible": "Is the quoted price the page's current standard displayed GBP price (not was/RRP/finance/delivery)?",
    "C_similar_sample": "Is this correctly NOT the exact product, but a related alternative?",
    "C_review_sample": "Is human review the right outcome (identity or variant genuinely unconfirmed on the page)?",
    "D_no_match_spot_checks": "Is NO_MATCH right, or is this a missed match / alternative (false negative)?",
}
TITLES = {
    "A_exact_matches": "A. Every proposed EXACT_MATCH",
    "B_price_eligible": "B. Every price-comparison-eligible result",
    "C_similar_sample": "C1. Sample of SIMILAR_MATCH outcomes",
    "C_review_sample": "C2. Sample of REVIEW_REQUIRED outcomes",
    "D_no_match_spot_checks": "D. NO_MATCH spot checks (possible false negatives)",
}


def render(pack: dict) -> str:
    L = ["# MarketLens Stage 9: human verification pack", "",
         f"Generated {pack['generated_at']} from saved run artifacts only (no API calls). Runs: "
         + ", ".join(f"{k} = `{v}`" for k, v in pack["runs"].items()) + ".", "",
         "**Every item below is UNVERIFIED.** It shows what MarketLens recorded; nothing here has been checked "
         "against the live page by a person. Record decisions in `verification-decisions.csv` (ACCEPT / REJECT / "
         "UNSURE, reviewer, date, notes), then run `python -m app.stage9.final_pack check --dir ../data/stage9`. "
         "Run artifacts are never edited.", "",
         "Pages may have changed since retrieval: judge the page as the quotes show it, and note any live difference.", ""]  # fmt: skip
    counts = {k: len(v) for k, v in pack["sections"].items()}
    L += ["| Section | Items |", "|---|---|"] + [f"| {TITLES[k]} | {n} |" for k, n in counts.items()] + [""]
    for sec, items in pack["sections"].items():
        L += [f"## {TITLES[sec]}", "", f"Question: {QUESTIONS[sec]}", ""]
        if sec == "C_similar_sample" or sec == "C_review_sample":
            L += [f"Sample rule: {pack['sample_rule']}.", ""]
        if not items:
            L += ["None in these runs.", ""]
        for i in items:
            p, c, x, m, pr, av, cmp_ = (i["product"], i["competitor"], i["extracted"], i["match"], i["price"],
                                        i["availability"], i["comparison"])  # fmt: skip
            L += [f"### `{i['item_id']}` {p['id']} at {c['domain']}: {m['status']}", "",
                  f"- **Status:** {i['verification_status']}",
                  f"- **Stompbox:** {p['id']} {p['name']} ({p['brand']} / {p['model']}), £{p['stompbox_price']}",
                  f"- **Competitor:** {c['name'] or c['domain']} (`{c['domain']}`, {c['type']}, {c['basis']}, "
                  f"benchmark {'yes' if c['price_benchmark'] else 'no'})",
                  f"- **Source:** {i['source_url']} (retrieved {i['retrieved_at']}, page {i['page_status']}, "
                  f"type {i['page_type']})",
                  f"- **Extracted:** title \"{x['title']}\"; brand {x['brand']}; model {x['model']}; SKU {x['sku']}",
                  f"- **Quotes:** title \"{x['title_quote']}\"; model \"{x['model_quote']}\"" +
                  (f"; SKU \"{x['sku_quote']}\"" if x['sku_quote'] else ""),
                  f"- **Price:** {pr['amount']} {pr['currency']} ({pr['status']}, evidence {pr['evidence_status']}, kind "
                  f"{pr['kind']}); quote \"{pr['quote']}\"",
                  f"- **Availability:** {av['status']}; quote \"{av['quote']}\"",
                  f"- **Match rationale ({m['confidence']}):** " + "; ".join(m["reasons"] or []),
                  ]  # fmt: skip
            checks = [f"{v['attribute']} {v['result']}" + (f" ({v['note']})" if v.get("note") else "")
                      for v in m["variant_checks"]]  # fmt: skip
            if checks:
                L.append("- **Variant checks:** " + "; ".join(checks))
            L.append(f"- **Condition:** {m['condition']} ({m['condition_note']})")
            if m["llm2_proposal"]:
                L.append(f"- **LLM 2 proposal:** {m['llm2_proposal']} ({m['agreement']}); " + "; ".join(
                    f"{r['text']} [\"{r['quote']}\", {'verified' if r['verified'] else 'not verified'}]"
                    for r in m["llm2_reasons"]))  # fmt: skip
            elig = "ELIGIBLE" if cmp_["eligible"] else "not eligible"
            line = f"- **Price comparison:** {elig}" + "".join(f"; {r}" for r in cmp_["reasons"] or [])
            if cmp_["eligible"]:
                line += f"; difference (competitor − Stompbox) £{cmp_['difference_gbp']}"
            if cmp_["price_scoring_excluded_by_answer_key"]:
                line += "; excluded from price scoring by the answer key"
            if cmp_["baseline_note"]:
                line += f"; {cmp_['baseline_note']}"
            L.append(line)
            for u in i["uncertainties"] + i["scorer_flags"]:
                L.append(f"- **Uncertainty:** {u}")
            L.append("")
    return "\n".join(L)


def csv_rows(pack: dict) -> list[dict]:
    rows = []
    for sec, items in pack["sections"].items():
        for i in items:
            rows.append({"item_id": i["item_id"], "section": sec, "run": i["run"], "product_id": i["product"]["id"],
                         "domain": i["competitor"]["domain"], "match_status": i["match"]["status"],
                         "price_eligible": "yes" if i["comparison"]["eligible"] else "no",
                         "product_url": i["source_url"], "question": QUESTIONS[sec], "decision": "", "reviewer": "",
                         "checked_at": "", "notes": ""})  # fmt: skip
    return rows


def check(rows: list[dict], expected: set[tuple[str, str]]) -> tuple[list[dict], list[str]]:
    problems, done = [], []
    seen = set()
    for n, r in enumerate(rows, start=2):
        k = (r.get("item_id", ""), r.get("section", ""))
        if k not in expected:
            problems.append(f"row {n}: unknown item {k}")
            continue
        seen.add(k)
        d = (r.get("decision") or "").strip().upper()
        if not d:
            continue
        if d not in DECISIONS:
            problems.append(f"row {n}: decision {d!r} is not one of {DECISIONS}")
        if not (r.get("reviewer") or "").strip() or not (r.get("checked_at") or "").strip():
            problems.append(f"row {n}: a decision needs reviewer and checked_at")
        if d == "REJECT" and not (r.get("notes") or "").strip():
            problems.append(f"row {n}: a REJECT needs a note saying what the page really shows")
        done.append({**r, "decision": d})
    missing = expected - seen
    if missing:
        problems.append(f"{len(missing)} item(s) missing from the file")
    return done, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Stage 9 final human-verification pack (artifacts only)")
    ap.add_argument("cmd", choices=("build", "check"))
    ap.add_argument("--dir", type=Path, required=True)
    args = ap.parse_args(argv)
    out = Path(args.dir) / "review" / "final-verification"
    pack = collect(Path(args.dir))
    expected = {(r["item_id"], r["section"]) for r in csv_rows(pack)}
    decisions = out / "verification-decisions.csv"
    if args.cmd == "build":
        out.mkdir(parents=True, exist_ok=True)
        (out / "verification-pack.json").write_text(json.dumps(pack, indent=1, ensure_ascii=False), encoding="utf-8")
        (out / "verification-pack.md").write_text(render(pack), encoding="utf-8")
        if decisions.exists():
            print(f"{decisions} exists: left unchanged")
        else:
            with decisions.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
                w.writeheader()
                w.writerows(csv_rows(pack))
        print(f"Wrote {out} ({len(expected)} items, all UNVERIFIED)")
        return 0
    if not decisions.is_file():
        print(f"{decisions} not found; run build first", file=sys.stderr)
        return 2
    with decisions.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    done, problems = check(rows, expected)
    print(json.dumps({"decided": len(done), "items": len(expected), "problems": problems}, indent=1))
    if problems:
        return 2
    (out / "verification-decisions.validated.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
