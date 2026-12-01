"""Stage 9.4 offline validation of the saved Stage 9 artifacts (Runs A, B, A2, B2).

No network and no paid call: every test reads the git-ignored artifacts under data/stage9/ (skipped
when they are absent, e.g. on another machine) and sockets are blocked while the report is built.
Nothing under data/stage9/ is written; derived files go to tmp_path.

The behaviour under failure (budget refusal, partial runs, failed retrieval, extraction and Task A
failures, invalid evidence) is covered by the unit / integration suites named in
docs/stage9/README.md ("Stage 9.4"); these tests check that the real runs are classified and
reported the same way.
"""

import json
import shutil
import socket
from collections import Counter
from pathlib import Path

import pytest

from app.stage9 import report_a2b2, smoke
from app.stage9.amendment import check_base_artifacts, load_amendment
from app.stage9.evaluation import load_answer_key
from app.stage9.run_a2b2 import run_folders

STAGE9 = Path(__file__).resolve().parents[2] / "data" / "stage9"
pytestmark = pytest.mark.skipif(not (STAGE9 / "runs").is_dir() or not run_folders(smoke.Paths(STAGE9), "B2"),
                                reason="Stage 9 artifacts (A, B, A2, B2) are not present")  # fmt: skip


@pytest.fixture(scope="module")
def report(catalogue):
    """The A / B / A2 / B2 report built from the artifacts with every socket blocked."""
    real = socket.socket.connect

    def refuse(*a, **k):
        raise AssertionError("network access during an offline report")

    socket.socket.connect = refuse
    try:
        return report_a2b2.build_report(STAGE9, load_amendment(), load_answer_key(), catalogue)
    finally:
        socket.socket.connect = real


def test_the_pinned_a_and_b_artifacts_are_unchanged():
    assert check_base_artifacts(load_amendment(), STAGE9 / "runs") == []


def test_all_four_runs_load_and_report_without_the_network(report, tmp_path):
    assert set(report["runs"]) == {"A", "B", "A2", "B2"} and report["notes"] == []
    assert all(r["status"] == "COMPLETED" for r in report["runs"].values())
    assert set(report["comparisons"]) == {"A->A2", "B->B2"}
    md = report_a2b2.render(report)
    assert "## A vs A2" in md and "## B vs B2" in md


def test_a2_and_b2_kept_the_approved_scope(report):
    scope = load_amendment().search_scope
    for name in ("A2", "B2"):
        r = report["runs"][name]
        assert r["coverage"]["targets"] == 24 and r["coverage"]["domains_searched"] == 24
        assert r["coverage"]["targets_by_status"] == {"PRECONFIGURED": 13, "APPROVED": 11}
        assert r["discovery"]["mode"] == "LLM_ENABLED" and r["discovery"]["candidates"] > 0
        assert r["post_run_checks"]["problems"] == []
        assert not set(r["discovery"]["pending"]) & set(scope.targets)
        # No approved (search-only) domain produced a direct price comparison.
        assert all(c["price_kind"] != "DIRECT" for c in r["on_approved_domains"])


@pytest.mark.parametrize("name", ["A", "B", "A2", "B2"])
def test_no_match_is_never_a_system_failure(report, name):
    folder = STAGE9 / "runs" / report["runs"][name]["folder"]
    result = json.loads((folder / "result.json").read_text("utf-8"))
    legit = failed_no_match = 0
    for p in result["products"]:
        for c in p["matching"]["candidates"]:
            if c["match_status"] != "NO_MATCH":
                continue
            if (c.get("page") or {}).get("retrieved") and c["extraction_status"] == "COMPLETED":
                legit += 1
            else:
                failed_no_match += 1
    r = report["runs"][name]
    assert r["outcome_classes"].get("LEGITIMATE_NO_MATCH", 0) == legit
    # Every recorded failure is a retrieval, extraction, Task A, product or stage problem, never a match outcome.
    kinds = Counter(f["kind"].split()[0] for f in r["failures"] if f["class"] == "SYSTEM_FAILURE")
    assert set(kinds) <= {"retrieval", "extraction", "Task", "product", "stage", "search"}
    assert kinds.get("retrieval", 0) == sum(n for s, n in r["pages"]["by_status"].items() if s != "OK")


def test_budget_truncation_is_reported_apart_from_system_failures(report, tmp_path):
    src = STAGE9 / "runs" / report["runs"]["A2"]["folder"]
    copy = tmp_path / src.name
    shutil.copytree(src, copy)
    ledger = json.loads((copy / "ledger.json").read_text("utf-8"))
    ledger["run"]["refused_attempts"] = 2
    (copy / "ledger.json").write_text(json.dumps(ledger), "utf-8")
    approved = set(load_amendment().search_scope.approved_domains)
    truncated, original = report_a2b2.summarize(copy, approved), report_a2b2.summarize(src, approved)
    assert [f["class"] for f in truncated["failures"]].count("BUDGET_TRUNCATION") == 1
    assert [f for f in truncated["failures"] if f["class"] == "SYSTEM_FAILURE"] == \
        [f for f in original["failures"] if f["class"] == "SYSTEM_FAILURE"]  # fmt: skip
    assert truncated["outcome_classes"] == original["outcome_classes"]
    assert not [f for f in original["failures"] if f["class"] == "BUDGET_TRUNCATION"]  # A2 itself was not truncated


