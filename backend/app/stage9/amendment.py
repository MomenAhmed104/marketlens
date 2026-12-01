"""Stage 9 evaluation-specification amendments: schema, loading and consistency checks.

An amendment changes named parts of the approved answer key for named runs, without editing the
key itself. It pins the key it amends by SHA-256, so a later edit to the key invalidates it. It
needs its own approval: a runner refuses an amendment whose status does not start with
"APPROVED". Amendment A2B2 (docs/stage9/amendment-a2b2.json) turns discovery on for A2 / B2.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.stage9.evaluation import AnswerKey, Claim

DOCS = Path(__file__).resolve().parents[3] / "docs" / "stage9"
DEFAULT_A2B2_AMENDMENT = DOCS / "amendment-a2b2.json"
BASE_ARTIFACT_FILES = ("manifest.json", "run.json", "result.json", "events.json", "ledger.json")


class AmendedRun(BaseModel):
    name: str
    base_run: str  # the initial run with the same products (A for A2, B for B2)
    product_ids: list[str] = Field(min_length=1)
    run_discovery: bool
    note: str


class SearchScope(BaseModel):
    configured_domains: list[str] = Field(min_length=1)
    approved_domains: list[str]
    rejected_domains: list[str]
    approved_benchmark_eligible: Literal[False]  # the approvals are search-only
    automatic_search: Literal[False]
    expected_target_count: int

    @model_validator(mode="after")
    def _disjoint(self) -> SearchScope:
        groups = (self.configured_domains, self.approved_domains, self.rejected_domains)
        flat = [d for g in groups for d in g]
        if len(set(flat)) != len(flat):
            raise ValueError("a domain appears twice in the search scope")
        if self.expected_target_count != len(self.configured_domains) + len(self.approved_domains):
            raise ValueError("expected_target_count must be configured + approved")
        return self

    @property
    def targets(self) -> list[str]:
        return sorted(self.configured_domains + self.approved_domains)


class OutcomeClass(BaseModel):
    code: str
    meaning: str
    scoring: str


class BaseArtifact(BaseModel):
    folder: str  # under the Stage 9 runs directory
    run_id: str
    sha256: dict[str, str]  # file name -> SHA-256 when the amendment was prepared


class Budget(BaseModel):
    per_run_cap_usd: str
    combined_cap_usd: str
    ledger_ceiling_usd: str


class SpecAmendment(BaseModel):
    amendment_id: str
    version: int
    status: str  # DRAFT until the user approves it
    prepared_at: str
    amends_answer_key: str
    amends_answer_key_sha256: str
    purpose: str
    planned_runs: list[AmendedRun]
    search_scope: SearchScope
    changed: list[str]
    preserved: list[str]
    candidate_handling: list[str]
    outcome_classes: list[OutcomeClass]
    new_domain_expectations: list[Claim]
    budget: Budget
    base_artifacts: dict[str, BaseArtifact]
    comparison_metrics: list[str]

    @property
    def approved(self) -> bool:
        return self.status.startswith("APPROVED")

    def run(self, name: str) -> AmendedRun | None:
        return next((r for r in self.planned_runs if r.name == name), None)


def load_amendment(path: Path = DEFAULT_A2B2_AMENDMENT) -> SpecAmendment:
    return SpecAmendment.model_validate_json(Path(path).read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def artifact_hashes(folder: Path) -> dict[str, str]:
    return {name: sha256_file(Path(folder) / name) for name in BASE_ARTIFACT_FILES if (Path(folder) / name).is_file()}


def check_amendment(amendment: SpecAmendment, key: AnswerKey, key_sha256: str) -> list[str]:
    """Differences between the amendment and the answer key it amends (empty = consistent)."""
    problems = []
    if amendment.amends_answer_key_sha256 != key_sha256:
        problems.append("the answer key changed since the amendment was prepared (SHA-256 differs)")
    if not key.status.startswith("APPROVED"):
        problems.append("the amended answer key is not approved")
    for r in amendment.planned_runs:
        original = next((p for p in key.planned_runs if p.name == r.name), None)
        base = next((p for p in key.planned_runs if p.name == r.base_run), None)
        if original is None or base is None:
            problems.append(f"{r.name}: the answer key has no planned run {r.name} or {r.base_run}")
            continue
        if r.product_ids != original.product_ids or r.product_ids != base.product_ids:
            problems.append(f"{r.name}: product group differs from the answer key")
        if r.base_run not in amendment.base_artifacts:
            problems.append(f"{r.name}: no pinned artifacts for base run {r.base_run}")
    return problems


def check_base_artifacts(amendment: SpecAmendment, runs_dir: Path) -> list[str]:
    """The pinned A / B artifacts still exist, byte for byte."""
    problems = []
    for name, art in amendment.base_artifacts.items():
        folder = Path(runs_dir) / art.folder
        if not folder.is_dir():
            problems.append(f"base run {name}: artifact folder {art.folder} is missing")
            continue
        now = artifact_hashes(folder)
        for file, want in art.sha256.items():
            if now.get(file) != want:
                problems.append(f"base run {name}: {file} changed or is missing")
    return problems
