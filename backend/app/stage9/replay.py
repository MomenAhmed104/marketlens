"""Stage 9 dashboard walkthrough: serve the recorded runs A, B, A2 and B2 read-only, with no paid calls.

    cd frontend && npm run build                                   # once: the dashboard bundle
    cd backend && python -m app.stage9.replay --dir ../data/stage9 [--port 8010]

Then open http://127.0.0.1:8010/ (landing page) and http://127.0.0.1:8010/#/dashboard.

What it does:
  - builds the real app (create_app) with every provider key, model and the Stage 9 ledger unset, so
    a new run, discovery or extraction request is refused (503) and nothing can be charged;
  - copies the evaluation database (read-only source) to a fresh file under --work (default: a temp
    folder) so Domain Review buttons used during the walkthrough never touch data/stage9/review.sqlite3;
  - loads each recorded run's run.json, result.json and events.json into the in-memory run store
    (TTL disabled), so Overview, Product Intelligence, Live Runs and the evidence drawer show the
    real recorded results;
  - serves frontend/dist on the same origin. Product images are off unless --images is given (they
    are fetched from retailer sites on demand, free but outbound).
Run artifacts are only read.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from app.orchestration.schemas import ExecutionEvent, ExecutionRun, PipelineResult
from app.stage9 import smoke
from app.stage9.final_pack import run_dirs
from app.stage9.isolated_db import create_copy

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def replay_settings(review_db: Path, images: bool):
    from app.core.config import Settings

    return Settings(review_db_path=review_db, search_provider=None, exa_api_key=None, tavily_api_key=None,
                    brave_search_api_key=None, openrouter_api_key=None, llm1_model=None, llm2_model=None,
                    stage9_ledger_path=None, product_images_enabled=images, pipeline_run_ttl_minutes=10_000_000)  # fmt: skip


def load_runs(stage9_dir: Path) -> list[tuple[str, ExecutionRun, PipelineResult, list[ExecutionEvent]]]:
    out = []
    for label, folder in run_dirs(stage9_dir).items():
        run = ExecutionRun.model_validate_json((folder / "run.json").read_text(encoding="utf-8"))
        result = PipelineResult.model_validate_json((folder / "result.json").read_text(encoding="utf-8"))
        raw = json.loads((folder / "events.json").read_text(encoding="utf-8"))
        events = [ExecutionEvent.model_validate(e) for e in (raw if isinstance(raw, list) else raw.get("events") or [])]
        out.append((label, run, result, events))
    return out


def build_app(stage9_dir: Path, work: Path, images: bool = False, dist: Path = FRONTEND_DIST):
    from fastapi.staticfiles import StaticFiles

    from app.main import create_app

    review_db = create_copy(smoke.Paths(stage9_dir).review_db, work / "review-replay.sqlite3")
    runs = load_runs(stage9_dir)
    app = create_app(replay_settings(review_db, images))
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with inner(a) as state:
            store = a.state.run_manager.store
            for _, run, result, events in sorted(runs, key=lambda r: r[1].created_at):
                store.create(run, result)
                for e in events:
                    store.append_event(e)
            yield state

    app.router.lifespan_context = lifespan
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="dashboard")
    return app, [(label, run.run_id) for label, run, _, _ in runs]


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    ap = argparse.ArgumentParser(description="Serve the recorded Stage 9 runs for the dashboard walkthrough")
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--work", type=Path, default=None, help="folder for the review-database copy (default: temp)")
    ap.add_argument("--images", action="store_true", help="fetch product images from retailer sites on demand")
    args = ap.parse_args(argv)
    work = args.work or Path(tempfile.mkdtemp(prefix="marketlens-replay-"))
    work.mkdir(parents=True, exist_ok=True)
    app, runs = build_app(args.dir, work, args.images)
    if not FRONTEND_DIST.is_dir():
        print("frontend/dist is missing: run `npm run build` in frontend/ (the API is still served)")
    for label, run_id in runs:
        print(f"{label}: http://127.0.0.1:{args.port}/?run={run_id}#/dashboard")
    print(f"Review database copy: {work / 'review-replay.sqlite3'} (no provider keys; new runs are refused)")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
