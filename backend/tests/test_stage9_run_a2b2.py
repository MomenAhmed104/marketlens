"""Stage 9.2 A2 / B2 under amendment stage9-a2b2: amendment, runner, post-run checks and report.

Offline only: mocked Exa and OpenRouter transports, a temporary ledger and evaluation database,
fake keys, temporary copies of the answer key and the amendment. Runs A and B are produced in
the temporary folder by the unchanged run_ab command, exactly as in the live evaluation."""

import json
import shutil
from decimal import Decimal

import httpx
import pytest

from app.agents.discovery.agent import CompetitorDiscoveryAgent
from app.agents.intelligence import ProductIntelligenceAgent
from app.schemas.competitor import CompanyType
from app.schemas.review import ReviewDecision
from app.services.llm import build_llm1, build_llm2
from app.services.review_store import ReviewStore
from app.services.search import build_provider
from app.stage9 import report_a2b2, run_a2b2, run_ab, smoke
from app.stage9.amendment import (
    DEFAULT_A2B2_AMENDMENT,
    artifact_hashes,
    check_amendment,
    check_base_artifacts,
    load_amendment,
)
from app.stage9.budget import BudgetLedger
from app.stage9.evaluation import DEFAULT_ANSWER_KEY, answer_key_sha256, load_answer_key
from app.stage9.isolated_db import Approval, apply_decisions

PRICES = ["--exa-search-usd", "0.007", "--exa-page-usd", "0.001", "--llm-input-usd-per-token", "0.00000025",
          "--llm-output-usd-per-token", "0.000001"]
FAKE = {"exa_api_key": "exa-test-key", "openrouter_api_key": "or-test-key", "llm1_model": "test/m1",
        "llm2_model": "test/m2", "search_provider": "exa", "discovery_use_llm": True}
NEW_SHOP = "newshop-music.co.uk"
NEWER_SHOP = "brand-new-music.co.uk"