@pytest.mark.parametrize("name", ["A", "B", "A2", "B2"])
def test_unknown_coverage_stays_out_of_the_metrics(report, name):
    card, run = report["scorecards"][name], report["runs"][name]
    # Exact-match precision counts EXACT_MATCH outcomes only: never NOT_FOUND_IN_SEARCH or NO_MATCH.
    assert card["exact_match_precision"]["denominator"] == run["matches"]["EXACT_MATCH"]
    # Retrieval against the key never scores an UNKNOWN expectation or a product the run did not search.
    key = load_answer_key()
    scored = sum(1 for e in key.entries if e.product_id in run["product_ids"] for x in e.retailers
                 if x.expected.value == "EXACT_LISTED" and x.label.value != "UNKNOWN")  # fmt: skip
    r = card["retrieval_vs_answer_key"]
    assert r["denominator"] + r["excluded"].get("retailer not searched in this run", 0) == scored
    # Without a human verification file nothing is reported as verified.
    assert card["human_verified"] is False
    assert card["extraction_accuracy"]["pct"] is None and card["discovery_relevance"]["pct"] is None


def test_ledger_snapshots_match_the_pipeline_records(report):
    for name in ("A", "B", "A2", "B2"):
        folder = STAGE9 / "runs" / report["runs"][name]["folder"]
        entry = json.loads((folder / "ledger.json").read_text("utf-8"))["run"]
        assert entry["refused_attempts"] == 0
        assert entry["pipeline_exa_usd"] == entry["reported_exa_usd"] == entry["charged_exa_usd"]
        assert entry["pipeline_openrouter_usd"] == entry["reported_openrouter_usd"]
    b2 = json.loads((STAGE9 / "runs" / report["runs"]["B2"]["folder"] / "ledger.json").read_text("utf-8"))
    # B2: three OpenRouter attempts never answered (a transport retry), charged at their bound: NEEDS_REVIEW.
    no_response = [a for a in b2["attempts"] if a["outcome"] == "NO_RESPONSE"]
    assert b2["run"]["status"] == "NEEDS_REVIEW" and len(no_response) == b2["run"]["unreported_attempts"] == 3
    assert {a["provider"] for a in no_response} == {"openrouter"}


def test_the_final_verification_pack_covers_every_exact_and_price_eligible_result(report):
    from app.stage9 import final_pack

    pack = final_pack.collect(STAGE9)
    s = pack["sections"]
    assert len(s["A_exact_matches"]) == sum(r["matches"]["EXACT_MATCH"] for r in report["runs"].values())
    assert len(s["B_price_eligible"]) == sum(r["comparable_prices"] for r in report["runs"].values())
    assert all(i["verification_status"].startswith("UNVERIFIED") for v in s.values() for i in v)
    assert {i["match"]["status"] for i in s["C_similar_sample"]} == {"SIMILAR_MATCH"}
    assert {i["match"]["status"] for i in s["C_review_sample"]} == {"REVIEW_REQUIRED"}
    rows = final_pack.csv_rows(pack)
    expected = {(r["item_id"], r["section"]) for r in rows}
    assert final_pack.check(rows, expected) == ([], [])  # nothing decided yet, nothing wrong
    bad = [{**rows[0], "decision": "REJECT"}] + rows[1:]
    done, problems = final_pack.check(bad, expected)
    assert len(done) == 1 and any("reviewer" in p for p in problems) and any("note" in p for p in problems)
    ok = [{**rows[0], "decision": "accept", "reviewer": "x", "checked_at": "2026-12-01"}] + rows[1:]
    assert final_pack.check(ok, expected) == ([{**ok[0], "decision": "ACCEPT"}], [])


def test_the_walkthrough_replay_serves_the_recorded_runs_and_refuses_new_ones(tmp_path):
    from fastapi.testclient import TestClient

    from app.stage9 import replay

    before = (STAGE9 / "review.sqlite3").read_bytes()
    app, runs = replay.build_app(STAGE9, tmp_path)
    assert [label for label, _ in runs] == ["A", "B", "A2", "B2"]
    with TestClient(app) as client:
        listed = {r["run_id"] for r in client.get("/api/runs").json()}
        assert {rid for _, rid in runs} <= listed
        for _, rid in runs:
            assert client.get(f"/api/runs/{rid}/result").status_code == 200
            assert client.get(f"/api/runs/{rid}/events").json()
        # No provider keys: a new run cannot start, so nothing can be charged.
        assert client.post("/api/runs", json={"product_ids": ["SB-001"]}).status_code == 503
        assert client.get("/api/review/candidates").status_code == 200
    assert (STAGE9 / "review.sqlite3").read_bytes() == before