class Web:
    """Mock Exa (cheap: $0.001 per search) and OpenRouter.

    Global searches return `shop`; domain searches return one RC-5 product page on that domain.
    OpenRouter answers 'not json' (LLM calls fail validation: discovery still runs in LLM_ENABLED
    mode with failed classifications, extraction fails; both are recorded, never invented)."""

    def __init__(self, shop=NEW_SHOP, search_cost=0.001):
        self.shop, self.search_cost = shop, search_cost
        self.searches, self.contents, self.llm = [], [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if request.url.host == "api.exa.ai" and request.url.path == "/search":
            self.searches.append(body)
            dom = (body.get("includeDomains") or [self.shop])[0]
            return httpx.Response(200, json={"requestId": "s", "costDollars": {"total": self.search_cost}, "results": [
                {"url": f"https://www.{dom}/boss-rc-5-loop-station", "title": "Boss RC-5 Loop Station",
                 "highlights": ["Boss RC-5 Loop Station pedal"]}]})  # fmt: skip
        if request.url.host == "api.exa.ai":
            self.contents.append(body)
            urls = body["urls"]
            return httpx.Response(200, json={"requestId": "c", "costDollars": {"total": 0.0001 * len(urls)},
                                             "statuses": [{"id": u, "status": "success"} for u in urls],
                                             "results": [{"url": u, "id": u, "title": "Boss RC-5 Loop Station",
                                                          "text": "Boss RC-5 Loop Station. £219.00. In stock. " * 20}
                                                         for u in urls]})  # fmt: skip
        self.llm.append(body)
        return httpx.Response(200, json={"id": "gen", "model": "m", "usage": {"prompt_tokens": 900,
                                         "completion_tokens": 50, "cost": 0.00001},
                                         "choices": [{"message": {"content": "not json"}, "finish_reason": "stop"}]})  # fmt: skip

    def product_search_domains(self):
        return [b["includeDomains"][0] for b in self.searches
                if b.get("includeDomains") and b["includeDomains"][0] not in (NEW_SHOP, NEWER_SHOP)]  # fmt: skip


def fake_providers(web, catalogue, llm1=True):
    def prepare(app):
        deps = app.state.run_manager.d
        s = deps.settings

        def client():
            return httpx.AsyncClient(transport=httpx.MockTransport(web))

        async def disc(decisions):
            return CompetitorDiscoveryAgent(build_provider("exa", s, client()), build_llm1(s, client()) if llm1 else None,
                                            s, catalogue.competitors, [p.category for p in catalogue.products.values()],
                                            llm_disabled_reason=None if llm1 else "test: no LLM 1",
                                            review_decisions=decisions)  # fmt: skip

        async def intel(targets, skipped):
            return ProductIntelligenceAgent(build_provider("exa", s, client()), build_llm2(s, client()), s, targets,
                                            skipped)  # fmt: skip

        deps.discovery_factory, deps.intelligence_factory = disc, intel

    return prepare


def args(cmd, run, d, *extra):
    return [cmd, "--run", run, "--dir", str(d), *PRICES, *extra]


def last_json(text):
    return json.loads(text[text.rindex("\n{") + 1:] if "\n{" in text else text)


REAL = load_amendment()


def decisions():
    s = REAL.search_scope
    return ([Approval(domain=d, company_type=CompanyType.RETAILER) for d in s.approved_domains]
            + [Approval(domain=d, decision=ReviewDecision.REJECTED) for d in s.rejected_domains])  # fmt: skip


def write_amendment(path, runs_dir, key, *, status="APPROVED 2026-11-24 (test)", **changes):
    raw = json.loads(DEFAULT_A2B2_AMENDMENT.read_text("utf-8"))
    raw["status"] = status
    raw["amends_answer_key_sha256"] = answer_key_sha256(key)
    for name, label in (("A", "runA"), ("B", "runB")):
        folder = run_ab.existing_artifacts(smoke.Paths(runs_dir.parent), name)[0]
        run_id = json.loads((folder / "manifest.json").read_text("utf-8"))["run_id"]
        raw["base_artifacts"][name] = {"folder": folder.name, "run_id": run_id, "sha256": artifact_hashes(folder)}
    raw.update(changes)
    path.write_text(json.dumps(raw), "utf-8")
    return path


@pytest.fixture(scope="module")
def base(tmp_path_factory, catalogue):
    """Runs A and B through the unchanged run_ab command (mocked), then the 13 decisions."""
    root = tmp_path_factory.mktemp("a2b2")
    d = root / "stage9"
    assert smoke.main(["setup", "--dir", str(d)]) == 0
    key = root / "answer-key.json"
    shutil.copy(DEFAULT_ANSWER_KEY, key)
    web = Web()
    for name in ("A", "B"):
        assert run_ab.main(["run", "--run", name, "--dir", str(d), *PRICES], settings_overrides=FAKE,
                           prepare_app=fake_providers(web, catalogue, llm1=False), answer_key=key) == 0  # fmt: skip
    apply_decisions(d / "review.sqlite3", decisions())
    snapshot = root / "snapshot"
    shutil.copytree(d, snapshot)
    return root, snapshot, key


@pytest.fixture
def stage9(base, tmp_path):
    """A fresh copy of the post-A/B state for each test, with an APPROVED test amendment."""
    _, snapshot, key = base
    d = tmp_path / "stage9"
    shutil.copytree(snapshot, d)
    amend = write_amendment(tmp_path / "amendment.json", d / "runs", key)
    return d, key, amend


def run(cmd, name, d, key, amend, capsys, web=None, catalogue=None, extra=()):
    code = run_a2b2.main(args(cmd, name, d, *extra), settings_overrides=FAKE, answer_key=key, amendment_path=amend,
                         prepare_app=fake_providers(web, catalogue) if web else None)  # fmt: skip
    return code, capsys.readouterr()


# --------------------------------------------------------------------------- the amendment file


def test_the_amendment_pins_the_approved_key_and_preserves_it():
    key = load_answer_key()
    assert check_amendment(REAL, key, answer_key_sha256(DEFAULT_ANSWER_KEY)) == []
    assert REAL.approved  # approved by the user on 1 Dec 2026
    assert REAL.budget.per_run_cap_usd == "0.90" and REAL.budget.combined_cap_usd == "1.80"
    for r in REAL.planned_runs:
        original = next(p for p in key.planned_runs if p.name == r.name)
        assert r.run_discovery is True and original.run_discovery is False  # the one change
        assert r.product_ids == original.product_ids
    s = REAL.search_scope
    assert len(s.configured_domains) == 13 and len(s.approved_domains) == 11 and len(s.rejected_domains) == 2
    assert s.expected_target_count == 24 and s.approved_benchmark_eligible is False and s.automatic_search is False
    # Price exclusions unchanged: the key still decides them.
    assert {e.product_id for e in key.entries if not e.price_scoring_eligible} == {"SB-001", "SB-028"}
    codes = {o.code for o in REAL.outcome_classes}
    assert {"SYSTEM_FAILURE", "BUDGET_TRUNCATION", "LEGITIMATE_NO_MATCH", "NOT_FOUND_IN_SEARCH",
            "UNKNOWN_COVERAGE"} <= codes  # fmt: skip


def test_the_amendment_matches_the_workbook(catalogue):
    from app.services.domains import registrable_domain

    assert sorted({registrable_domain(c.domain) for c in catalogue.competitors}) == sorted(REAL.search_scope.configured_domains)


def test_an_edited_answer_key_invalidates_the_amendment(tmp_path):
    key = tmp_path / "k.json"
    raw = json.loads(DEFAULT_ANSWER_KEY.read_text("utf-8"))
    raw["prepared_from"].append("edited")
    key.write_text(json.dumps(raw), "utf-8")
    assert any("SHA-256" in p for p in check_amendment(REAL, load_answer_key(key), answer_key_sha256(key)))


# --------------------------------------------------------------------------- preflight


def test_check_passes_with_an_approved_amendment_and_reports_the_scope(stage9, capsys):
    d, key, amend = stage9
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 0, out.out
    report = json.loads(out.out.split("\nPreflight passed")[0])
    scope = report["scope"]
    assert scope["run_discovery"] is True and scope["automatic_search"] is False
    assert scope["domains"] == REAL.search_scope.targets and len(scope["domains"]) == 24
    assert report["worst_case"]["reservation_usd"] == str(run_a2b2.RUN_CAP_USD) and report["worst_case"]["llm1_calls"] > 0
    assert report["projection"]["verdict"] == "FITS" and report["projection"]["label"] == "HYPOTHESIS"


def test_a_draft_amendment_blocks_the_run(stage9, tmp_path, capsys):
    d, key, _ = stage9
    amend = write_amendment(tmp_path / "draft.json", d / "runs", key, status="DRAFT: test")
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 2 and "is not approved" in out.out


@pytest.mark.parametrize("change, fragment", [
    ([Approval(domain="extra-shop.co.uk", company_type=CompanyType.RETAILER)], "approved domains differ"),
    ([Approval(domain="absolutemusic.co.uk", company_type=CompanyType.RETAILER, benchmark_eligible=True)],
     "benchmark permission"),
])  # fmt: skip
def test_the_decisions_must_be_exactly_the_amendments(stage9, capsys, change, fragment):
    d, key, amend = stage9
    try:
        apply_decisions(d / "review.sqlite3", change)
    except Exception:
        # A conflicting decision is refused by isolated_db; write the change through the store instead.
        store = ReviewStore(d / "review.sqlite3")
        rec = next(x for x in store.list_decisions() if x.domain == change[0].domain)
        store.update_decision(rec.model_copy(update={"benchmark_eligible": True}))
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 2 and fragment in out.out


def test_a_changed_base_artifact_blocks_the_run(stage9, capsys):
    d, key, amend = stage9
    folder = run_ab.existing_artifacts(smoke.Paths(d), "A")[0]
    (folder / "result.json").write_text((folder / "result.json").read_text("utf-8") + " ", "utf-8")
    assert check_base_artifacts(load_amendment(amend), d / "runs")
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 2 and "result.json changed" in out.out


def test_b2_before_a2_is_refused(stage9, capsys):
    d, key, amend = stage9
    code, out = run("check", "B2", d, key, amend, capsys)
    assert code == 2 and "B2 needs exactly one A2 run first" in out.out


def test_automatic_search_is_forced_off(stage9, capsys):
    d, key, amend = stage9
    code = run_a2b2.main(args("check", "A2", d), settings_overrides={**FAKE, "pipeline_search_auto_approved": True},
                         answer_key=key, amendment_path=amend)  # fmt: skip
    assert code == 0
    capsys.readouterr()


def test_llm1_is_required(stage9, capsys):
    d, key, amend = stage9
    code = run_a2b2.main(args("check", "A2", d), settings_overrides={**FAKE, "llm1_model": None}, answer_key=key,
                         amendment_path=amend)  # fmt: skip
    assert code == 2 and "LLM 1 is not configured" in capsys.readouterr().out


def test_a_projection_over_the_cap_needs_an_explicit_decision(stage9, capsys, monkeypatch):
    d, key, amend = stage9
    real = run_a2b2.projection

    def pricey(*a, **k):
        p = real(*a, **k)
        return {**p, "projected_low_usd": "0.736", "projected_high_usd": "0.774", "verdict": "EXCEEDS"}

    monkeypatch.setattr(run_a2b2, "projection", pricey)
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 2 and "does not reliably fit" in out.out
    code, out = run("check", "A2", d, key, amend, capsys, extra=("--accept-truncation-risk",))
    assert code == 0


def test_projection_uses_the_base_runs_real_costs(stage9):
    d, _, amend = stage9
    a = load_amendment(amend)
    settings = run_ab.run_settings(smoke.Paths(d), {"exa_search": Decimal("0.007"), "exa_page": Decimal("0.001"),
                                                    "llm_input": Decimal("0.00000025"), "llm_output": Decimal("0.000001")},
                                   **FAKE)  # fmt: skip
    from app.stage9.budget import UnitPrices

    p = run_a2b2.projection(d / "runs" / a.base_artifacts["A"].folder, 3, 13, 24, settings,
                            UnitPrices.from_settings(settings), Decimal("0.75"))  # fmt: skip
    assert p["extra_product_searches"] == 33 and p["avg_cost_per_product_search_usd"] == "0.00100"
    assert Decimal(p["projected_low_usd"]) <= Decimal(p["projected_high_usd"])


# --------------------------------------------------------------------------- post-run checks (unit)


def _result(**kw):
    s = REAL.search_scope
    targets = ([{"domain": x, "approval_status": "PRECONFIGURED", "price_benchmark": True} for x in s.configured_domains]
               + [{"domain": x, "approval_status": "APPROVED", "price_benchmark": False} for x in s.approved_domains])
    res = {"search_targets": targets, "new_pending_domains": [NEW_SHOP],
           "discovery": {"mode": "LLM_ENABLED", "candidates": [{"domain": NEW_SHOP}]},
           "products": [{"intelligence": {"domains": [{"domain": x, "queries": ["q"]} for x in s.targets]}}]}
    res.update(kw)
    return res  # fmt: skip


SNAP = {"domain_decisions": [["a.co.uk", "APPROVED", 1, "{}"]], "decision_history": []}


def test_post_run_checks_pass_on_a_clean_result():
    assert run_a2b2.post_run_checks(_result(), REAL, SNAP, SNAP, set()) == []


@pytest.mark.parametrize("mutate, fragment", [
    (lambda r: r["products"][0]["intelligence"]["domains"].append({"domain": NEW_SHOP, "queries": ["q"]}),
     "pending domain(s) searched"),
    (lambda r: r["products"][0]["intelligence"]["domains"].append({"domain": "justpedals.co.uk", "queries": ["q"]}),
     "rejected domain(s) searched"),
    (lambda r: r["search_targets"].pop(), "search targets were"),
    (lambda r: r["search_targets"][-1].update(price_benchmark=True), "benchmark target"),
    (lambda r: r["search_targets"][-1].update(approval_status="AUTO_APPROVED"), "automatic target"),
    (lambda r: r["discovery"].update(mode="LLM_DISABLED"), "without LLM 1"),
    (lambda r: r.update(discovery=None), "discovery did not run"),
])  # fmt: skip
def test_post_run_checks_catch_scope_violations(mutate, fragment):
    r = _result()
    mutate(r)
    assert any(fragment in p for p in run_a2b2.post_run_checks(r, REAL, SNAP, SNAP, set()))


def test_post_run_checks_catch_changed_decisions_and_decided_new_candidates():
    after = {"domain_decisions": SNAP["domain_decisions"] + [[NEW_SHOP, "APPROVED", 1, "{}"]], "decision_history": []}
    problems = run_a2b2.post_run_checks(_result(), REAL, SNAP, after, set())
    assert any("decisions or decision history changed" in p for p in problems)
    assert any("new candidate(s) received a decision" in p for p in problems)


# --------------------------------------------------------------------------- full mocked flow


def test_a2_then_b2_search_the_24_targets_keep_candidates_pending_and_report(stage9, catalogue, capsys, monkeypatch):
    d, key, amend = stage9
    db = d / "review.sqlite3"
    before = run_a2b2.decision_snapshot(db)
    web = Web(shop=NEWER_SHOP)
    code, out = run("run", "A2", d, key, amend, capsys, web=web, catalogue=catalogue)
    assert code == 0, out.out + out.err
    res = last_json(out.out)
    assert res["ledger_status"] == "RECONCILED" and res["post_run_problems"] == []
    # Searched exactly the 24 targets for products; the discovered shop only by discovery.
    assert set(web.product_search_domains()) == set(REAL.search_scope.targets)
    assert not set(web.product_search_domains()) & set(REAL.search_scope.rejected_domains)
    assert all(b.get("query") != "Boss RC-5 Loop Station Guitar Effect Pedal" for b in web.searches
               if b.get("includeDomains") == [NEWER_SHOP])  # fmt: skip
    assert web.llm and any(b["model"] == "test/m1" for b in web.llm)  # LLM 1 was called
    # The new candidate is pending: stored, no decision, decisions byte-identical.
    store = ReviewStore(db)
    assert NEWER_SHOP in {c.candidate.domain for c in store.list_candidates()}
    assert NEWER_SHOP not in {x.domain for x in store.list_decisions()}
    assert run_a2b2.decision_snapshot(db) == before
    folder = run_a2b2.run_folders(smoke.Paths(d), "A2")[0]
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    assert manifest["request"]["run_discovery"] is True and len(manifest["request"]["domains"]) == 24
    assert manifest["settings"]["pipeline_search_auto_approved"] is False
    assert BudgetLedger(d / "ledger.sqlite3").run(manifest["run_id"])["reserved_usd"] == str(run_a2b2.RUN_CAP_USD)
    checks = json.loads((folder / run_a2b2.POST_RUN_CHECKS).read_text("utf-8"))
    assert checks["problems"] == [] and NEW_SHOP in checks["candidates_before"]
    # Never repeated.
    code, out = run("check", "A2", d, key, amend, capsys)
    assert code == 2 and "A2 already has artifacts" in out.out
    # B2 waits for a clean A2: a problem in A2's checks blocks it.
    good = (folder / run_a2b2.POST_RUN_CHECKS).read_text("utf-8")
    (folder / run_a2b2.POST_RUN_CHECKS).write_text(json.dumps({**checks, "problems": ["x"]}), "utf-8")
    code, out = run("check", "B2", d, key, amend, capsys)
    assert code == 2 and "A2 post-run checks reported problems" in out.out
    (folder / run_a2b2.POST_RUN_CHECKS).write_text(good, "utf-8")
    # The combined cap is enforced from A2's real charges.
    monkeypatch.setattr(run_a2b2, "COMBINED_CAP_USD", Decimal("0.76"))
    monkeypatch.setattr(run_a2b2, "RUN_CAP_USD", Decimal("0.75"))
    code, out = run("check", "B2", d, key, amend, capsys)
    assert code == 2 and "would exceed" in out.out
    monkeypatch.undo()
    # B2 runs after A2.
    code, out = run("run", "B2", d, key, amend, capsys, web=web, catalogue=catalogue)
    assert code == 0, out.out + out.err
    s = BudgetLedger(d / "ledger.sqlite3").summary()
    assert s.runs == {"RECONCILED": 4} and s.ceiling_usd == 3
    # The report compares A with A2 and B with B2 from the artifacts.
    report = report_a2b2.build_report(d, load_amendment(amend), load_answer_key(key), catalogue)
    assert set(report["comparisons"]) == {"A->A2", "B->B2"}
    a = report["comparisons"]["A->A2"]
    assert a["rows"]["targets"] == {"base": 13, "new": 24, "delta": 11}
    assert NEWER_SHOP in a["newly_discovered_domains"] and NEW_SHOP not in a["newly_discovered_domains"]
    assert {c["domain"] for c in a["candidates_on_approved_domains"]} <= set(REAL.search_scope.approved_domains)
    assert a["candidates_on_approved_domains"]  # the mock lists the RC-5 on every domain
    assert report["runs"]["A2"]["cost"]["ledger_status"] == "RECONCILED"
    assert any(f["kind"] == "extraction FAILED" for f in report["runs"]["A2"]["failures"])  # 'not json' -> failure
    md = report_a2b2.render(report)
    assert "## A vs A2" in md and "## B vs B2" in md and "NOT_FOUND_IN_SEARCH never means" in md
    assert report_a2b2.main(["--dir", str(d), "--out", str(d / "out")], amendment_path=amend, answer_key=key,
                            catalogue=catalogue) == 0  # fmt: skip
    assert (d / "out" / "a2b2-report.md").is_file()
    capsys.readouterr()
